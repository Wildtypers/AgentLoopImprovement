"""Exercise two-speaker WAV playback with a local TTS stand-in."""

import asyncio
import base64
from io import BytesIO
import wave

from aiohttp import web
import pytest

from cafe.contract import Profile, Utterance
from cafe.review.demo_audio import DemoAudio
from kit import tts


@pytest.mark.parametrize("steering", [False, True])
def test_demo_audio_uses_distinct_deepgram_voices_and_applies_cafe_pace(monkeypatch, steering):
    pcm = b"\x00\x00\x01\x00\xfe\xff\x00\x00"
    calls = []

    async def get_dials(_request):
        return web.json_response({"dials": [{"name": "excited", "group": "emotion"}]})

    async def get_voices(_request):
        return web.json_response({"voices": tts_voices})

    async def speak(request):
        calls.append((request.headers["Authorization"], dict(request.query), await request.json()))
        return web.Response(body=pcm, headers={"x-context-id": "test-context"})

    tts_voices = ["flux-kit-en", "flux-marcus-en", "flux-maeve-en"]
    profile = Profile(2, emotion_weights={"excited": 0.8}, pace=1.2)
    lines = [Utterance("cafe", "Hello there.", {"excited": 0.8}), Utterance("customer", "Coffee, please.")]

    async def render():
        app = web.Application()
        app.router.add_get("/dials", get_dials)
        app.router.add_get("/voices", get_voices)
        app.router.add_post("/speak", speak)
        runner = web.AppRunner(app)
        await runner.setup()
        try:
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            endpoint = f"http://127.0.0.1:{runner.addresses[0][1]}"
            monkeypatch.setattr(tts, "PLAIN_URL", f"{endpoint}/speak")
            monkeypatch.setenv("DEEPGRAM_API_KEY", "mock-deepgram-key")
            monkeypatch.setenv("STEER_URL", endpoint if steering else "")
            monkeypatch.setenv("STEER_TOKEN", "mock-steering-token" if steering else "")
            audio = await DemoAudio.from_env()
            try:
                return [await audio.render(line, profile) for line in lines]
            finally:
                await audio.close()
        finally:
            await runner.cleanup()

    cafe_clip, customer_clip = asyncio.run(render())
    cafe_audio, customer_audio = cafe_clip[0], customer_clip[0]
    assert cafe_audio["audio_voice"] == profile.voice
    assert customer_audio["audio_voice"] in tts_voices and customer_audio["audio_voice"] != profile.voice
    assert cafe_audio["audio_pace"] == (1.0 if steering else profile.pace)
    assert customer_audio["audio_pace"] == 1.0
    assert cafe_audio["audio_steered"] is steering
    assert customer_audio["audio_steered"] is False
    assert cafe_audio["audio_dials"] == (lines[0].dials if steering else {})
    assert customer_audio["audio_dials"] == {}

    for payload, seconds in (cafe_clip, customer_clip):
        with wave.open(BytesIO(base64.b64decode(payload["audio"])), "rb") as wav:
            assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (1, 2, tts.SAMPLE_RATE)
            frames = wav.getnframes()
            assert wav.readframes(frames) == pcm
        assert seconds == pytest.approx(frames / tts.SAMPLE_RATE / payload["audio_pace"])

    auth = "Bearer mock-steering-token" if steering else "Token mock-deepgram-key"
    assert [authorization for authorization, _, _ in calls] == [auth, auth]
    cafe_request, customer_request = (body for _, _, body in calls)
    assert [cafe_request["text"], customer_request["text"]] == [line.text for line in lines]
    if steering:
        assert cafe_request["dials"] == lines[0].dials
        assert cafe_request["pace"] == profile.pace
        assert customer_request["dials"] == {}
        assert customer_request.get("pace", 1.0) == 1.0
        assert [cafe_request["voice"], customer_request["voice"]] == [
            cafe_audio["audio_voice"], customer_audio["audio_voice"],
        ]
    else:
        assert [query["model"] for _, query, _ in calls] == [cafe_audio["audio_voice"], customer_audio["audio_voice"]]
