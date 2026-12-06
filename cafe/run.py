"""Run the adaptive steering cafe and optionally serve its database dashboard."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
import os
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from random import Random
from tempfile import gettempdir

from cafe.contract import Profile
from cafe.review.loop import ORDERS_PER_DAY, initial_profile, profile_changes, review_trial, run_day


DEFAULT_DB = "cafe.db"
DEFAULT_DAYS = 7
DEFAULT_DAY_HOURS = 24
DEFAULT_PORT = 7862
PERSONA_COUNT = 200


def _meta(connection, key, value=None):
    if value is None:
        row = connection.execute("SELECT value FROM cafe_meta WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else None
    connection.execute("INSERT OR REPLACE INTO cafe_meta VALUES (?, ?)", (key, json.dumps(value)))
    connection.commit()


@contextmanager
def _writer_lock(path):
    """Keep two CLI runs from changing the same experiment concurrently."""
    database_id = sha256(os.path.normcase(path.resolve()).encode()).hexdigest()
    lock_path = Path(gettempdir()) / f"cafe-run-{database_id}.lock"
    with closing(sqlite3.connect(lock_path, timeout=0)) as lock:
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            raise ValueError(f"Another cafe run is using {path}.") from exc
        yield


def _changed_text(previous, current):
    changes = []
    for field, value in profile_changes(previous, current).items():
        before = getattr(previous, field)
        if isinstance(value, dict):
            changes.extend(f"{name} {before.get(name, 0):.2f}->{gain:.2f}" for name, gain in value.items())
        else:
            changes.append(f"{field} {before:.2f}->{value:.2f}")
    return ", ".join(changes) or "none"


def _print_day(summary, used, next_profile):
    print(f"day {summary.day}  v{used.version}  objective {summary.objective:.3f}  "
          f"sat {summary.mean_sat:.2f}  profit ${summary.mean_profit:.2f}  "
          f"changed: {_changed_text(used, next_profile)}", flush=True)


def _latest_trial(connection):
    return connection.execute("""
        SELECT t.id, t.day, t.weight_version_id, t.closed_at, r.id AS review_id,
               r.validated_json, w.id AS next_version_id
        FROM trials AS t
        LEFT JOIN reviews AS r ON r.id = (SELECT MAX(id) FROM reviews WHERE trial_id = t.id)
        LEFT JOIN weight_versions AS w ON w.review_id = r.id
        WHERE t.source = 'synthetic'
        ORDER BY t.day DESC, t.id DESC, w.id DESC LIMIT 1
    """).fetchone()


async def _run(args, status):
    from cafe.menu import load_menu
    from cafe.sim import hidden_best_profile, make_personas
    from cafe.store import Store

    menu = load_menu()
    db = Path(args.db)
    with _writer_lock(db):
        if args.fresh:
            for suffix in ("", "-wal", "-shm", "-journal"):
                Path(str(db) + suffix).unlink(missing_ok=True)
        with closing(Store(str(db), menu)) as store, closing(sqlite3.connect(db)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("CREATE TABLE IF NOT EXISTS cafe_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            seed = _meta(connection, "seed")
            if seed is not None and seed != args.seed:
                raise ValueError(f"This database uses seed {seed}. Use --seed {seed}, a different --db, or --fresh.")
            personas = make_personas(PERSONA_COUNT, args.seed)
            if seed is None:
                _meta(connection, "hidden_best", asdict(hidden_best_profile(personas)))
                _meta(connection, "seed", args.seed)

            active = connection.execute("SELECT id FROM weight_versions WHERE status = 'active'").fetchone()
            if active is None:
                existing = connection.execute("SELECT id FROM weight_versions ORDER BY id DESC LIMIT 1").fetchone()
                store.activate(existing["id"] if existing else store.add_weight_version(initial_profile()))

            latest = _latest_trial(connection)
            schedule = _meta(connection, "schedule")
            day = latest["day"] + 1 if latest else 1
            remaining = args.days
            if latest and latest["closed_at"] is not None:
                pending = latest["next_version_id"]
                if pending != store.active_profile()[0]:
                    review_mode = args.review_mode
                    if schedule and schedule["day"] == latest["day"]:
                        review_mode = schedule["review_mode"]
                    status.update(phase="reviewing", day=latest["day"], trial_id=latest["id"], review_mode=review_mode)
                    used = store.profile(latest["weight_version_id"])
                    summary = next(trial for trial in store.trials() if trial.trial_id == latest["id"])
                    if pending is not None:
                        store.activate(pending)
                    elif latest["review_id"] is None:
                        await review_trial(store, summary, used, review_mode)
                    else:
                        profile = Profile(**json.loads(latest["validated_json"])["profile"])
                        store.activate(store.add_weight_version(profile, latest["review_id"]))
                    _print_day(summary, used, store.active_profile()[1])
                    remaining -= 1

            resume_trial_id = None
            if latest and latest["closed_at"] is None:
                day, resume_trial_id = latest["day"], latest["id"]
                if store.active_profile()[0] != latest["weight_version_id"]:
                    store.activate(latest["weight_version_id"])
            for current_day in range(day, day + remaining):
                if not schedule or schedule["day"] != current_day:
                    started_at = datetime.now(UTC)
                    day_duration = timedelta(hours=args.day_hours)
                    # Ensure the deadline fits before saving the schedule.
                    if day_duration > datetime.max.replace(tzinfo=UTC) - started_at:
                        raise ValueError("--day-hours extends beyond the supported date range")
                    schedule = {
                        "day": current_day, "started_at": started_at.isoformat(),
                        "orders": args.orders, "seconds": day_duration.total_seconds(),
                        "mode": args.mode, "review_mode": args.review_mode,
                    }
                    _meta(connection, "schedule", schedule)
                status["review_mode"] = schedule["review_mode"]
                used = store.active_profile()[1]
                summary = await run_day(
                    store, current_day, personas, menu, Random(f"{args.seed}:{current_day}"), schedule["mode"],
                    orders_per_day=schedule["orders"], day_seconds=schedule["seconds"], status=status,
                    review_mode=schedule["review_mode"], resume_trial_id=resume_trial_id,
                    started_at=datetime.fromisoformat(schedule["started_at"]),
                )
                _print_day(summary, used, store.active_profile()[1])
                resume_trial_id = None
            status.update(phase="complete", next_update_at=None)


async def _serve(args, status):
    import uvicorn

    from cafe.review.dashboard import create_app

    app = create_app(args.db, status, review_mode=args.review_mode)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=args.port,
                                           log_level="warning"))
    print(f"Cafe dashboard at http://127.0.0.1:{args.port}", flush=True)
    if args.dashboard_only:
        await server.serve()
        return

    serve_task = asyncio.create_task(server.serve())
    try:
        while not server.started:
            if serve_task.done():
                await serve_task
                return
            await asyncio.sleep(0.01)

        run_task = asyncio.create_task(_run(args, status))
        try:
            done, _ = await asyncio.wait((serve_task, run_task), return_when=asyncio.FIRST_COMPLETED)
            if run_task in done:
                run_task.result()
            await serve_task
        finally:
            run_task.cancel()
            await asyncio.gather(run_task, return_exceptions=True)
    finally:
        server.should_exit = True
        await asyncio.gather(serve_task, return_exceptions=True)


def _default_review_mode(mode):
    """Use the LLM reviewer when a key is configured; it falls back to the rule reviewer on failure."""
    from kit.llm import LLM_KEYS

    return "llm" if any(os.environ.get(key, "").strip() for key in LLM_KEYS) else mode


def main(argv=None):
    from dotenv import load_dotenv

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, help="simulated days to run (default 1 with --serve, 7 otherwise)")
    parser.add_argument("--orders", type=int, default=ORDERS_PER_DAY, help="number of orders per day")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--mode", choices=("rule", "llm"), default="rule", help="customer simulator mode")
    parser.add_argument("--review-mode", choices=("rule", "llm", "external"), help="daily reviewer (defaults to --mode)")
    parser.add_argument("--db", default=DEFAULT_DB)
    parser.add_argument("--fresh", action="store_true", help="delete the selected database before running")
    view = parser.add_mutually_exclusive_group()
    view.add_argument("--serve", action="store_true", help="serve the live database dashboard while running")
    view.add_argument("--dashboard-only", action="store_true", help="serve the dashboard for an existing database")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--day-hours", type=float, help="wall-clock hours per day (default 24 with --serve, 0 otherwise)")
    args = parser.parse_args(argv)
    if args.days is None:
        args.days = 1 if args.serve else DEFAULT_DAYS
    if args.days < 1 or args.orders < 1:
        parser.error("--days and --orders must be positive")
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if args.dashboard_only and args.fresh:
        parser.error("--fresh requires a simulation run")
    if args.db == ":memory:":
        parser.error("--db must be a file path")
    if args.day_hours is None:
        args.day_hours = DEFAULT_DAY_HOURS if args.serve else 0
    if not math.isfinite(args.day_hours) or args.day_hours < 0:
        parser.error("--day-hours must be a finite nonnegative number")

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    args.review_mode = args.review_mode or _default_review_mode(args.mode)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("cafe").info("Reviews use the %s reviewer by default.", args.review_mode)
    status = {"phase": "starting", "review_mode": args.review_mode, "orders_per_day": args.orders}
    try:
        if args.dashboard_only:
            asyncio.run(_serve(args, None))
        elif args.serve:
            asyncio.run(_serve(args, status))
        else:
            asyncio.run(_run(args, status))
    except ModuleNotFoundError as exc:
        if exc.name in {"cafe.menu", "cafe.store", "cafe.dials", "cafe.sim"}:
            parser.exit(1, "The cafe needs Task A (store, menu, and dials) and Task B (simulator). Merge both before running a simulation.\n")
        raise
    except (ValueError, OSError, OverflowError, sqlite3.Error) as exc:
        parser.exit(1, f"Cafe run could not continue: {exc}\n")
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
