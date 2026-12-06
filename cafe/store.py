"""Persist cafe experiments in SQLite."""

import json
import sqlite3
from collections import defaultdict
from dataclasses import asdict

from .contract import LineItem, OrderResult, Profile, TrialSummary, Utterance
from .menu import load_menu
from .scoring import daily_summary, order_profit, order_sat


_NOW = "strftime('%Y-%m-%dT%H:%M:%fZ', 'now')"
_TRIAL_COLUMNS = "id, day, weight_version_id, n_orders, mean_profit, mean_sat, objective, valid"
_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS weight_versions (
    id INTEGER PRIMARY KEY,
    profile_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT ({_NOW}),
    review_id INTEGER REFERENCES reviews(id),
    status TEXT NOT NULL DEFAULT 'retired' CHECK (status IN ('active', 'retired', 'rejected'))
);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_weight_version
    ON weight_versions(status) WHERE status = 'active';
CREATE INDEX IF NOT EXISTS weight_versions_by_review ON weight_versions(review_id);

CREATE TABLE IF NOT EXISTS trials (
    id INTEGER PRIMARY KEY,
    day INTEGER NOT NULL,
    weight_version_id INTEGER NOT NULL REFERENCES weight_versions(id),
    source TEXT NOT NULL,
    n_orders INTEGER NOT NULL DEFAULT 0,
    mean_profit REAL NOT NULL DEFAULT 0,
    mean_sat REAL NOT NULL DEFAULT 0,
    objective REAL NOT NULL DEFAULT 0,
    valid INTEGER NOT NULL DEFAULT 0,
    closed_at TEXT
);
CREATE INDEX IF NOT EXISTS trials_by_day ON trials(day, id);
CREATE INDEX IF NOT EXISTS trials_by_source ON trials(source, closed_at);

CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY,
    trial_id INTEGER NOT NULL REFERENCES trials(id),
    weight_version_id INTEGER NOT NULL REFERENCES weight_versions(id),
    persona_id INTEGER,
    completed INTEGER NOT NULL,
    turns INTEGER NOT NULL,
    rating INTEGER,
    profit REAL NOT NULL,
    sat REAL NOT NULL,
    review_text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS orders_by_trial ON orders(trial_id);

CREATE TABLE IF NOT EXISTS order_items (
    order_id INTEGER NOT NULL REFERENCES orders(id),
    item TEXT NOT NULL,
    qty INTEGER NOT NULL,
    price REAL NOT NULL,
    cost REAL NOT NULL,
    was_upsell INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS items_by_order ON order_items(order_id);

CREATE TABLE IF NOT EXISTS utterances (
    order_id INTEGER NOT NULL REFERENCES orders(id),
    idx INTEGER NOT NULL,
    speaker TEXT NOT NULL,
    text TEXT NOT NULL,
    dials_json TEXT NOT NULL,
    PRIMARY KEY (order_id, idx)
);

CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY,
    trial_id INTEGER NOT NULL REFERENCES trials(id),
    input_summary_json TEXT NOT NULL,
    proposal_json TEXT NOT NULL,
    rationale TEXT NOT NULL,
    validated_json TEXT NOT NULL,
    accepted INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT ({_NOW})
);
CREATE INDEX IF NOT EXISTS reviews_by_trial ON reviews(trial_id);
"""


def profile_to_json(profile: Profile) -> str:
    return json.dumps(asdict(profile))


def profile_from_json(raw: str) -> Profile:
    return Profile(**json.loads(raw))


def _trial_summary(row: sqlite3.Row) -> TrialSummary:
    return TrialSummary(row["id"], row["day"], row["weight_version_id"], row["n_orders"],
                        row["mean_profit"], row["mean_sat"], row["objective"], bool(row["valid"]))


class Store:
    def __init__(self, path: str = "cafe.db", menu: dict | None = None, timeout: float = 5.0):
        self.menu = load_menu() if menu is None else menu
        self.conn = sqlite3.connect(path, timeout=timeout)
        try:
            self.conn.row_factory = sqlite3.Row
            self.conn.execute("PRAGMA foreign_keys = ON")
            self.conn.execute("PRAGMA journal_mode = WAL")
            self.conn.executescript(_SCHEMA)
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        self.conn.close()

    def add_weight_version(self, profile: Profile, review_id: int | None = None) -> int:
        with self.conn:
            cursor = self.conn.execute(
                "INSERT INTO weight_versions (profile_json, review_id) VALUES (?, ?)",
                (profile_to_json(profile), review_id),
            )
            return cursor.lastrowid

    def activate(self, weight_version_id: int) -> None:
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            self.conn.execute("UPDATE weight_versions SET status = 'retired' WHERE status = 'active' AND id <> ?",
                              (weight_version_id,))
            cursor = self.conn.execute("UPDATE weight_versions SET status = 'active' WHERE id = ?",
                                       (weight_version_id,))
            if cursor.rowcount == 0:
                raise LookupError(f"No weight version with ID {weight_version_id}.")

    def active_profile(self) -> tuple[int, Profile]:
        row = self.conn.execute("SELECT id, profile_json FROM weight_versions WHERE status = 'active'").fetchone()
        if row is None:
            raise LookupError("No weight version is active.")
        return row["id"], profile_from_json(row["profile_json"])

    def profile(self, weight_version_id: int) -> Profile:
        row = self.conn.execute("SELECT profile_json FROM weight_versions WHERE id = ?",
                                (weight_version_id,)).fetchone()
        if row is None:
            raise LookupError(f"No weight version with ID {weight_version_id}.")
        return profile_from_json(row["profile_json"])

    def start_trial(self, day: int, weight_version_id: int, source: str = "synthetic") -> int:
        with self.conn:
            cursor = self.conn.execute("INSERT INTO trials (day, weight_version_id, source) VALUES (?, ?, ?)",
                                       (day, weight_version_id, source))
            return cursor.lastrowid

    def add_order(self, trial_id: int, order: OrderResult) -> int:
        profit, sat = order_profit(order), order_sat(order)
        with self.conn:
            cursor = self.conn.execute("""
                INSERT INTO orders (trial_id, weight_version_id, persona_id, completed, turns, rating,
                                    profit, sat, review_text)
                SELECT id, weight_version_id, ?, ?, ?, ?, ?, ?, ?
                FROM trials WHERE id = ? AND closed_at IS NULL
            """, (order.persona_id, order.completed, order.turns, order.rating, profit, sat, order.review_text,
                  trial_id))
            if cursor.rowcount == 0:
                raise ValueError(f"Trial {trial_id} is closed or missing.")
            order_id = cursor.lastrowid
            self.conn.executemany("""
                INSERT INTO order_items (order_id, item, qty, price, cost, was_upsell) VALUES (?, ?, ?, ?, ?, ?)
            """, ((order_id, item.item, item.qty, item.price, item.cost, item.was_upsell) for item in order.items))
            self.conn.executemany("""
                INSERT INTO utterances (order_id, idx, speaker, text, dials_json) VALUES (?, ?, ?, ?, ?)
            """, ((order_id, index, line.speaker, line.text, json.dumps(line.dials))
                  for index, line in enumerate(order.utterances)))
            return order_id

    def close_trial(self, trial_id: int) -> TrialSummary:
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            return self._close_trial(trial_id)

    def _close_trial(self, trial_id: int) -> TrialSummary:
        row = self.conn.execute(f"SELECT {_TRIAL_COLUMNS}, closed_at FROM trials WHERE id = ?",
                                (trial_id,)).fetchone()
        if row is None:
            raise LookupError(f"No trial with ID {trial_id}.")
        if row["closed_at"] is not None:
            return _trial_summary(row)
        orders = [order for order, _, _ in self._orders(trial_id)]
        summary = daily_summary(orders, self.menu, trial_id, row["day"], row["weight_version_id"])
        self.conn.execute(f"""
            UPDATE trials SET n_orders = ?, mean_profit = ?, mean_sat = ?, objective = ?, valid = ?,
                              closed_at = {_NOW} WHERE id = ?
        """, (summary.n_orders, summary.mean_profit, summary.mean_sat, summary.objective, summary.valid, trial_id))
        return summary

    def open_live_trial(self, weight_version_id: int) -> int:
        """Return the open live trial for a version, closing live trials left open for other versions."""
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            stale = self.conn.execute(
                "SELECT id FROM trials WHERE source = 'live' AND closed_at IS NULL AND weight_version_id <> ?",
                (weight_version_id,)).fetchall()
            for row in stale:
                self._close_trial(row["id"])
            row = self.conn.execute(
                "SELECT id FROM trials WHERE source = 'live' AND closed_at IS NULL AND weight_version_id = ? "
                "ORDER BY id LIMIT 1", (weight_version_id,)).fetchone()
            if row is not None:
                return row["id"]
            day = self.conn.execute("SELECT COALESCE(MAX(day), 1) FROM trials").fetchone()[0]
            cursor = self.conn.execute("INSERT INTO trials (day, weight_version_id, source) VALUES (?, ?, 'live')",
                                       (day, weight_version_id))
            return cursor.lastrowid

    def order_count(self, trial_id: int) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM orders WHERE trial_id = ?", (trial_id,)).fetchone()[0]

    def trials(self, source: str | None = None) -> list[TrialSummary]:
        where = "closed_at IS NOT NULL" + (" AND source = ?" if source is not None else "")
        rows = self.conn.execute(f"SELECT {_TRIAL_COLUMNS} FROM trials WHERE {where} ORDER BY day, id",
                                 (source,) if source is not None else ())
        return [_trial_summary(row) for row in rows]

    def trial_source(self, trial_id: int) -> str:
        row = self.conn.execute("SELECT source FROM trials WHERE id = ?", (trial_id,)).fetchone()
        if row is None:
            raise LookupError(f"No trial with ID {trial_id}.")
        return row["source"]

    def orders(self, trial_id: int) -> list[tuple[OrderResult, float, float]]:
        with self.conn:
            self.conn.execute("BEGIN")
            return self._orders(trial_id)

    def _orders(self, trial_id: int) -> list[tuple[OrderResult, float, float]]:
        items = defaultdict(list)
        for order_id, item, quantity, price, cost, upsell in self.conn.execute("""
            SELECT i.order_id, i.item, i.qty, i.price, i.cost, i.was_upsell
            FROM order_items AS i JOIN orders AS o ON o.id = i.order_id
            WHERE o.trial_id = ? ORDER BY i.order_id, i.rowid
        """, (trial_id,)):
            items[order_id].append(LineItem(item, quantity, price, cost, bool(upsell)))

        utterances = defaultdict(list)
        for order_id, speaker, text, dials_json in self.conn.execute("""
            SELECT u.order_id, u.speaker, u.text, u.dials_json
            FROM utterances AS u JOIN orders AS o ON o.id = u.order_id
            WHERE o.trial_id = ? ORDER BY u.order_id, u.idx
        """, (trial_id,)):
            utterances[order_id].append(Utterance(speaker, text, json.loads(dials_json)))

        orders = []
        for row in self.conn.execute("SELECT * FROM orders WHERE trial_id = ? ORDER BY id", (trial_id,)):
            order_id = row["id"]
            order = OrderResult(
                row["persona_id"], bool(row["completed"]), row["turns"], row["rating"],
                items[order_id], utterances[order_id], row["review_text"],
            )
            orders.append((order, row["profit"], row["sat"]))
        return orders

    def add_review(
        self, trial_id: int, input_summary: dict, proposal: dict, rationale: str, validated: dict, accepted: bool,
    ) -> int:
        with self.conn:
            cursor = self.conn.execute("""
                INSERT INTO reviews (trial_id, input_summary_json, proposal_json, rationale, validated_json, accepted)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (trial_id, json.dumps(input_summary), json.dumps(proposal), rationale, json.dumps(validated), accepted))
            return cursor.lastrowid
