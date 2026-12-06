"""Read-only local view of the cafe simulation's SQLite database."""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Mapping
from contextlib import closing
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles

from .demo import demo_socket
from .director import director_snapshot
from .live import live_socket

WEB = Path(__file__).with_name("web")
ROW_LIMIT = 50
STATUS_KEYS = (
    "phase", "day", "orders_per_day", "day_started_at", "day_ends_at",
    "next_update_at", "error", "review_mode", "trial_id", "orders_completed",
)
TABLES = ("trials", "weight_versions", "reviews", "orders")
log = logging.getLogger(__name__)


def _json_fields(rows: list[dict], *fields: str) -> list[dict]:
    for row in rows:
        for field in fields:
            raw = row.pop(f"{field}_json")
            value = json.loads(raw) if raw else None
            row[field] = value if isinstance(value, dict) else {}
    return rows


def _rows(db: sqlite3.Connection, query: str, *params: Any) -> list[dict]:
    return [dict(row) for row in db.execute(query, params)]


def _snapshot(path: Path, status: Mapping[str, Any]) -> dict:
    state = {
        "database": path.name,
        "status": {key: status[key] for key in STATUS_KEYS if key in status},
        "counts": dict.fromkeys(TABLES, 0),
        "trials": [],
        "weight_versions": [],
        "reviews": [],
        "orders": [],
        "overview": {},
        "limit": ROW_LIMIT,
    }
    if not path.is_file():
        return state

    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=1)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if not set(TABLES).issubset(tables):
            return state

        state["counts"] = {table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in TABLES}
        state["trials"] = _rows(db, """
            SELECT t.id, t.day, t.weight_version_id, t.source, t.closed_at, t.valid, t.objective,
                   CASE WHEN t.closed_at IS NULL THEN COUNT(o.id) ELSE t.n_orders END AS n_orders,
                   CASE WHEN t.closed_at IS NULL THEN AVG(o.profit) ELSE t.mean_profit END AS mean_profit,
                   CASE WHEN t.closed_at IS NULL THEN AVG(o.sat) ELSE t.mean_sat END AS mean_sat
            FROM (SELECT * FROM trials ORDER BY day DESC, id DESC LIMIT ?) AS t
            LEFT JOIN orders AS o ON o.trial_id = t.id AND t.closed_at IS NULL
            GROUP BY t.id ORDER BY t.day DESC, t.id DESC
        """, ROW_LIMIT)
        state["weight_versions"] = _json_fields(_rows(db, """
            SELECT id, profile_json, review_id, status, created_at
            FROM weight_versions ORDER BY id DESC LIMIT ?
        """, ROW_LIMIT), "profile")
        state["reviews"] = _json_fields(_rows(db, """
            SELECT r.id, r.trial_id, t.day, r.proposal_json, r.validated_json, r.rationale, r.accepted,
                   r.created_at, w.id AS result_version_id
            FROM reviews AS r JOIN trials AS t ON t.id = r.trial_id
            LEFT JOIN weight_versions AS w ON w.review_id = r.id
            ORDER BY r.id DESC LIMIT ?
        """, ROW_LIMIT), "proposal", "validated")
        state["orders"] = _rows(db, """
            SELECT o.id, o.trial_id, t.day, o.weight_version_id, o.persona_id, o.completed,
                   o.turns, o.rating, o.profit, o.sat, o.review_text
            FROM orders AS o JOIN trials AS t ON t.id = o.trial_id ORDER BY o.id DESC LIMIT ?
        """, ROW_LIMIT)
        active = _json_fields(_rows(db, """
            SELECT id, profile_json FROM weight_versions WHERE status = 'active' ORDER BY id DESC LIMIT 1
        """), "profile")
        state["overview"] = {
            "latest_trial": state["trials"][0] if state["trials"] else None,
            "active_profile": active[0] if active else None,
            "last_closed_trial": next((trial for trial in state["trials"] if trial["closed_at"]), None),
        }
    return state


def create_app(db_path: str | Path, status: Mapping[str, Any] | None = None, review_mode: str = "rule") -> Starlette:
    """Create the dashboard with the runner's optional live status mapping."""
    path = Path(db_path).resolve()
    status = status if status is not None else {}

    def index(_request):
        return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-cache"})

    def demo(_request):
        return FileResponse(WEB / "demo.html", headers={"Cache-Control": "no-cache"})

    def live(_request):
        return FileResponse(WEB / "live.html", headers={"Cache-Control": "no-cache"})

    def state(_request):
        headers = {"Cache-Control": "no-store"}
        try:
            return JSONResponse(_snapshot(path, dict(status)), headers=headers)
        except (sqlite3.Error, OSError, ValueError) as exc:
            log.warning("Cafe dashboard database read failed: %s", type(exc).__name__)
            return JSONResponse({"error": "Database temporarily unavailable."}, status_code=503, headers=headers)

    def director(_request):
        headers = {"Cache-Control": "no-store"}
        try:
            return JSONResponse(director_snapshot(path), headers=headers)
        except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
            log.warning("Cafe director database read failed: %s", type(exc).__name__)
            return JSONResponse({"error": "Director activity is temporarily unavailable."}, status_code=503, headers=headers)

    return Starlette(routes=[
        Route("/", index),
        Route("/live", live),
        Route("/demo", demo),
        Route("/api/state", state),
        Route("/api/live/director", director),
        WebSocketRoute("/ws/live", live_socket(path, review_mode)),
        WebSocketRoute("/ws/demo", demo_socket),
        Mount("/assets", StaticFiles(directory=WEB), name="assets"),
    ])
