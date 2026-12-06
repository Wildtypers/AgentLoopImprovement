"""Text to speech, with steering.

    tts = await Tts.from_env()
    async for pcm in tts.speak("flux-kit-en", "Hello there!", {"excited": 0.8}):
        ...                                   # PCM16, 24 kHz, mono

With STEER_URL and STEER_TOKEN in .env, lines go to the steering gateway, and dials like
{"excited": 0.8} change how they sound. Without them (or if the gateway is down), lines go to
plain Deepgram Flux TTS and the dials are ignored. Everything else works the same.

The gateway's rules (STEERING.md, section 9): one sentence per request, chain sentences with
`context_id` so the voice carries over, buffer ~0.75 s before playing, and retry 429/503.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import AsyncIterator

import aiohttp

log = logging.getLogger("kit")

SAMPLE_RATE = 24000  # PCM16 mono
BUFFER_BYTES = 36000  # 0.75 s: hold back this much before the first chunk, so steering never stutters
RETRY_WAITS = (0.5, 1.5, 4.0)  # before each retry of a 429 (too fast) or 503 (busy)
PLAIN_URL = "https://api.deepgram.com/v2/speak"
TIMEOUT = aiohttp.ClientTimeout(total=None, sock_connect=5, sock_read=30)


class Tts:
    def __init__(self, deepgram_key: str, steer_url: str = "", steer_token: str = ""):
        self.deepgram_key = deepgram_key
        self.steer_url = steer_url.rstrip("/")
        self.steer_token = steer_token
        self.steering = False  # True once the gateway answered
        self.note = ""  # why steering is off
        self.dials: dict[str, str] = {}  # every dial the gateway has: name -> group (emotion, accent, character)
        self.voices: list[str] = []
        self._contexts: dict[str, str] = {}  # voice -> last x-context-id, so the voice carries over
        self._http: aiohttp.ClientSession | None = None

    @classmethod
    async def from_env(cls) -> Tts:
        tts = cls(os.environ["DEEPGRAM_API_KEY"], os.environ.get("STEER_URL", ""),
                  os.environ.get("STEER_TOKEN", ""))
        try:
            await tts.connect()
        except asyncio.CancelledError:
            await tts.close()
            raise
        return tts

    async def connect(self) -> None:
        """Check the gateway and load its voices and dials. Falls back to plain Flux TTS if it can't."""
        if not (self.steer_url and self.steer_token):
            self.note = "STEER_URL and STEER_TOKEN aren't in .env"
            return
        try:
            self.dials = {d["name"]: d.get("group", "") for d in (await self._get("/dials"))["dials"]}
            self.voices = (await self._get("/voices"))["voices"]
            self.steering = True
        except Exception as e:
            self.note = str(e) or type(e).__name__

    def emotions(self) -> list[str]:
        """The emotion dials (angry, whisper, ...). Without steering, a short list so tagging still works."""
        found = [name for name, group in self.dials.items() if group == "emotion"]
        return found or ["excited", "curious", "sarcastic", "sympathetic", "serene", "angry", "sad",
                         "whisper", "confident", "playful_chill", "skeptical", "joyful"]

    async def speak(self, voice: str, text: str, dials: dict[str, float], *,
                    pace: float | None = None) -> AsyncIterator[bytes]:
        """Say one sentence with optional gateway pace. Yields PCM16 at 24 kHz."""
        chunks = self._steer(voice, text, dials, pace=pace) if self.steering else self._plain(voice, text)
        held = bytearray()
        async for chunk in chunks:
            if held is not None:
                held += chunk
                if len(held) >= BUFFER_BYTES:
                    yield bytes(held)
                    held = None
            else:
                yield chunk
        if held:
            yield bytes(held)

    async def close(self) -> None:
        if self._http is not None:
            await self._http.close()

    # -- the two backends ------------------------------------------------------------------------

    async def _steer(self, voice: str, text: str, dials: dict[str, float], *,
                     pace: float | None = None) -> AsyncIterator[bytes]:
        body = {"voice": voice, "text": text[:600], "dials": dials, "context_id": self._contexts.get(voice)}
        if pace is not None:
            body["pace"] = pace
        headers = {"Authorization": f"Bearer {self.steer_token}"}
        for wait in (*RETRY_WAITS, None):
            async with self._session().post(f"{self.steer_url}/speak", json=body, headers=headers) as resp:
                if resp.status == 200:
                    if resp.headers.get("x-context-id"):
                        self._contexts[voice] = resp.headers["x-context-id"]
                    async for chunk in _whole_samples(resp):
                        yield chunk
                    return
                error = f"steering {resp.status}: {(await resp.text())[:200]}"
            if wait is None or resp.status not in (429, 503):
                raise RuntimeError(error)
            log.warning(f"{error}; retrying in {wait} s")
            await asyncio.sleep(wait)

    async def _plain(self, voice: str, text: str) -> AsyncIterator[bytes]:
        params = {"model": voice, "encoding": "linear16", "sample_rate": str(SAMPLE_RATE), "container": "none"}
        headers = {"Authorization": f"Token {self.deepgram_key}"}
        async with self._session().post(PLAIN_URL, params=params, json={"text": text}, headers=headers) as resp:
            if resp.status != 200:
                raise RuntimeError(f"Flux TTS {resp.status}: {(await resp.text())[:200]}")
            async for chunk in _whole_samples(resp):
                yield chunk

    def _session(self) -> aiohttp.ClientSession:
        if self._http is None or self._http.closed:
            self._http = aiohttp.ClientSession(timeout=TIMEOUT)
        return self._http

    async def _get(self, path: str) -> dict:
        headers = {"Authorization": f"Bearer {self.steer_token}"}
        async with self._session().get(self.steer_url + path, headers=headers,
                                       timeout=aiohttp.ClientTimeout(total=8)) as resp:
            if resp.status != 200:
                raise RuntimeError(f"steering gateway said {resp.status}: {(await resp.text())[:200]}")
            return await resp.json(content_type=None)


async def _whole_samples(resp: aiohttp.ClientResponse) -> AsyncIterator[bytes]:
    """The response body in chunks that never split a 16-bit sample."""
    spare = b""
    async for chunk in resp.content.iter_chunked(4800):
        chunk = spare + chunk
        cut = len(chunk) // 2 * 2
        spare = chunk[cut:]
        if cut:
            yield chunk[:cut]
