"""The speaker: sentences go in, audio comes out on the page, with events timed to the audio.

    speaker = Speaker(tts, send_audio, send_json)
    await speaker.say("Maya", "flux-kit-en", "Hi there!", {"excited": 0.8})
    done = await speaker.end_turn("Maya")   # a future: resolves when the page has played it all
    speaker.stop()                           # barge-in: drop everything, silence the page now

Inside, two small loops run one after the other:

    say() -> [lines] -> TTS, one sentence at a time -> [playback] -> page, at real-time speed

Audio goes to the page at about real-time speed, never more than LEAD seconds ahead. So a stop
is instant (the page has almost nothing queued), and each event below reaches the page just as
the audio it belongs to starts playing:

    sentence    the LLM wrote a sentence and picked its dials (sent right away)
    tts         we asked the TTS for it            tts_audio   its first audio arrived (+ ms)
    speak       it starts playing now              turn_done   the agent's turn finished playing
    flush       stop(): the page drops its queued audio
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import time
from collections.abc import Awaitable, Callable

from .tts import SAMPLE_RATE, Tts

log = logging.getLogger("kit")

BYTES_PER_S = SAMPLE_RATE * 2
PIECE = BYTES_PER_S * 40 // 1000  # send audio in 40 ms pieces
LEAD = 0.12  # never more than this far ahead of real time


class Speaker:
    def __init__(self, tts: Tts, send_audio: Callable[[bytes], Awaitable], send_json: Callable[[dict], Awaitable]):
        self.tts = tts
        self._send_audio, self._send_json = send_audio, send_json
        self._ids = itertools.count(1)
        self._lines: asyncio.Queue = asyncio.Queue()
        self._playback: asyncio.Queue = asyncio.Queue()
        self._clock = 0.0  # when the audio sent so far ends (loop time)
        self._working = False  # a TTS request is in flight
        self._start()

    @property
    def busy(self) -> bool:
        """True while anything is queued, being made, or still playing."""
        return (self._working or not self._lines.empty() or not self._playback.empty()
                or self._clock > asyncio.get_running_loop().time())

    async def say(self, agent: str, voice: str, text: str, dials: dict[str, float]) -> None:
        line = {"agent": agent, "id": next(self._ids), "text": text, "dials": dials}
        await self._send_json({"type": "sentence", **line})
        self._lines.put_nowait((voice, line))

    async def end_turn(self, agent: str) -> asyncio.Future:
        """Mark the end of a turn. The future is True once it has played, False if stop() dropped it."""
        done = asyncio.get_running_loop().create_future()
        self._lines.put_nowait((None, {"type": "turn_done", "agent": agent, "future": done}))
        return done

    def stop(self) -> None:
        """Drop every queued sentence and silence the page."""
        for task in (self._tts_task, self._play_task):
            task.cancel()
        for queue in (self._lines, self._playback):
            while not queue.empty():
                item = queue.get_nowait()
                future = (item[1] if isinstance(item, tuple) else item if isinstance(item, dict) else {}).get("future")
                if future and not future.done():
                    future.set_result(False)
        self._clock, self._working = 0.0, False
        asyncio.create_task(self._send_json({"type": "flush"}))
        self._start()

    def close(self) -> None:
        self._tts_task.cancel()
        self._play_task.cancel()

    # -- the two loops ---------------------------------------------------------------------------

    def _start(self) -> None:
        self._tts_task = asyncio.create_task(self._make_audio())
        self._play_task = asyncio.create_task(self._play())

    async def _make_audio(self) -> None:
        """One sentence at a time: TTS, then hand the audio to the playback loop."""
        while True:
            voice, line = await self._lines.get()
            if voice is None:  # a turn_done marker: pass it along, in order
                self._playback.put_nowait(line)
                continue
            self._working = True
            started, first = time.monotonic(), True
            await self._send_json({"type": "tts", "agent": line["agent"], "id": line["id"]})
            try:
                async for pcm in self.tts.speak(voice, line["text"], line["dials"]):
                    if first:
                        first = False
                        ms = round((time.monotonic() - started) * 1000)
                        await self._send_json({"type": "tts_audio", "id": line["id"], "ms": ms})
                        self._playback.put_nowait({"type": "speak", **line})
                    self._playback.put_nowait(pcm)
            except Exception as e:
                log.warning(f"TTS failed: {e}")
                await self._send_json({"type": "error", "message": f"TTS failed: {e}"})
            finally:
                self._working = False

    async def _play(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            item = await self._playback.get()
            if isinstance(item, bytes):
                self._clock = max(self._clock, loop.time())
                for i in range(0, len(item), PIECE):
                    if (wait := self._clock - LEAD - loop.time()) > 0:
                        await asyncio.sleep(wait)
                    piece = item[i:i + PIECE]
                    await self._send_audio(piece)
                    self._clock += len(piece) / BYTES_PER_S
            else:  # an event: send it when the audio before it has played
                future = item.pop("future", None)
                try:
                    if (wait := self._clock - loop.time()) > 0:
                        await asyncio.sleep(wait)
                except asyncio.CancelledError:  # stop() while waiting
                    if future and not future.done():
                        future.set_result(False)
                    raise
                await self._send_json(item)
                if future and not future.done():
                    future.set_result(True)
