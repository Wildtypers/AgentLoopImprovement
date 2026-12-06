"""Simulate and review one day of orders."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from random import Random
from typing import TYPE_CHECKING

from cafe.contract import Mode, OrderResult, Persona, Profile, TrialSummary

from .propose import propose
from .validate import validate

if TYPE_CHECKING:
    from cafe.store import Store


log = logging.getLogger(__name__)
NOISE_MARGIN = 0.02
ORDERS_PER_DAY = 40
MAX_CONCURRENT_ORDERS = 2


def initial_profile() -> Profile:
    return Profile(version=1, emotion_weights={"excited": 0.8}, pace=1.3, upsell_level=0.9)


async def simulate_order(profile: Profile, persona: Persona, menu: dict, rng: Random, mode: Mode) -> OrderResult:
    from cafe.sim import simulate_order as simulate

    return await simulate(profile, persona, menu, rng, mode=mode)


def profile_changes(current: Profile, new: Profile) -> dict:
    """Absolute values for the fields that changed, with zero for a removed dial."""
    changes = {}
    for field in ("base_dials", "emotion_weights"):
        before, after = getattr(current, field), getattr(new, field)
        dials = {name: after.get(name, 0.0) for name in sorted(before.keys() | after.keys())
                 if before.get(name, 0.0) != after.get(name, 0.0)}
        if dials:
            changes[field] = dials
    for field in ("pace", "upsell_level"):
        if getattr(current, field) != getattr(new, field):
            changes[field] = getattr(new, field)
    return changes


def _rebase_changes(current: Profile, proposed: Profile, base: Profile) -> dict:
    changes = profile_changes(current, proposed)
    for field, setting in changes.items():
        if isinstance(setting, dict):
            before, target = getattr(current, field), getattr(base, field)
            changes[field] = {name: round(target.get(name, 0.0) + value - before.get(name, 0.0), 10)
                              for name, value in setting.items()}
        else:
            changes[field] = round(getattr(base, field) + setting - getattr(current, field), 10)
    return changes


async def review_trial(store: Store, summary: TrialSummary, profile: Profile, mode: str,
                       source: str | None = None) -> None:
    source = source or store.trial_source(summary.trial_id)
    proposal = dict(await propose(store, summary.trial_id, mode=mode, source=source))
    input_summary = proposal.pop("input_summary", {})
    log.info("Reviewed %s trial %s with the %s reviewer (requested %s).",
             source, summary.trial_id, proposal.get("source", mode), mode)
    new_profile, report = validate(proposal, profile)
    valid_trials = [trial for trial in store.trials(source) if trial.valid]
    best_trial = max(valid_trials, key=lambda trial: trial.objective, default=None)

    if best_trial is not None and best_trial.objective - summary.objective > NOISE_MARGIN + 1e-10:
        base = store.profile(best_trial.weight_version_id)
        changes = _rebase_changes(profile, new_profile, base)
        new_profile, fallback_report = validate({"changes": changes}, replace(base, version=profile.version))
        report["fallback"] = {
            "trial_id": best_trial.trial_id,
            "weight_version_id": best_trial.weight_version_id,
            "objective": best_trial.objective,
            "validation": fallback_report,
        }

    report["profile"] = asdict(new_profile)
    accepted = bool(profile_changes(profile, new_profile))
    review_id = store.add_review(summary.trial_id, input_summary, proposal,
                                 proposal.get("rationale", ""), report, accepted)
    store.activate(store.add_weight_version(new_profile, review_id))


async def run_day(
    store: Store, day: int, personas: list[Persona], menu: dict, rng: Random, mode: Mode,
    *, orders_per_day: int = ORDERS_PER_DAY, day_seconds: float = 0,
    status: dict | None = None, review_mode: str | None = None,
    resume_trial_id: int | None = None, started_at: datetime | None = None,
    prepare_order: Callable[[int, OrderResult], Awaitable[OrderResult]] | None = None,
    on_trial_closed: Callable[[TrialSummary], Awaitable[None]] | None = None,
    review: bool = True,
) -> TrialSummary:
    """Run a trial, spacing its orders across a wall-clock day when requested."""
    if orders_per_day < 1:
        raise ValueError("Each trial needs at least one order.")
    version_id, profile = store.active_profile()
    trial_id = resume_trial_id if resume_trial_id is not None else store.start_trial(day, version_id)
    completed = len(store.orders(trial_id)) if resume_trial_id is not None else 0
    jobs = [(rng.choice(personas), rng.getrandbits(64)) for _ in range(orders_per_day)]
    started_at = started_at or datetime.now(UTC)
    deadline = started_at + timedelta(seconds=day_seconds)
    interval = day_seconds / orders_per_day
    clock = asyncio.get_running_loop().time
    start_time = clock() + (started_at - datetime.now(UTC)).total_seconds()

    if status is not None:
        status.update(day=day, trial_id=trial_id, orders_per_day=orders_per_day, orders_completed=completed,
                      day_started_at=started_at.isoformat(), day_ends_at=deadline.isoformat() if day_seconds else None)

    async def order_at(index):
        await asyncio.sleep(max(0.0, start_time + interval * index - clock()))
        persona, seed = jobs[index]
        return await simulate_order(profile, persona, menu, Random(seed), mode=mode)

    for offset in range(completed, len(jobs), MAX_CONCURRENT_ORDERS):
        batch = range(offset, min(offset + MAX_CONCURRENT_ORDERS, len(jobs)))
        tasks = [asyncio.create_task(order_at(index)) for index in batch]
        try:
            for index, task in zip(batch, tasks):
                if status is not None:
                    scheduled = started_at + timedelta(seconds=interval * index)
                    status.update(phase="running", next_update_at=scheduled.isoformat() if day_seconds else None)
                order = await task
                if prepare_order is not None:
                    order = await prepare_order(index, order)
                store.add_order(trial_id, order)
                if status is not None:
                    status["orders_completed"] = index + 1
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    remaining = start_time + day_seconds - clock()
    if remaining > 0:
        if status is not None:
            status.update(phase="waiting", next_update_at=deadline.isoformat())
        await asyncio.sleep(remaining)
    if status is not None and review:
        status.update(phase="reviewing", next_update_at=None)
    summary = store.close_trial(trial_id)
    if on_trial_closed is not None:
        await on_trial_closed(summary)
    if review:
        await review_trial(store, summary, profile, review_mode or mode)
    return summary
