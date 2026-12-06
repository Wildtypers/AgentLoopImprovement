"""Compare steering profiles in a matched, isolated cafe simulation."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack, closing
from dataclasses import asdict, dataclass, replace
from random import Random
from typing import Literal

from openai import APIError, RateLimitError
from starlette.websockets import WebSocket, WebSocketDisconnect, WebSocketState

from cafe.contract import Mode, OrderResult, Persona, Profile, TrialSummary, Utterance
from cafe.menu import load_menu
from cafe.scoring import SAT_FLOOR
from cafe.sim.cafe_agent import active_emotions, item_label
from cafe.store import Store
from kit.llm import LLM_KEYS

from .demo_audio import DemoAudio
from .demo_dialogue import generate_dialogue
from .loop import initial_profile, profile_changes, run_day
from .propose import propose
from .validate import MAX_GAIN_STEP, MAX_PACE_STEP, MAX_UPSELL_STEP, validate


DEMO_ORDERS = 6
DEMO_SEED = 1
MAX_SEARCH_ROUNDS = 10
ALTERNATIVE_TONES = ("serene", "playful_animated")
TONE_STEPS = 3
DRINKS = ("drip_coffee", "latte", "cold_brew")
DEMO_LINE_SECONDS = 0.65
Emit = Callable[[dict], Awaitable[None]]


@dataclass(frozen=True)
class Scenario:
    label: str
    description: str
    budget: Literal["low", "medium", "high"]
    patience: int
    mood: Literal["rushed", "neutral", "chatty", "grumpy"]
    tone_pref: Literal["warm", "efficient", "playful", "calm"]
    upsell_openness: float


SCENARIOS = {
    "commuter": Scenario("Rushed commuter", "Has a train to catch and prefers calm service.",
                         "low", 8, "rushed", "calm", 0.2),
    "regular": Scenario("Chatty regular", "Enjoys a playful conversation and is open to an add-on.",
                        "high", 12, "chatty", "playful", 0.85),
    "newcomer": Scenario("Skeptical newcomer", "Prefers a quiet tone and wants to stick to the order.",
                         "medium", 10, "grumpy", "calm", 0.2),
}


def _customer_option(key: str, scenario: Scenario) -> dict:
    return {"id": key, "label": scenario.label, "description": scenario.description}


def _drink_option(key: str, menu: dict) -> dict:
    return {"id": key, "label": item_label(key).capitalize(), "price": menu[key]["price"]}


def _options() -> dict:
    menu = load_menu()
    return {
        "scenarios": [_customer_option(key, scenario) for key, scenario in SCENARIOS.items()],
        "drinks": [_drink_option(key, menu) for key in DRINKS if key in menu],
        "external_available": bool(os.environ.get("CAFE_REVIEW_AGENT_URL", "").strip()),
        "audio_available": bool(os.environ.get("DEEPGRAM_API_KEY", "").strip()),
        "llm_available": _llm_available(),
        "satisfaction_floor": SAT_FLOOR,
    }


def _llm_available() -> bool:
    return any(os.environ.get(key, "").strip() for key in LLM_KEYS)


@dataclass
class _Playback:
    client: DemoAudio | None = None
    error: str | None = None

    async def render(self, line: Utterance, profile: Profile) -> tuple[dict, float]:
        if self.client is not None:
            try:
                return await self.client.render(line, profile)
            except Exception:
                self.client = None
                self.error = "Deepgram audio is unavailable. Continuing with text."
        if self.error is not None:
            error, self.error = self.error, None
            return {"audio_error": error}, 0
        return {}, 0


@dataclass(frozen=True)
class _ScoredTrial:
    profile: Profile
    summary: TrialSummary
    completed_orders: int

    @property
    def rank(self) -> tuple[bool, float]:
        return self.summary.valid, self.summary.objective


def _profile_key(profile: Profile) -> tuple:
    return (profile.voice, profile.pace, profile.upsell_level,
            tuple(sorted(profile.base_dials.items())), tuple(active_emotions(profile).items()))


def _trial_paths(profile: Profile, scale: float) -> list[tuple[str, list[Profile]]]:
    emotions = active_emotions(profile)
    emotion = max(emotions, key=emotions.__getitem__)
    paths = []
    for sign, pace_label, upsell_label, gain_label in (
        (-1, "Slower pace", "Less frequent upselling", "Lower"),
        (1, "Faster pace", "More frequent upselling", "Higher"),
    ):
        step = sign * scale
        for label, changes in (
            (pace_label, {"pace": profile.pace + step * MAX_PACE_STEP}),
            (upsell_label, {"upsell_level": profile.upsell_level + step * MAX_UPSELL_STEP}),
            (f"{gain_label} {item_label(emotion)} gain", {"emotion_weights": {emotion: emotions[emotion] + step * MAX_GAIN_STEP}}),
        ):
            candidate, _ = validate({"changes": changes}, profile)
            paths.append((label, [candidate]))

    # Explore a few bounded steps in each alternative tone, even when the first mix ties.
    for tone in ALTERNATIVE_TONES:
        if tone == emotion:
            continue
        candidate = profile
        path = []
        step = scale * MAX_GAIN_STEP
        for _ in range(TONE_STEPS):
            changes = {emotion: candidate.emotion_weights.get(emotion, 0) - step,
                       tone: candidate.emotion_weights.get(tone, 0) + step}
            candidate, _ = validate({"changes": {"emotion_weights": changes}}, candidate)
            path.append(candidate)
        paths.append((f"Shift toward {item_label(tone)}", path))
    return paths


async def _show_order(order: OrderResult, trial: _ScoredTrial, slot: str, emit: Emit,
                      playback: _Playback, delay: float) -> None:
    summary, profile = trial.summary, trial.profile
    sample = asdict(order)
    del sample["utterances"]
    for line in order.utterances:
        audio, seconds = await playback.render(line, profile)
        await emit({"type": "utterance", "day": summary.day, "slot": slot, **asdict(line), **audio})
        if delay and not seconds:
            await asyncio.sleep(delay / profile.pace if line.speaker == "cafe" else delay)
    await emit({"type": "result", "day": summary.day, "slot": slot, "order": sample,
                "summary": asdict(summary), "completed_orders": trial.completed_orders})


async def run_demo(scenario: str, drink: str, review_mode: str, emit: Emit, *, delay: float = 0,
                   audio: bool = False, dialogue_mode: Mode = "rule") -> None:
    """Search in both directions using the same matched orders for every trial."""
    if scenario not in SCENARIOS:
        raise ValueError("Choose a customer from the list.")
    menu = load_menu()
    if drink not in DRINKS or drink not in menu:
        raise ValueError("Choose a drink from the menu.")
    if review_mode not in {"rule", "external"}:
        raise ValueError("Choose a supported review mode.")
    if dialogue_mode not in {"rule", "llm"}:
        raise ValueError("Choose a supported dialogue mode.")
    if dialogue_mode == "llm" and not _llm_available():
        raise ValueError("Set a Groq, Gemini, or OpenAI key to generate dialogue.")

    preset = SCENARIOS[scenario]
    customer = _customer_option(scenario, preset)
    drink_option = _drink_option(drink, menu)
    persona = Persona(1, preset.budget, preset.patience, preset.mood, preset.tone_pref,
                      preset.upsell_openness, [drink])
    dialogue_unavailable: str | None = None
    featured_dialogue: dict[int, tuple[OrderResult, str, str | None]] = {}
    tested: dict[tuple, _ScoredTrial] = {}
    async with AsyncExitStack() as cleanup:
        store = cleanup.enter_context(closing(Store(":memory:", menu)))
        playback = _Playback()
        if audio:
            try:
                playback.client = await DemoAudio.from_env()
            except Exception:
                playback.error = "Deepgram audio is unavailable. Continuing with text."
            else:
                cleanup.push_async_callback(playback.client.close)

        async def score(profile: Profile, label: str, round_number: int = 0,
                        center: _ScoredTrial | None = None) -> _ScoredTrial:
            key = _profile_key(profile)
            if key in tested:
                return tested[key]
            day = len(tested) + 1
            profile = replace(profile, version=day)
            store.activate(store.add_weight_version(profile))
            summary = await run_day(store, day, [persona], menu, Random(DEMO_SEED), "rule",
                                    orders_per_day=DEMO_ORDERS, review=False)
            completed = sum(order.completed for order, _, _ in store.orders(summary.trial_id))
            trial = _ScoredTrial(profile, summary, completed)
            tested[key] = trial
            await emit({"type": "trial_score", "day": day, "round": round_number, "label": label,
                        "base_day": center.summary.day if center else None, "profile": asdict(profile),
                        "summary": asdict(summary), "completed_orders": completed,
                        "changes": profile_changes(center.profile, profile) if center else {}})
            return trial

        async def present(trial: _ScoredTrial, slot: str) -> None:
            nonlocal dialogue_unavailable
            day, profile = trial.summary.day, trial.profile
            await emit({"type": "trial", "day": day, "slot": slot, "profile": asdict(profile),
                        "customer": customer, "drink": drink_option, "orders_per_day": DEMO_ORDERS})
            order = store.orders(trial.summary.trial_id)[0][0]
            if dialogue_mode == "llm":
                if day not in featured_dialogue:
                    source = "rule"
                    if dialogue_unavailable is None:
                        try:
                            order = await generate_dialogue(order, persona, profile)
                        except RateLimitError:
                            dialogue_unavailable = "The dialogue provider returned HTTP 429. Using scripted dialogue for this run."
                        except (APIError, TimeoutError, ValueError):
                            dialogue_unavailable = "The dialogue provider couldn't generate this conversation. Using scripted dialogue for this run."
                        else:
                            source = "llm"
                    featured_dialogue[day] = (order, source, dialogue_unavailable)
                order, source, message = featured_dialogue[day]
                event = {"type": "dialogue", "day": day, "slot": slot, "source": source}
                if message is not None:
                    event["message"] = message
                await emit(event)
            await _show_order(order, trial, slot, emit, playback, delay)

        baseline = await score(initial_profile(), "Baseline")
        await present(baseline, "baseline")
        proposal = await propose(store, baseline.summary.trial_id, mode=review_mode)
        suggested, _ = validate(proposal, baseline.profile)
        decision = {
            "type": "review", "day": baseline.summary.day, "source": proposal["source"],
            "rationale": proposal.get("rationale", ""), "expected_effect": proposal.get("expected_effect", ""),
            "previous_profile": asdict(baseline.profile), "profile": asdict(suggested),
            "changes": profile_changes(baseline.profile, suggested),
        }
        if "reviewer_error" in proposal:
            decision["reviewer_error"] = proposal["reviewer_error"]
        await emit(decision)

        winner = baseline
        scale = 1.0
        stop_reason = "round_limit"
        for round_number in range(1, MAX_SEARCH_ROUNDS + 1):
            center = winner
            paths = _trial_paths(center.profile, scale)
            if round_number == 1:
                paths.append(("Reviewer suggestion", [suggested]))
            for label, path in paths:
                previous = center
                for step, candidate in enumerate(path, 1):
                    step_label = f"{label} · step {step}" if len(path) > 1 else label
                    trial = await score(candidate, step_label, round_number, previous)
                    if trial.rank > winner.rank:
                        winner = trial
                    previous = trial
            if winner is center:
                if scale == 0.5:
                    stop_reason = "no_improvement"
                    break
                scale = 0.5

        store.activate(winner.summary.weight_version_id)
        await present(winner, "winner")
        await emit({"type": "finished", "profile": asdict(winner.profile), "winner_day": winner.summary.day,
                    "trials_run": len(tested), "rounds_run": round_number, "stop_reason": stop_reason})


async def demo_socket(socket: WebSocket) -> None:
    scheme = "https" if socket.url.scheme == "wss" else "http"
    origin = socket.headers.get("origin")
    if origin is not None and origin != f"{scheme}://{socket.url.netloc}":
        await socket.close(code=1008)
        return

    async def wait_for_disconnect() -> None:
        while (await socket.receive())["type"] != "websocket.disconnect":
            pass

    await socket.accept()
    try:
        await socket.send_json({"type": "ready", **_options()})
        request = await socket.receive_json()
        if not isinstance(request, dict) or request.get("type") != "start":
            raise ValueError("Start the simulation from the demo screen.")
        scenario = request.get("scenario", "")
        drink = request.get("drink", "")
        review_mode = request.get("review_mode", "rule")
        dialogue_mode = request.get("dialogue_mode", "rule")
        audio = request.get("audio", False)
        if not all(isinstance(value, str) for value in (scenario, drink, review_mode, dialogue_mode)) or not isinstance(audio, bool):
            raise ValueError("Choose a customer, drink, and playback settings.")
        run = asyncio.create_task(run_demo(scenario, drink, review_mode, socket.send_json, delay=DEMO_LINE_SECONDS,
                                           audio=audio, dialogue_mode=dialogue_mode))
        disconnected = asyncio.create_task(wait_for_disconnect())
        try:
            done, _ = await asyncio.wait((run, disconnected), return_when=asyncio.FIRST_COMPLETED)
            if run in done:
                run.result()
        finally:
            for task in (run, disconnected):
                if not task.done():
                    task.cancel()
            await asyncio.gather(run, disconnected, return_exceptions=True)
    except WebSocketDisconnect:
        return
    except ValueError as exc:
        await socket.send_json({"type": "error", "message": str(exc)})
    finally:
        if socket.client_state == WebSocketState.CONNECTED and socket.application_state == WebSocketState.CONNECTED:
            await socket.close()
