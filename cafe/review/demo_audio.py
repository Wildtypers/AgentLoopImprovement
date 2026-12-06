"""Render the demo's two characters using the starter's Deepgram client."""

from __future__ import annotations

import asyncio
import base64
import io
import re
import textwrap
import wave
from contextlib import aclosing

import aiohttp

from cafe.contract import Profile, Utterance
from kit.tts import SAMPLE_RATE, Tts


CUSTOMER_VOICES = ("flux-marcus-en", "flux-maeve-en")
SAMPLE_BYTES = 2
MAX_TEXT_CHARS = 600
MAX_AUDIO_BYTES = 20 * SAMPLE_RATE * SAMPLE_BYTES
TURN_TIMEOUT = 15
_INLINE_STEERING = re.compile(r"\[\[.*?\]\]", re.DOTALL)
_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+")
_TURN_ERROR = "Deepgram audio is unavailable for this turn."


def _sentences(text: str) -> list[str]:
    clean = _INLINE_STEERING.sub(" ", text).replace("[[", "").replace("]]", "")
    sentences = _SENTENCE_BREAK.split(" ".join(clean.split()))
    return [part for sentence in sentences for part in textwrap.wrap(sentence, width=MAX_TEXT_CHARS)]


class DemoAudio:
    def __init__(self, tts: Tts):
        self.tts = tts

    @classmethod
    async def from_env(cls) -> DemoAudio:
        try:
            return cls(await Tts.from_env())
        except (KeyError, aiohttp.ClientError, TimeoutError, RuntimeError):
            raise RuntimeError("Deepgram audio could not start.") from None

    async def close(self) -> None:
        await self.tts.close()

    def _voice(self, profile: Profile, cafe: bool) -> str:
        available = self.tts.voices if self.tts.steering else ()
        if cafe and (not available or profile.voice in available):
            return profile.voice
        if not cafe:
            for name in (*CUSTOMER_VOICES, *available):
                if name != profile.voice and (not available or name in available):
                    return name
        raise RuntimeError(_TURN_ERROR)

    async def render(self, line: Utterance, profile: Profile) -> tuple[dict, float]:
        """Return one WAV event and the length of its playback in seconds."""
        cafe = line.speaker == "cafe"
        voice = self._voice(profile, cafe)
        steered = cafe and self.tts.steering
        # The steering gateway applies pace directly. Plain voices use browser playback rate.
        gateway_pace = profile.pace if steered else None
        playback_pace = profile.pace if cafe and not steered else 1.0
        dials = line.dials if cafe else {}
        if steered and self.tts.dials:
            dials = {name: gain for name, gain in dials.items() if name in self.tts.dials}

        pcm = bytearray()
        try:
            async with asyncio.timeout(TURN_TIMEOUT):
                for sentence in _sentences(line.text):
                    async with aclosing(self.tts.speak(voice, sentence, dials, pace=gateway_pace)) as chunks:
                        async for chunk in chunks:
                            if len(pcm) + len(chunk) > MAX_AUDIO_BYTES:
                                raise RuntimeError(_TURN_ERROR)
                            pcm.extend(chunk)
        except (aiohttp.ClientError, TimeoutError, RuntimeError, ValueError, OSError):
            raise RuntimeError(_TURN_ERROR) from None
        if not pcm or len(pcm) % SAMPLE_BYTES:
            raise RuntimeError(_TURN_ERROR)

        output = io.BytesIO()
        with wave.open(output, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(SAMPLE_BYTES)
            wav.setframerate(SAMPLE_RATE)
            wav.writeframes(pcm)
        seconds = len(pcm) / (SAMPLE_RATE * SAMPLE_BYTES * playback_pace)
        return {
            "audio": base64.b64encode(output.getvalue()).decode("ascii"),
            "audio_voice": voice,
            "audio_pace": playback_pace,
            "audio_steered": steered,
            "audio_dials": dials if steered else {},
        }, seconds
