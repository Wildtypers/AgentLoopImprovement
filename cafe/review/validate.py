"""Validate a proposed steering update before it can become active."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from cafe.contract import Profile

MAX_FIELDS_CHANGED = 3
MAX_GAIN_STEP = 0.2
MAX_PACE_STEP = 0.1
MAX_UPSELL_STEP = 0.2
EMOTION_RANGE = (0.0, 1.0)
UPSELL_RANGE = (0.0, 1.0)
MAX_ACTIVE_EMOTIONS = 5
MAX_BASE_DIALS = 2
MIN_ACTIVE_EMOTIONS = 1
FALLBACK_EMOTION = "excited"
FALLBACK_GAIN = 0.1


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return float(value) if math.isfinite(value) else None
    except OverflowError:
        return None


def _step_value(field: str, current: float, requested: float, step: float,
                clamp: Callable[[float], float], report: dict) -> float:
    step_limited = round(min(current + step, max(current - step, requested)), 10)
    if not math.isclose(step_limited, requested, abs_tol=1e-10):
        report["clamped"].append({
            "field": field, "requested": requested, "value": step_limited,
            "reason": f"step limited to {step:g}",
        })
    result = clamp(step_limited)
    if result != step_limited:
        report["clamped"].append({
            "field": field, "requested": step_limited, "value": result,
            "reason": "outside allowed range",
        })
    return result


def _trim_gains(gains: dict[str, float], field: str, limit: int, report: dict) -> dict[str, float]:
    active = sorted((name for name in gains if gains[name] > 0), key=gains.get, reverse=True)
    for name in active[limit:]:
        report["dropped"].append({"field": f"{field}.{name}", "reason": f"at most {limit} active dials"})
        gains.pop(name)
    return gains


def _gains(changes: Any, existing: dict[str, float], field: str, report: dict) -> dict[str, float]:
    from cafe import dials

    if not isinstance(changes, dict):
        report["dropped"].append({"field": field, "reason": "expected a dial-to-gain mapping"})
        return existing

    emotions = field == "emotion_weights"
    allowed_groups = {"emotion"} if emotions else {"accent", "character"}
    gains = existing.copy()
    for name, requested in changes.items():
        key = f"{field}.{name}"
        group = dials.group(name) if isinstance(name, str) else None
        if group not in allowed_groups:
            reason = "unknown dial" if group is None else "dial belongs to a different group"
            report["dropped"].append({"field": key, "reason": reason})
            continue
        number = _number(requested)
        if number is None:
            report["dropped"].append({"field": key, "reason": "expected a finite number"})
            continue
        def clamp(gain):
            if emotions:
                return min(EMOTION_RANGE[1], max(EMOTION_RANGE[0], gain))
            return dials.clamp(name, gain)

        value = _step_value(key, existing.get(name, 0.0), number, MAX_GAIN_STEP, clamp, report)
        if value or name in gains:
            gains[name] = value

    if not emotions:
        gains = {name: gain for name, gain in gains.items() if gain > 0}
        return _trim_gains(gains, field, MAX_BASE_DIALS, report)

    _trim_gains(gains, field, MAX_ACTIVE_EMOTIONS, report)
    if sum(gain > 0 for gain in gains.values()) < MIN_ACTIVE_EMOTIONS:
        previous = {name: gain for name, gain in existing.items() if gain > 0}
        kept = max(previous, key=previous.get, default=FALLBACK_EMOTION)
        gains[kept] = previous.get(kept, FALLBACK_GAIN)
        report["dropped"].append({
            "field": f"{field}.{kept}", "reason": "at least one emotion must remain active",
        })
    return gains


def validate(proposal: dict, current: Profile) -> tuple[Profile, dict]:
    """Apply bounded changes and report every dropped or clamped value."""
    from cafe.dials import PACE_RANGE

    report: dict[str, list[dict]] = {"dropped": [], "clamped": []}
    changes = proposal.get("changes", {})
    if not isinstance(changes, dict):
        report["dropped"].append({"field": "changes", "reason": "expected a mapping"})
        changes = {}

    values: dict[str, Any] = {}
    gain_fields = {"base_dials", "emotion_weights"}
    scalar_fields = {"pace": (MAX_PACE_STEP, PACE_RANGE), "upsell_level": (MAX_UPSELL_STEP, UPSELL_RANGE)}
    for field, requested in changes.items():
        if field not in gain_fields and field not in scalar_fields:
            report["dropped"].append({"field": field, "reason": "unknown change field"})
            continue
        old = getattr(current, field)
        if field in gain_fields:
            value = _gains(requested, old, field, report)
        else:
            number = _number(requested)
            if number is None:
                report["dropped"].append({"field": field, "reason": "expected a finite number"})
                continue
            step, (lower, upper) = scalar_fields[field]
            value = _step_value(field, old, number, step, lambda gain: min(upper, max(lower, gain)), report)
        if value == old:
            continue
        if len(values) >= MAX_FIELDS_CHANGED:
            report["dropped"].append({"field": field, "reason": f"at most {MAX_FIELDS_CHANGED} changed fields"})
            continue
        values[field] = value

    # The seed and all generated profiles carry active emotions. Repair a profile
    # from before that requirement even when the proposal has no emotion edits.
    if not any(gain > 0 for gain in values.get("emotion_weights", current.emotion_weights).values()):
        if len(values) == MAX_FIELDS_CHANGED:
            field, _ = values.popitem()
            report["dropped"].append({"field": field, "reason": "reserved a change for an active emotion"})
        values["emotion_weights"] = _gains({}, current.emotion_weights, "emotion_weights", report)
    values.setdefault("base_dials", current.base_dials.copy())
    values.setdefault("emotion_weights", current.emotion_weights.copy())
    return replace(current, version=current.version + 1, **values), report
