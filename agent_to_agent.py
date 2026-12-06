"""Two voice agents talk to each other. You pick the topic, and can shout directions mid-scene.

    python agent_to_agent.py       then open http://localhost:7861

    ┌──► Maya: LLM writes a turn, tags each sentence ──► steering TTS ──┐
    └─── Theo: LLM reads it, writes a reply          ◄── you hear it ◄──┘

Each agent is its own LLM prompt and its own voice. While one agent's turn plays, the next
agent is already writing its reply, so there are no long gaps.

Make it yours: change the agents, the topic and the number of turns below.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

from kit import llm
from kit.app import Session, serve


@dataclass
class Agent:
    name: str
    voice: str  # any of the 50 voices in STEERING.md
    persona: str
    base_dials: dict[str, float] = field(default_factory=dict)  # always on, e.g. {"accent_scotland": 0.7}


# -- make it yours --------------------------------------------------------------------------------

AGENTS = [
    Agent("Maya", "flux-kit-en", "a product lead who is excited to launch and worried about losing momentum "
                                 "to a competitor"),
    Agent("Theo", "flux-marcus-en", "an engineering lead who is careful, dry and protective of his team, and has "
                                    "seen rushed launches go wrong"),
]
TOPIC = "Should we launch our new voice assistant this Friday, or hold it for one more week of testing?"
TURNS = 10

# -------------------------------------------------------------------------------------------------


def prompt(me: Agent, them: Agent, topic: str, emotions: list[str], last: bool, note: str) -> str:
    return "\n".join([
        f"You are {me.name}, {me.persona}. You're in a lively spoken conversation with "
        f"{them.name}, {them.persona}.",
        f"The topic: {topic}",
        "Speak your next turn only: one to three short sentences. React to what was just said, "
        "stay in character, and keep things moving. No narration, no names before your lines.",
        "This is your last turn: land a closing line." if last else "",
        "A director may call out a twist. When one comes, it really happened: react to it." if note else "",
        llm.emotion_rules(emotions),
    ])


class AgentToAgent(Session):
    async def start(self) -> None:
        self.llm = llm.client()
        self.emotions = self.tts.emotions()
        self.task: asyncio.Task | None = None
        self.note = ""  # a direction from you, for the next turn
        await self.send_json({
            "type": "ready", "steering": self.tts.steering, "llm": llm.model(), "topic": TOPIC, "turns": TURNS,
            "agents": [{"name": a.name, "voice": a.voice, "base": a.base_dials} for a in AGENTS],
        })

    async def on_message(self, message: dict) -> None:
        kind = message.get("type")
        if kind == "start":
            await self.stop()
            self.task = asyncio.create_task(self.conversation(message.get("topic") or TOPIC))
        elif kind == "stop":
            await self.stop()
        elif kind == "text":  # a direction, picked up by the next turn
            self.note = message.get("text", "").strip()
            await self.send_json({"type": "note", "text": self.note})

    async def stop(self) -> None:
        if self.task and not self.task.done():
            self.task.cancel()
            self.speaker.stop()
            await self.send_json({"type": "stopped"})

    async def conversation(self, topic: str) -> None:
        transcript: list[tuple[str, str]] = []  # (who, what they said, with tags)
        previous_turn_played = None
        for turn in range(TURNS):
            me, them = AGENTS[turn % 2], AGENTS[(turn + 1) % 2]
            note, self.note = self.note, ""
            messages = [{"role": "system", "content": prompt(me, them, topic, self.emotions, turn == TURNS - 1, note)}]
            # From my side, my own lines are "assistant" and theirs are "user".
            messages += [{"role": "assistant" if who == me.name else "user", "content": text} for who, text in transcript]
            if not transcript:
                messages.append({"role": "user", "content": "(You speak first. Open the conversation.)"})
            if note:  # your direction goes last, where the LLM can't miss it
                messages.append({"role": "user", "content": f"(DIRECTOR: {note} React to this in your line now.)"})

            started, said = time.monotonic(), []
            await self.send_json({"type": "thinking", "agent": me.name, "turn": turn})
            try:
                async for text, dials in llm.sentences(self.llm, messages, self.emotions):
                    if not said:
                        await self.send_json({"type": "llm_first", "agent": me.name,
                                              "ms": round((time.monotonic() - started) * 1000)})
                    said.append(llm.tagged(text, dials))
                    await self.speaker.say(me.name, me.voice, text, {**me.base_dials, **dials})
            except Exception as e:
                await self.send_json({"type": "error", "message": f"LLM failed: {e}"})
                return
            await self.send_json({"type": "llm_done", "agent": me.name})
            transcript.append((me.name, " ".join(said) or "..."))
            this_turn_played = await self.speaker.end_turn(me.name)

            # Stay at most one turn ahead of what you hear: wait for the turn before this one.
            if previous_turn_played is not None:
                await previous_turn_played
            previous_turn_played = this_turn_played
        if previous_turn_played is not None:
            await previous_turn_played
        await self.send_json({"type": "finished"})

    async def close(self) -> None:
        if getattr(self, "task", None):
            self.task.cancel()


if __name__ == "__main__":
    serve(AgentToAgent, page="agent-to-agent", port=7861)
