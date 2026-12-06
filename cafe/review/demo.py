"""Play a matched, isolated cafe simulation for a dashboard visitor."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack, closing
from dataclasses import asdict, dataclass
from random import Random
from typing import Literal

from openai import APIError, RateLimitError
from starlette.websockets import WebSocket, WebSocketDisconnect, WebSocketState

from cafe.contract import Mode, OrderResult, Persona, Profile, TrialSummary, Utterance
from cafe.menu import load_menu
from cafe.sim.cafe_agent import item_label
from cafe.store import Store
from kit.llm import LLM_KEYS

from .demo_audio import DemoAudio
from .demo_dialogue import generate_dialogue
from .loop import initial_profile, profile_changes, run_day


DEMO_ORDERS = 6
DEMO_SEED = 1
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


async def _show_order(store: Store, summary: TrialSummary, emit: Emit, profile: Profile,
                      playback: _Playback, delay: float) -> None:
    orders = [order for order, _, _ in store.orders(summary.trial_id)]
    order = orders[0]
    sample = asdict(order)
    del sample["utterances"]
    for line in order.utterances:
        audio, seconds = await playback.render(line, profile)
        await emit({"type": "utterance", "day": summary.day, **asdict(line), **audio})
        if delay and not seconds:
            await asyncio.sleep(delay / profile.pace if line.speaker == "cafe" else delay)
    await emit({"type": "result", "day": summary.day, "order": sample, "summary": asdict(summary),
                "completed_orders": sum(result.completed for result in orders)})


async def run_demo(scenario: str, drink: str, review_mode: str, emit: Emit, *, delay: float = 0,
                   audio: bool = False, dialogue_mode: Mode = "rule") -> None:
    """Review two trials with matched customers, budgets, and random draws."""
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
    dialogue_unavailable = None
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
        store.activate(store.add_weight_version(initial_profile()))
        for day in (1, 2):
            _, profile = store.active_profile()
            await emit({"type": "trial", "day": day, "profile": asdict(profile), "customer": customer,
                        "drink": drink_option, "orders_per_day": DEMO_ORDERS})

            async def prepare_order(index: int, order: OrderResult) -> OrderResult:
                nonlocal dialogue_unavailable
                if index != 0:
                    return order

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

                event = {"type": "dialogue", "day": day, "source": source}
                if dialogue_unavailable is not None:
                    event["message"] = dialogue_unavailable
                await emit(event)
                return order

            async def show_order(summary: TrialSummary) -> None:
                await _show_order(store, summary, emit, profile, playback, delay)

            summary = await run_day(store, day, [persona], menu, Random(DEMO_SEED), "rule",
                                    orders_per_day=DEMO_ORDERS, review_mode=review_mode,
                                    prepare_order=prepare_order if dialogue_mode == "llm" else None,
                                    on_trial_closed=show_order)
            _, updated = store.active_profile()
            saved = store.conn.execute("SELECT rationale, proposal_json FROM reviews WHERE trial_id = ?",
                                       (summary.trial_id,)).fetchone()
            proposal = json.loads(saved["proposal_json"])
            decision = {
                "type": "review", "day": day, "source": proposal["source"], "rationale": saved["rationale"],
                "expected_effect": proposal.get("expected_effect", ""), "previous_profile": asdict(profile),
                "profile": asdict(updated), "changes": profile_changes(profile, updated),
            }
            if "reviewer_error" in proposal:
                decision["reviewer_error"] = proposal["reviewer_error"]
            await emit(decision)
            if day == 1 and delay:
                await asyncio.sleep(delay * 1.5)
        await emit({"type": "finished", "profile": asdict(store.active_profile()[1])})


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
