"""The LLM writes the words, and picks an emotion for every sentence.

We ask it to start each sentence with a tag, like this:

    [excited] Oh, I love that idea! [skeptical 0.6] But will it actually work?

`sentences()` streams the reply and yields one (text, dials) pair per sentence, as soon as the
sentence is complete, so speech can start before the LLM has finished:

    ("Oh, I love that idea!", {"excited": 0.8})
    ("But will it actually work?", {"skeptical": 0.6})

A sentence with no tag keeps the previous one's emotion. Tags with names we don't know are dropped.
"""

from __future__ import annotations

import os
import re
from collections.abc import AsyncIterator

from openai import AsyncOpenAI

DEFAULT_GAIN = 0.8
TAG = re.compile(r"\[\s*([a-zA-Z_]+)(?:\s*[=:\s]\s*([0-9]*\.?[0-9]+))?\s*\]")
SENTENCE_END = re.compile(r"[.!?…]+[\"')\]]*\s+")


LLM_KEYS = ("GROQ_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY")


def provider() -> tuple[str, str | None, str]:
    """The first LLM key in .env wins: (key name, base URL, default model). All three speak the OpenAI API."""
    if os.environ.get("GROQ_API_KEY"):
        return "GROQ_API_KEY", "https://api.groq.com/openai/v1", "openai/gpt-oss-20b"
    if os.environ.get("GEMINI_API_KEY"):
        return "GEMINI_API_KEY", "https://generativelanguage.googleapis.com/v1beta/openai/", "gemini-3.5-flash-lite"
    # OpenAI, or any OpenAI-compatible server (Together, a local model...) set with OPENAI_BASE_URL.
    return "OPENAI_API_KEY", os.environ.get("OPENAI_BASE_URL") or None, "gpt-4.1-mini"


def model() -> str:
    return os.environ.get("LLM_MODEL") or provider()[2]


def client() -> AsyncOpenAI:
    key, base_url, _ = provider()
    return AsyncOpenAI(api_key=os.environ[key], base_url=base_url)


def emotion_rules(emotions: list[str]) -> str:
    """The part of a system prompt that teaches the tags."""
    return (
        "Your voice is steerable. Start EVERY sentence with an emotion tag in square brackets, like "
        "[excited] or [sarcastic 0.6] (the number is the strength, 0.3 to 1.0). Change the emotion "
        "whenever the feeling changes, and use a wide range. Pick only from: "
        + ", ".join(emotions) + ". Never write any other brackets, emoji, markdown, lists or stage directions."
    )


class Tagger:
    """Cuts text into sentences and reads each one's tag. Feed it text as it streams in."""

    def __init__(self, emotions: list[str]):
        self.allowed = set(emotions)
        self.dials: dict[str, float] = {}
        self.buffer = ""

    def feed(self, text: str) -> list[tuple[str, dict[str, float]]]:
        self.buffer += text
        out = []
        while match := SENTENCE_END.search(self.buffer):
            chunk, self.buffer = self.buffer[:match.end()], self.buffer[match.end():]
            out += self._finish(chunk)
        return out

    def flush(self) -> list[tuple[str, dict[str, float]]]:
        chunk, self.buffer = self.buffer, ""
        return self._finish(chunk)

    def _finish(self, chunk: str) -> list[tuple[str, dict[str, float]]]:
        tags = [(name.lower(), gain) for name, gain in TAG.findall(chunk) if name.lower() in self.allowed]
        if tags:
            name, gain = tags[0]
            self.dials = {name: max(0.3, min(1.0, float(gain))) if gain else DEFAULT_GAIN}
        text = " ".join(TAG.sub(" ", chunk).replace("*", "").split())  # no markdown in speech
        return [(text, dict(self.dials))] if any(ch.isalnum() for ch in text) else []


def tagged(text: str, dials: dict[str, float]) -> str:
    """A sentence back in tag form, for the chat history, so the LLM keeps the habit."""
    return "".join(f"[{name} {gain:g}] " for name, gain in dials.items()) + text


async def sentences(llm: AsyncOpenAI, messages: list[dict], emotions: list[str],
                    model_name: str | None = None) -> AsyncIterator[tuple[str, dict[str, float]]]:
    """Stream a reply; yield (sentence, dials) as soon as each sentence is complete."""
    tagger = Tagger(emotions)
    stream = await llm.chat.completions.create(
        model=model_name or model(), messages=messages, stream=True, temperature=0.9)
    async for event in stream:
        if event.choices:
            for said in tagger.feed(event.choices[0].delta.content or ""):
                yield said
    for said in tagger.flush():
        yield said
