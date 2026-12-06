"""Speech to text: Deepgram Flux over a WebSocket.

    ears = Ears(key, on_event)
    ears.start()
    ears.feed(pcm)        # PCM16, 16 kHz, mono, from the browser mic
    await ears.close()

Flux doesn't just transcribe: it tells you when someone starts talking and when they've finished
their turn. `on_event` gets one of:

    ("start", text)       you started talking (a good moment to stop the agent: barge-in)
    ("partial", text)     what you've said so far
    ("end", text)         you finished your turn: time to answer
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable

import aiohttp

log = logging.getLogger("kit")

URL = "wss://api.deepgram.com/v2/listen"
PARAMS = {"model": "flux-general-en", "encoding": "linear16", "sample_rate": "16000", "eot_threshold": "0.7"}
CHUNK = 2560  # 80 ms of audio: the size Flux likes


class Ears:
    def __init__(self, api_key: str, on_event: Callable[[str, str], None]):
        self._key = api_key
        self._on_event = on_event
        self._audio: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=200)
        self._pending = bytearray()
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    def feed(self, pcm: bytes) -> None:
        self._pending += pcm
        while len(self._pending) >= CHUNK:
            if self._audio.full():  # Flux fell behind: drop the oldest audio
                self._audio.get_nowait()
            self._audio.put_nowait(bytes(self._pending[:CHUNK]))
            del self._pending[:CHUNK]

    async def close(self) -> None:
        if self._task is None:
            return
        if self._audio.full():
            self._audio.get_nowait()
        self._audio.put_nowait(None)
        try:
            await asyncio.wait_for(self._task, 2)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            self._task.cancel()

    async def _run(self) -> None:
        try:
            async with aiohttp.ClientSession() as http:
                async with http.ws_connect(URL, params=PARAMS, heartbeat=20,
                                           headers={"Authorization": f"Token {self._key}"}) as ws:
                    sender = asyncio.create_task(self._send(ws))
                    try:
                        async for msg in ws:
                            if msg.type == aiohttp.WSMsgType.TEXT:
                                self._handle(json.loads(msg.data))
                    finally:
                        sender.cancel()
        except Exception as e:
            log.warning(f"Flux STT stopped: {e}")
            self._on_event("error", f"Speech recognition stopped: {e}")

    async def _send(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        while (chunk := await self._audio.get()) is not None:
            await ws.send_bytes(chunk)
        await ws.send_str(json.dumps({"type": "CloseStream"}))

    def _handle(self, m: dict) -> None:
        if m.get("type") != "TurnInfo":
            return
        text = (m.get("transcript") or "").strip()
        match m.get("event"):
            case "StartOfTurn":
                self._on_event("start", text)
            case "Update" if text:
                self._on_event("partial", text)
            case "EndOfTurn" if text:  # an empty turn was just noise
                self._on_event("end", text)
