"""Save live cafe orders and review a live trial once it has enough of them."""

from __future__ import annotations

import asyncio
import logging
import os
from contextlib import closing
from pathlib import Path

from cafe.contract import OrderResult, TrialSummary

from .loop import review_trial


DEFAULT_LIVE_REVIEW_EVERY = 5
STORE_TIMEOUT_SECONDS = 5.0
log = logging.getLogger(__name__)


def live_review_every() -> int:
    """Orders per live trial before it is closed and reviewed (env LIVE_REVIEW_EVERY)."""
    try:
        return max(1, int(os.environ.get("LIVE_REVIEW_EVERY", DEFAULT_LIVE_REVIEW_EVERY)))
    except ValueError:
        return DEFAULT_LIVE_REVIEW_EVERY


def _store(path: Path):
    from cafe.store import Store

    return closing(Store(str(path), timeout=STORE_TIMEOUT_SECONDS))


class LiveRecorder:
    """One per database: every live socket writes through it, so reviews never overlap."""

    def __init__(self, path: Path, review_mode: str = "rule"):
        self.path = path
        self.review_mode = review_mode
        self._write_lock = asyncio.Lock()
        self._review_lock = asyncio.Lock()
        self._tasks: set[asyncio.Task] = set()

    def _write(self, result: OrderResult, weight_version_id: int) -> TrialSummary | None:
        with _store(self.path) as store:
            trial_id = store.open_live_trial(weight_version_id)
            store.add_order(trial_id, result)
            if store.order_count(trial_id) >= live_review_every():
                return store.close_trial(trial_id)
        return None

    async def record(self, result: OrderResult, weight_version_id: int) -> None:
        """Save one live order; start a background review when its trial fills up."""
        try:
            async with self._write_lock:
                summary = await asyncio.to_thread(self._write, result, weight_version_id)
        except Exception as error:
            log.warning("Live order could not be saved (%s)", type(error).__name__)
            return
        if summary is not None:
            task = asyncio.create_task(self._review(summary))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    def _review_sync(self, summary: TrialSummary) -> None:
        async def review() -> None:
            with _store(self.path) as store:
                profile = store.profile(summary.weight_version_id)
                await review_trial(store, summary, profile, self.review_mode, source="live")

        asyncio.run(review())

    async def _review(self, summary: TrialSummary) -> None:
        try:
            async with self._review_lock:
                await asyncio.to_thread(self._review_sync, summary)
            log.info("Reviewed live trial %s after %s orders.", summary.trial_id, summary.n_orders)
        except Exception as error:
            log.warning("Live trial review failed (%s)", type(error).__name__)

    async def drain(self) -> None:
        """Wait for pending reviews (tests and shutdown)."""
        while self._tasks:
            await asyncio.gather(*tuple(self._tasks), return_exceptions=True)
