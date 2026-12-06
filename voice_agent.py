"""A voice agent you can talk to, whose voice acts out every sentence.

    python voice_agent.py          then open http://localhost:7860

    you talk ──► Flux STT ──► LLM ──► steering TTS ──► you hear it
                  "ears"     writes the reply and    says each sentence
                             tags every sentence     with those dials
                             with an emotion

Take turns: while the agent's voice plays, the mic is muted, so on laptop speakers it can't hear
itself and cut itself off. Pause mid-sentence and carry on, and it waits for you. With headphones,
set BARGE_IN = True and it stops as soon as you talk.

Make it yours: change the settings below. Everything else is plumbing in kit/.
"""

from __future__ import annotations

import asyncio
import os
import time

from kit import llm
from kit.app import Session, serve
from kit.stt import Ears

# -- make it yours --------------------------------------------------------------------------------

NAME = "Juno"
VOICE = "flux-kit-en"  # any of the 50 voices in STEERING.md: flux-marcus-en, flux-maeve-en, ...
BASE_DIALS: dict[str, float] = {}  # always on, under the emotions. Try {"accent_ireland": 0.7} or {"cowboy": 0.6}
PERSONA = """You are Juno, a quick-witted, warm voice companion on a live call. Talk like a person,
not an assistant: one to three short sentences, no lists, no markdown. Be playful and curious,
and let your feelings show."""
GREETING = "[excited] Hey, I'm Juno! [curious] What should we talk about?"
BARGE_IN = False  # True: talk over the agent to stop it. Use headphones, or it hears itself and stops.

# -------------------------------------------------------------------------------------------------

ECHO_TAIL = 0.6  # without barge-in, the mic stays muted this long after the agent's voice stops (echo dies down)


class VoiceAgent(Session):
    async def start(self) -> None:
        self.llm = llm.client()
        self.emotions = self.tts.emotions()
        self.history = [{"role": "system", "content": PERSONA + "\n\n" + llm.emotion_rules(self.emotions)}]
        self.reply_task: asyncio.Task | None = None
        self.quiet_until = 0.0  # without barge-in: the mic is muted until then
        self.ears = Ears(os.environ["DEEPGRAM_API_KEY"], self.heard)
        self.ears.start()
        await self.send_json({
            "type": "ready", "steering": self.tts.steering, "llm": llm.model(), "barge_in": BARGE_IN,
            "agents": [{"name": NAME, "voice": VOICE, "base": BASE_DIALS}],
        })
        await self.say_script(GREETING)

    # -- you ---------------------------------------------------------------------------------------

    async def on_audio(self, pcm: bytes) -> None:
        if not BARGE_IN and self.agent_is_talking():
            pcm = bytes(len(pcm))  # silence: Flux stays connected, but can't hear the agent's own voice
        self.ears.feed(pcm)

    def agent_is_talking(self) -> bool:
        """The agent's voice is being made or played, or only just stopped (its echo can still be in the room)."""
        if self.speaker.busy:
            self.quiet_until = time.monotonic() + ECHO_TAIL
        return time.monotonic() < self.quiet_until

    async def on_message(self, message: dict) -> None:
        if message.get("type") == "text" and message.get("text", "").strip():  # typed instead of spoken
            await self.interrupt()
            await self.you_said(message["text"].strip())

    def heard(self, kind: str, text: str) -> None:
        """Flux STT events (see kit/stt.py)."""
        asyncio.create_task(self.on_heard(kind, text))

    async def on_heard(self, kind: str, text: str) -> None:
        if kind == "start":
            if BARGE_IN:  # you started talking: the agent stops right away
                await self.interrupt()
            elif self.reply_task and not self.reply_task.done() and not self.speaker.busy:
                self.reply_task.cancel()  # you paused, then carried on: drop the reply it was writing
            await self.send_json({"type": "user_start"})
        elif kind == "partial":
            await self.send_json({"type": "user_partial", "text": text})
        elif kind == "end":
            await self.interrupt()  # normally nothing to stop, but two replies must never overlap
            await self.you_said(text)
        elif kind == "error":
            await self.send_json({"type": "error", "message": text})

    async def interrupt(self) -> None:
        if (self.reply_task and not self.reply_task.done()) or self.speaker.busy:
            if self.reply_task:
                self.reply_task.cancel()
            self.speaker.stop()
            await self.send_json({"type": "interrupted", "agent": NAME})

    async def you_said(self, text: str) -> None:
        await self.send_json({"type": "user_end", "text": text})
        if self.history[-1]["role"] == "user":  # it never answered your last words: one turn, not two
            self.history[-1]["content"] += " " + text
        else:
            self.history.append({"role": "user", "content": text})
        self.reply_task = asyncio.create_task(self.reply())

    # -- the agent ---------------------------------------------------------------------------------

    async def reply(self) -> None:
        """LLM -> one sentence at a time -> the speaker (which does the TTS and the timing)."""
        started, said = time.monotonic(), []
        await self.send_json({"type": "thinking", "agent": NAME})
        try:
            async for text, dials in llm.sentences(self.llm, self.history, self.emotions):
                if not said:
                    await self.send_json({"type": "llm_first", "ms": round((time.monotonic() - started) * 1000)})
                said.append(llm.tagged(text, dials))
                await self.speaker.say(NAME, VOICE, text, {**BASE_DIALS, **dials})
            await self.speaker.end_turn(NAME)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            await self.send_json({"type": "error", "message": f"LLM failed: {e}"})
        finally:
            await self.send_json({"type": "llm_done", "agent": NAME})
            # What it said (cut short if you barged in), with its tags, so the LLM keeps tagging.
            if said:
                self.history.append({"role": "assistant", "content": " ".join(said)})

    async def say_script(self, script: str) -> None:
        """Say a fixed line, tags and all, without asking the LLM."""
        tagger = llm.Tagger(self.emotions)
        for text, dials in tagger.feed(script) + tagger.flush():
            await self.speaker.say(NAME, VOICE, text, {**BASE_DIALS, **dials})
        await self.speaker.end_turn(NAME)
        self.history.append({"role": "assistant", "content": script})

    async def close(self) -> None:
        if getattr(self, "reply_task", None):
            self.reply_task.cancel()
        if hasattr(self, "ears"):
            await self.ears.close()


if __name__ == "__main__":
    serve(VoiceAgent, page="voice-agent", port=7860)
