"""A live cafe conversation using the active SQLite steering profile."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
from collections import deque
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from random import Random
from time import monotonic
from typing import Literal

from openai import APIError, APIStatusError, RateLimitError
from starlette.websockets import WebSocket, WebSocketDisconnect, WebSocketState

from cafe.contract import Profile, Utterance
from cafe.menu import load_menu
from cafe.sim.cafe_agent import cafe_line, cafe_system_prompt, generated_cafe_line
from cafe.store import profile_from_json
from kit import llm
from kit.stt import Ears

from .demo_audio import DemoAudio
from .live_order import LiveOrder, items_prompt
from .live_provider import MANAGED_MODEL, managed_reply
from .live_record import LiveRecorder
from .loop import initial_profile


MAX_INPUT_CHARS = 1000
MAX_REPLY_CHARS = 600
MAX_MIC_BYTES = 32_000  # One second of mono PCM16 at 16 kHz.
HISTORY_MESSAGES = 12
REPLY_TIMEOUT = 20
ECHO_TAIL_SECONDS = 0.35
ProfileSource = Literal["database", "initial"]
log = logging.getLogger(__name__)

LIVE_INSTRUCTIONS = (
    "You are speaking with the customer in real time. Respond to their latest message, keep track of "
    "their requested items, and ask a short follow-up when needed. Quote only the listed menu prices. "
    "You can summarize an order in this conversation. Do not claim to have charged money, accepted "
    "payment, submitted an order to a real store, or taken another action outside the conversation."
)


def active_live_profile(path: Path) -> tuple[Profile, ProfileSource, int | None]:
    """Read the active steering profile without creating or modifying the store."""
    if path.is_file():
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.5)) as db:
            table = db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'weight_versions'").fetchone()
            if table is not None:
                row = db.execute("SELECT id, profile_json FROM weight_versions WHERE status = 'active' LIMIT 1").fetchone()
                if row is not None:
                    return profile_from_json(row[1]), "database", row[0]
    return initial_profile(), "initial", None


def _key_rejected(error: APIStatusError) -> bool:
    if error.status_code in {401, 403}:
        return True
    if error.status_code != 400:
        return False
    details = f"{error.message} {error.body}".lower()
    return any(wording in details for wording in ("invalid auth key", "invalid api key", "api key not valid", "api_key_invalid"))


class _LiveCafe:
    def __init__(self, socket: WebSocket, path: Path, recorder: LiveRecorder | None = None):
        self.socket = socket
        self.path = path
        self.recorder = recorder
        self.menu = load_menu()
        self.profile = initial_profile()
        self.profile_source: ProfileSource = "initial"
        self.profile_id: int | None = None
        self.order = LiveOrder()
        self.order_profile_id: int | None = None  # version that spoke this order's latest reply
        self.utterances: list[Utterance] = []      # full transcript; history below is trimmed
        self._saved = False
        self._save_tasks: set[asyncio.Task] = set()
        self.history: deque[dict[str, str]] = deque(maxlen=HISTORY_MESSAGES)
        self.rng = Random()
        self.deepgram_key = os.environ.get("DEEPGRAM_API_KEY", "").strip()
        self.voice_available = bool(self.deepgram_key)
        self.direct_model = any(os.environ.get(key, "").strip() for key in llm.LLM_KEYS)
        self.use_managed_model = self.voice_available and not self.direct_model
        self.llm_available = self.direct_model or self.use_managed_model
        self.voice: DemoAudio | None = None
        self.ears: Ears | None = None
        self.mic_audio = True
        self.quiet_until = 0.0
        self._mic_generation = 0
        self._mic_tasks: set[asyncio.Task] = set()
        self._reply_task: asyncio.Task | None = None
        self._send_lock = asyncio.Lock()
        self._closed = False

    async def send(self, kind: str, **data) -> None:
        async with self._send_lock:
            if (not self._closed and self.socket.application_state == WebSocketState.CONNECTED
                    and self.socket.client_state == WebSocketState.CONNECTED):
                try:
                    await self.socket.send_json({"type": kind, **data})
                except (WebSocketDisconnect, OSError):
                    self._closed = True

    async def error(self, scope: str, message: str) -> None:
        await self.send("error", scope=scope, message=message)

    async def refresh_profile(self, *, report_change: bool = False) -> None:
        try:
            profile, source, profile_id = await asyncio.to_thread(active_live_profile, self.path)
        except (OSError, sqlite3.Error, ValueError, TypeError):
            await self.error("connection", "The steering profile could not be loaded. Using the last available settings.")
            return
        changed = (profile, source, profile_id) != (self.profile, self.profile_source, self.profile_id)
        self.profile, self.profile_source, self.profile_id = profile, source, profile_id
        if changed and report_change:
            await self.send("profile", profile=asdict(profile), profile_source=source, profile_id=profile_id)

    async def start(self) -> None:
        await self.refresh_profile()
        await self.send("ready", profile=asdict(self.profile), profile_source=self.profile_source, profile_id=self.profile_id,
                        model=self.model_label, mic_available=self.voice_available,
                        audio_available=self.voice_available, llm_available=self.llm_available,
                        order=self.order.snapshot())

    @property
    def model_label(self) -> str | None:
        if self.use_managed_model:
            return f"{MANAGED_MODEL} via Deepgram"
        return llm.model() if self.direct_model else None

    @property
    def replying(self) -> bool:
        return self._reply_task is not None and not self._reply_task.done()

    def feed(self, pcm: bytes) -> None:
        if (self.ears is not None and self.order.phase != "closed" and
                0 < len(pcm) <= MAX_MIC_BYTES and len(pcm) % 2 == 0):
            if self.replying or monotonic() < self.quiet_until:
                pcm = bytes(len(pcm))
            self.ears.feed(pcm)

    async def command(self, raw: str) -> None:
        try:
            message = json.loads(raw)
        except ValueError:
            await self.error("input", "Send a valid café message.")
            return
        if not isinstance(message, dict):
            await self.error("input", "Send a valid café message.")
            return

        match message.get("type"):
            case "text":
                text, audio = message.get("text"), message.get("audio", False)
                if not isinstance(text, str) or not text.strip() or len(text.strip()) > MAX_INPUT_CHARS or not isinstance(audio, bool):
                    await self.error("input", f"Send a message between 1 and {MAX_INPUT_CHARS} characters.")
                    return
                await self.begin_reply(text.strip(), audio)
            case "mic":
                enabled, audio = message.get("enabled"), message.get("audio", True)
                if not isinstance(enabled, bool) or not isinstance(audio, bool):
                    await self.error("input", "Choose valid microphone settings.")
                    return
                await self.set_mic(enabled, audio)
            case "reset":
                await self.reset()
            case _:
                await self.error("input", "Unknown café command.")

    async def set_mic(self, enabled: bool, audio: bool = True) -> None:
        self.mic_audio = audio
        enabled = enabled and self.order.phase != "closed"
        if enabled and self.ears is None:
            if not self.voice_available:
                await self.error("mic", "Configure a Deepgram key to use the microphone. You can still type.")
                await self.send("mic", enabled=False)
                return
            self._mic_generation += 1
            generation = self._mic_generation
            self.ears = Ears(self.deepgram_key, lambda kind, text: self.heard(generation, kind, text))
            self.ears.start()
        elif not enabled:
            await self.close_mic()
        await self.send("mic", enabled=self.ears is not None)

    def heard(self, generation: int, kind: str, text: str) -> None:
        if self._closed or generation != self._mic_generation:
            return
        task = asyncio.create_task(self.handle_mic_event(generation, kind, text))
        self._mic_tasks.add(task)
        task.add_done_callback(self._mic_tasks.discard)

    async def handle_mic_event(self, generation: int, kind: str, text: str) -> None:
        if self._closed or generation != self._mic_generation or self.order.phase == "closed":
            return
        if kind == "error":
            await self.close_mic()
            if self._mic_generation == generation + 1:
                await self.send("mic", enabled=False)
                await self.error("mic", "Deepgram speech recognition stopped. Turn the microphone back on to retry.")
        elif not self.replying and monotonic() >= self.quiet_until:
            if kind == "partial" and text.strip():
                await self.send("partial", text=text[:MAX_INPUT_CHARS])
            elif kind == "end" and text.strip():
                await self.begin_reply(text.strip()[:MAX_INPUT_CHARS], self.mic_audio)

    async def begin_reply(self, text: str, audio: bool) -> None:
        if self.order.phase == "closed":
            await self.error("input", "This order has ended. Start a new order to continue.")
            return
        if self.replying:
            await self.error("input", "Wait for the café agent's current reply.")
            return
        if not self.llm_available:
            await self.error("llm", "Configure Deepgram, Gemini, Groq, or OpenAI in .env to talk to the café agent.")
            await self.send("done")
            return
        self._reply_task = asyncio.create_task(self.reply(text, audio))

    async def reply(self, text: str, audio: bool) -> None:
        try:
            await self.send("user", text=text)
            await self.send("thinking")
            await self.refresh_profile(report_change=True)
            profile = self.profile
            user_message = {"role": "user", "content": text}
            previous_order = self.order.snapshot()
            reply = self.order.resolve(text)
            if reply is None:
                prompt = "\n\n".join((cafe_system_prompt(profile, self.menu), LIVE_INSTRUCTIONS,
                                      self.order.instruction(text)))
                generated = await self.generate(prompt, user_message)
                reply = self.order.resolve(text, generated[:MAX_REPLY_CHARS])
            if self.order.phase == "closed":
                line = Utterance("cafe", reply or "", profile.base_dials.copy())
            else:
                line = generated_cafe_line(profile, reply or "", cafe_line(profile, "", self.rng))
            if not line.text:
                await self.error("llm", "The café agent returned an empty reply. Try again.")
            else:
                self.history.extend((user_message, {"role": "assistant", "content": line.text}))
                self.utterances.extend((Utterance("customer", text), line))
                self.order_profile_id = self.profile_id
                if self.order.phase == "closed":
                    self._schedule_save()
                steering = {"profile_id": self.profile_id, "voice": profile.voice, "pace": profile.pace,
                            "upsell_level": profile.upsell_level}
                await self.send("reply", text=line.text, dials=line.dials, profile_version=profile.version, steering=steering)
                order = self.order.snapshot()
                if order != previous_order:
                    await self.send("order", **order)
                if self.order.phase == "closed" and self.ears is not None:
                    await self.set_mic(False)
                if audio:
                    await self.speak(line, profile)
        except RateLimitError:
            await self.error("llm", "The model returned HTTP 429. Wait a moment, then send your message again.")
        except TimeoutError:
            await self.error("llm", "The café agent took too long to reply. Try sending your message again.")
        except APIStatusError as error:
            message = ("The model rejected its API key. Update the key in .env and restart the café server."
                       if _key_rejected(error) else "The model could not reply. Check the provider configuration or try again.")
            await self.error("llm", message)
        except (APIError, KeyError):
            await self.error("llm", "The model could not reply. Check the provider configuration or try again.")
        except Exception as error:
            log.warning("Live café reply failed (%s)", type(error).__name__)
            await self.error("llm", "The café agent could not finish this reply. Try again.")
        await self.send("done")

    def _schedule_save(self) -> None:
        """Save the finished order in the background so the reply path never waits."""
        if self._saved:
            return
        self._saved = True
        task = asyncio.create_task(self._save(self.order, list(self.utterances), self.order_profile_id))
        self._save_tasks.add(task)
        task.add_done_callback(self._save_tasks.discard)

    async def _save(self, order: LiveOrder, utterances: list[Utterance], profile_id: int | None) -> None:
        if self.recorder is None or profile_id is None or not any(line.speaker == "customer" for line in utterances):
            return
        try:
            if order.reached_checkout:
                await self._extract_items(order, utterances)
            await self.recorder.record(order.to_result(utterances), profile_id)
        except Exception as error:
            log.warning("Live order could not be recorded (%s)", type(error).__name__)

    async def _extract_items(self, order: LiveOrder, utterances: list[Utterance]) -> None:
        transcript = "\n".join(f"{line.speaker}: {line.text[:MAX_INPUT_CHARS]}" for line in utterances)
        try:
            async with asyncio.timeout(REPLY_TIMEOUT):
                text = await self.generate(items_prompt(self.menu), {"role": "user", "content": transcript},
                                           history=())
        except Exception as error:
            log.warning("Live order items could not be extracted (%s)", type(error).__name__)
            return
        order.record_items(text, self.menu)

    async def generate(self, prompt: str, user_message: dict[str, str], history=None) -> str:
        history = list(self.history if history is None else history)
        if not self.use_managed_model:
            messages = [{"role": "system", "content": prompt}, *history, user_message]
            try:
                async with llm.client() as client, asyncio.timeout(REPLY_TIMEOUT):
                    result = await client.with_options(max_retries=0).chat.completions.create(
                        model=llm.model(), messages=messages,
                    )
            except APIStatusError as error:
                if not self.voice_available or not _key_rejected(error):
                    raise
                self.use_managed_model = True
                await self.send("model", model=self.model_label)
            else:
                return (result.choices[0].message.content or "") if result.choices else ""

        return await managed_reply(self.deepgram_key, prompt, history, user_message["content"])

    async def speak(self, line: Utterance, profile: Profile) -> None:
        if not self.voice_available:
            await self.error("audio", "Configure a Deepgram key to hear the café agent.")
            return
        try:
            if self.voice is None:
                self.voice = await DemoAudio.from_env()
            payload, seconds = await self.voice.render(line, profile)
        except Exception as error:
            log.warning("Live café audio failed (%s)", type(error).__name__)
            await self.error("audio", "Deepgram audio could not play. The reply is available in text.")
            return
        await self.send("audio", **payload)
        self.quiet_until = monotonic() + seconds + ECHO_TAIL_SECONDS

    async def cancel_reply(self) -> None:
        if self._reply_task is not None:
            self._reply_task.cancel()
            await asyncio.gather(self._reply_task, return_exceptions=True)
            self._reply_task = None

    def detach_mic(self) -> Ears | None:
        self._mic_generation += 1
        ears, self.ears = self.ears, None
        return ears

    async def close_mic(self) -> None:
        ears = self.detach_mic()
        if ears is not None:
            await ears.close()

    async def reset(self) -> None:
        ears = self.detach_mic()
        await self.cancel_reply()
        self._schedule_save()  # A new order abandons this one; before checkout it is a walk-out.
        self.history.clear()
        self.order = LiveOrder()
        self.utterances = []
        self._saved = False
        self.quiet_until = monotonic() + ECHO_TAIL_SECONDS
        await self.send("reset", order=self.order.snapshot())
        if ears is not None:
            await ears.close()
            await self.set_mic(True, self.mic_audio)

    async def close(self) -> None:
        self._closed = True
        await self.cancel_reply()
        self._schedule_save()  # A disconnect before checkout is a walk-out.
        saves = tuple(self._save_tasks)
        callbacks = tuple(self._mic_tasks)
        for task in callbacks:
            task.cancel()
        await asyncio.gather(*callbacks, return_exceptions=True)
        await self.close_mic()
        if self.voice is not None:
            await self.voice.close()
        if saves:
            # Finish the write even if the server cancels this handler.
            await asyncio.shield(asyncio.gather(*saves, return_exceptions=True))


def live_socket(db_path: str | Path, review_mode: str = "rule"):
    """Build the WebSocket route for a local live cafe session."""
    path = Path(db_path).resolve()
    recorder = LiveRecorder(path, review_mode)

    async def endpoint(socket: WebSocket) -> None:
        scheme = "https" if socket.url.scheme == "wss" else "http"
        origin = socket.headers.get("origin")
        if origin is not None and origin != f"{scheme}://{socket.url.netloc}":
            await socket.close(code=1008)
            return

        await socket.accept()
        session = _LiveCafe(socket, path, recorder)
        try:
            await session.start()
            while True:
                message = await socket.receive()
                if message["type"] == "websocket.disconnect":
                    break
                if message.get("bytes") is not None:
                    session.feed(message["bytes"])
                elif message.get("text") is not None:
                    await session.command(message["text"])
        except WebSocketDisconnect:
            pass
        finally:
            await session.close()

    endpoint.recorder = recorder
    return endpoint
