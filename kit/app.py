"""The web server both starters share. You shouldn't need to touch it.

It serves the page from web/ and runs one `Session` per browser tab on one WebSocket (/ws):

    page -> server   mic audio (binary, PCM16 16 kHz) and commands (JSON: {"type": "text", ...})
    server -> page   voice audio (binary, PCM16 24 kHz) and events (JSON: {"type": "speak", ...})

A starter subclasses `Session` and fills in the hooks. Only one session runs at a time (a
steering token allows 2 requests at once, and one session uses both): a new tab takes over.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv

from . import llm
from .speaker import Speaker
from .tts import Tts

ROOT = Path(__file__).resolve().parent.parent
log = logging.getLogger("kit")
REPLACED = (4000, "another tab took over")


class Session:
    """One browser tab. Override the hooks; use `send_json`, `speaker` and `tts`."""

    def __init__(self, websocket, tts: Tts):
        self.websocket = websocket
        self.tts = tts
        self.speaker = Speaker(tts, self.send_audio, self.send_json)
        self._lock = asyncio.Lock()

    # hooks
    async def start(self) -> None: ...
    async def on_audio(self, pcm: bytes) -> None: ...
    async def on_message(self, message: dict) -> None: ...
    async def close(self) -> None: ...

    async def send_json(self, message: dict) -> None:
        await self._send(text=json.dumps(message))

    async def send_audio(self, pcm: bytes) -> None:
        await self._send(data=pcm)

    async def _send(self, text: str | None = None, data: bytes | None = None) -> None:
        async with self._lock:
            try:
                await (self.websocket.send_text(text) if text is not None else self.websocket.send_bytes(data))
            except Exception:
                pass  # the tab closed mid-send; the session is ending anyway


def serve(session_class: type[Session], page: str, port: int) -> None:
    """Run the server for one starter. `page` is its folder in web/."""
    load_dotenv(ROOT / ".env")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    missing = [] if os.environ.get("DEEPGRAM_API_KEY") else ["DEEPGRAM_API_KEY"]
    if not any(os.environ.get(k) for k in llm.LLM_KEYS):
        missing.append("an LLM key (GROQ_API_KEY, GEMINI_API_KEY or OPENAI_API_KEY)")
    if missing:
        sys.exit(f"\nMissing {' and '.join(missing)}. Copy .env.example to .env and fill it in.\n")

    import uvicorn
    from starlette.applications import Starlette
    from starlette.responses import JSONResponse, RedirectResponse
    from starlette.routing import Mount, Route, WebSocketRoute
    from starlette.staticfiles import StaticFiles

    state: dict = {"session": None}
    port = int(os.environ.get("PORT", port))

    @asynccontextmanager
    async def lifespan(_app):
        tts = state["tts"] = await Tts.from_env()
        steering = (f"ON, {len(tts.dials)} dials" if tts.steering
                    else f"OFF ({tts.note}), using plain Flux TTS")
        log.info(f"\n  Steering {steering}.  LLM: {llm.model()}."
                 f"\n  Open http://localhost:{port} in Chrome (headphones help).\n")
        yield
        await tts.close()

    async def websocket_route(websocket):
        await websocket.accept()
        if (old := state["session"]) is not None:
            await old.websocket.close(*REPLACED)
        session = state["session"] = session_class(websocket, state["tts"])
        try:
            await session.start()
            while True:
                message = await websocket.receive()
                if message["type"] == "websocket.disconnect":
                    break
                if message.get("bytes"):
                    await session.on_audio(message["bytes"])
                elif message.get("text"):
                    await session.on_message(json.loads(message["text"]))
        except Exception:
            log.exception("session failed")
        finally:
            session.speaker.close()
            await session.close()
            if state["session"] is session:
                state["session"] = None

    class Fresh(StaticFiles):
        """web/ files, never cached: edit a file, reload the page, see the change."""

        async def get_response(self, path, scope):
            response = await super().get_response(path, scope)
            response.headers["Cache-Control"] = "no-cache"
            return response

    async def status(_request):  # what the page shows before you connect
        tts = state["tts"]
        return JSONResponse({"steering": tts.steering, "note": tts.note, "llm": llm.model()})

    app = Starlette(lifespan=lifespan, routes=[
        Route("/", lambda _request: RedirectResponse(f"/{page}/")),
        Route("/status", status),
        WebSocketRoute("/ws", websocket_route),
        Mount("/", Fresh(directory=ROOT / "web", html=True)),
    ])
    uvicorn.run(app, host=os.environ.get("HOST", "127.0.0.1"), port=port, log_level="warning")
