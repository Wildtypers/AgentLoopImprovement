"""Generate a single café reply through Deepgram's managed language model."""

from __future__ import annotations

import asyncio
import json

import aiohttp


_AGENT_URL = "wss://agent.deepgram.com/v1/agent/converse"
MANAGED_MODEL = "gemini-3.1-flash-lite"
_TIMEOUT_SECONDS = 20
_PROVIDER_ERROR = "The Deepgram language model could not reply."


def _settings(prompt: str, history: list[dict[str, str]]) -> dict:
    agent = {
        "listen": {"provider": {"type": "deepgram", "model": "nova-3"}},
        "think": {
            "provider": {"type": "google", "version": "ai-studio-v1beta", "model": MANAGED_MODEL},
            "prompt": prompt,
        },
        "speak": {"provider": {"type": "deepgram", "version": "v2", "model": "flux-kit-en"}},
    }
    if history:
        agent["context"] = {"messages": [
            {"type": "History", "role": turn["role"], "content": turn["content"]} for turn in history
        ]}

    return {
        "type": "Settings",
        "audio": {
            "input": {"encoding": "linear16", "sample_rate": 16_000},
            "output": {"encoding": "linear16", "sample_rate": 24_000, "container": "none"},
        },
        "agent": agent,
    }


async def _next_event(socket: aiohttp.ClientWebSocketResponse) -> dict:
    while True:
        frame = await socket.receive()
        if frame.type == aiohttp.WSMsgType.TEXT:
            event = json.loads(frame.data)
            if not isinstance(event, dict) or event.get("type") in ("Error", "InjectionRefused"):
                raise RuntimeError(_PROVIDER_ERROR)
            return event
        if frame.type in {aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING,
                          aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR}:
            raise RuntimeError(_PROVIDER_ERROR)


async def managed_reply(api_key: str, prompt: str, history: list[dict[str, str]], text: str) -> str:
    """Return the generated text. The café renders its audio with the active profile."""
    try:
        async with asyncio.timeout(_TIMEOUT_SECONDS), aiohttp.ClientSession() as session:
            async with session.ws_connect(_AGENT_URL, headers={"Authorization": f"Token {api_key}"}) as socket:
                while (await _next_event(socket)).get("type") != "Welcome":
                    pass
                await socket.send_json(_settings(prompt, history))
                while (await _next_event(socket)).get("type") != "SettingsApplied":
                    pass
                await socket.send_json({"type": "InjectUserMessage", "content": text})
                while True:
                    event = await _next_event(socket)
                    if event.get("type") in ("ConversationText", "History") and event.get("role") == "assistant":
                        content = event.get("content")
                        if isinstance(content, str) and content.strip():
                            return content.strip()
    except (aiohttp.ClientError, OSError, ValueError):
        raise RuntimeError(_PROVIDER_ERROR) from None
