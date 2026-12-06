"""Check the cafe's order lineage, objective improvement, and profile distance."""

from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from cafe.contract import Profile
from cafe.run import DEFAULT_DB


REQUIRED_OBJECTIVE_RATIO = 1.10


def _complete_lineage(connection):
    broken_order = connection.execute("""
        SELECT 1 FROM orders AS o
        LEFT JOIN trials AS t ON o.trial_id = t.id
        LEFT JOIN weight_versions AS v ON o.weight_version_id = v.id
        WHERE t.id IS NULL OR v.id IS NULL OR v.id IS NOT t.weight_version_id
        LIMIT 1
    """).fetchone()
    broken_version = connection.execute("""
        SELECT 1 FROM weight_versions AS v
        LEFT JOIN reviews AS r ON v.review_id = r.id
        WHERE v.id > (SELECT MIN(id) FROM weight_versions) AND r.id IS NULL
        LIMIT 1
    """).fetchone()
    return broken_order is None and broken_version is None


def _evaluate(path):
    from cafe.sim import profile_distance

    uri = Path(path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("BEGIN")
        lineage = _complete_lineage(connection)
        target = connection.execute("SELECT value FROM cafe_meta WHERE key = 'hidden_best'").fetchone()
        if target is None:
            raise ValueError("The database has no hidden best profile. Run the cafe first.")
        hidden_best = Profile(**json.loads(target["value"]))
        days = connection.execute("""
            SELECT t.day, t.objective, v.profile_json
            FROM trials AS t JOIN weight_versions AS v ON v.id = t.weight_version_id
            WHERE t.closed_at IS NOT NULL AND t.source = 'synthetic' ORDER BY t.day, t.id
        """).fetchall()

    results = []
    print(f"{'Day':>4}  {'Version':>7}  {'Objective':>9}  {'Distance':>8}")
    for row in days:
        profile = Profile(**json.loads(row["profile_json"]))
        distance = profile_distance(profile, hidden_best)
        results.append((row["objective"], distance))
        print(f"{row['day']:>4}  {profile.version:>7}  {row['objective']:>9.3f}  {distance:>8.3f}")

    objective = len(results) >= 2 and results[-1][0] >= REQUIRED_OBJECTIVE_RATIO * results[0][0]
    distance = len(results) >= 2 and results[-1][1] < results[0][1]
    for label, passed in (
        ("Order versions and review lineage", lineage),
        ("Last day's objective is at least 10% above day 1", objective),
        ("Last day's profile is closer to the hidden best", distance),
    ):
        print(f"{'PASS' if passed else 'FAIL'}  {label}")
    return 0 if lineage and objective and distance else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=DEFAULT_DB)
    args = parser.parse_args(argv)
    try:
        return _evaluate(args.db)
    except ModuleNotFoundError as exc:
        if exc.name == "cafe.sim":
            parser.exit(1, "The acceptance check needs Task B (simulator and profile distance).\n")
        raise
    except (sqlite3.Error, ValueError) as exc:
        parser.exit(1, f"Cafe check could not read the experiment: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
