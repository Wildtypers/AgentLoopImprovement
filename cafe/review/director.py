"""Read the review linked to the active café steering profile."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import asdict
from pathlib import Path

from cafe.contract import Profile
from cafe.store import profile_from_json

from .loop import profile_changes


_REVIEW_SOURCES = ("rule", "llm", "external")


def _object(raw: str) -> dict:
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _change_rows(before: Profile, after: Profile) -> list[dict]:
    changes = []
    if before.voice != after.voice:
        changes.append({"field": "voice", "before": before.voice, "after": after.voice})
    for field, value in profile_changes(before, after).items():
        previous = getattr(before, field)
        if isinstance(value, dict):
            changes.extend({"field": field, "dial": dial, "before": previous.get(dial, 0.0), "after": gain}
                           for dial, gain in value.items())
        else:
            changes.append({"field": field, "before": previous, "after": value})
    return changes


def director_snapshot(path: Path) -> dict:
    """Return the active profile and the review that produced it from one SQLite snapshot."""
    snapshot = {"active_profile": None, "decision": None}
    if not path.is_file():
        return snapshot

    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=1)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "weight_versions" not in tables:
            return snapshot

        active = db.execute("""
            SELECT id, profile_json, review_id FROM weight_versions
            WHERE status = 'active' LIMIT 1
        """).fetchone()
        if active is None:
            return snapshot

        profile = profile_from_json(active["profile_json"])
        snapshot["active_profile"] = {"id": active["id"], "profile": asdict(profile)}
        if active["review_id"] is None or not {"reviews", "trials"}.issubset(tables):
            return snapshot

        review = db.execute("""
            SELECT r.id, r.proposal_json, r.validated_json, r.rationale, r.accepted, r.created_at,
                   t.day, t.n_orders, t.mean_sat, t.objective, prior.profile_json AS prior_profile_json
            FROM reviews AS r
            JOIN trials AS t ON t.id = r.trial_id
            JOIN weight_versions AS prior ON prior.id = t.weight_version_id
            WHERE r.id = ?
        """, (active["review_id"],)).fetchone()
        if review is None:
            return snapshot

    proposal = _object(review["proposal_json"])
    validation = _object(review["validated_json"])
    source = proposal.get("source")
    effect = proposal.get("expected_effect")
    counts = {}
    for key in ("clamped", "dropped"):
        entries = validation.get(key)
        counts[key] = len(entries) if isinstance(entries, list) else 0
    decision = {
        "id": review["id"],
        "source": source if source in _REVIEW_SOURCES else "unknown",
        "rationale": review["rationale"],
        "expected_effect": effect if isinstance(effect, str) else "",
        "accepted": bool(review["accepted"]),
        "created_at": review["created_at"],
        "changes": _change_rows(profile_from_json(review["prior_profile_json"]), profile),
        "validation": counts,
        "trial": {key: review[key] for key in ("day", "n_orders", "mean_sat", "objective")},
    }
    error = proposal.get("reviewer_error")
    if isinstance(error, str) and error:
        decision["reviewer_error"] = error
    fallback = validation.get("fallback")
    if (isinstance(fallback, dict) and type(fallback.get("trial_id")) is int
            and type(fallback.get("objective")) in (int, float)):
        decision["fallback"] = {"trial_id": fallback["trial_id"], "objective": fallback["objective"]}
    snapshot["decision"] = decision
    return snapshot
