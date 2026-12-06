"""Exercise the live cafe protocol with offline provider stand-ins."""

from contextlib import closing
from dataclasses import asdict, replace
from types import SimpleNamespace

import pytest
from openai import BadRequestError, RateLimitError
from starlette.applications import Starlette
from starlette.routing import WebSocketRoute
from starlette.testclient import TestClient

from cafe.contract import Profile
from cafe.review import live
from cafe.store import Store


@pytest.fixture
def providers(monkeypatch):
    for key in live.llm.LLM_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "mock-gemini-key")
    monkeypatch.setenv("DEEPGRAM_API_KEY", "mock-deepgram-key")
    completions = []
    replies = []
    clips = []
    opened_audio = []
    closed_audio = []
    microphones = []

    class LlmClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            pass

        def with_options(self, **_options):
            return self

        @property
        def chat(self):
            return SimpleNamespace(completions=self)

        async def create(self, *, model, messages, **_options):
            completions.append((model, [message.copy() for message in messages]))
            value = replies.pop(0) if replies else "Sure, drip coffee is $3.50."
            if isinstance(value, Exception):
                raise value
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=value))])

    class Audio:
        async def render(self, line, profile):
            clips.append((line, profile))
            return {"audio": "mock-deepgram-wav", "audio_pace": profile.pace,
                    "audio_voice": profile.voice}, 0.0

        async def close(self):
            closed_audio.append(self)

    class Ears:
        def __init__(self, key, on_event):
            assert key == "mock-deepgram-key"
            self.on_event = on_event
            self.frames = []
            self.closed = False
            microphones.append(self)

        def start(self):
            pass

        def feed(self, pcm):
            self.frames.append(pcm)
            if any(pcm):
                self.on_event("partial", "One drip")
                self.on_event("end", "One drip coffee, please.")

        async def close(self):
            self.closed = True

    async def make_audio():
        audio = Audio()
        opened_audio.append(audio)
        return audio

    monkeypatch.setattr(live.llm, "client", LlmClient)
    monkeypatch.setattr(live.llm, "model", lambda: "mock-cafe-model")
    monkeypatch.setattr(live.DemoAudio, "from_env", staticmethod(make_audio))
    monkeypatch.setattr(live, "Ears", Ears)
    return SimpleNamespace(completions=completions, replies=replies, clips=clips,
                           opened_audio=opened_audio, closed_audio=closed_audio, microphones=microphones)


def _app(db_path):
    return Starlette(routes=[WebSocketRoute("/ws/live", live.live_socket(db_path))])


def _receive_turn(socket):
    events = []
    for _ in range(12):
        event = socket.receive_json()
        events.append(event)
        if event["type"] == "done":
            return events
    pytest.fail(f"Live turn did not end. Event types: {[event['type'] for event in events]}")


def _event(events, kind):
    [event] = [event for event in events if event["type"] == kind]
    return event


def test_live_uses_active_profile_for_each_real_turn_and_keeps_the_db_read_only(tmp_path, providers):
    path = tmp_path / "cafe.db"
    first = Profile(7, voice="flux-kit-en", emotion_weights={"excited": 0.45}, pace=1.12, upsell_level=0.3)
    second = replace(first, version=8, voice="flux-maeve-en", emotion_weights={"serene": 0.55}, pace=0.92)
    providers.replies.extend(["[excited 0.9] Drip coffee is $3.50.", "[serene 0.9] I can add oat milk."])
    with closing(Store(str(path))) as store, TestClient(_app(path)) as client:
        first_id = store.add_weight_version(first)
        store.activate(first_id)
        with client.websocket_connect("/ws/live") as socket:
            ready = socket.receive_json()
            assert ready["type"] == "ready"
            assert ready["profile"] == asdict(first)
            assert ready["profile_source"] == "database"
            assert ready["model"] == "mock-cafe-model"
            assert ready["audio_available"] and ready["mic_available"] and ready["llm_available"]

            socket.send_json({"type": "text", "text": "What does drip coffee cost?", "audio": True})
            baseline = _receive_turn(socket)
            assert _event(baseline, "user")["text"] == "What does drip coffee cost?"
            assert _event(baseline, "reply")["text"] == "Drip coffee is $3.50."
            assert _event(baseline, "reply")["dials"] == first.emotion_weights
            assert _event(baseline, "reply")["steering"] == {
                "profile_id": first_id, "voice": first.voice, "pace": first.pace,
                "upsell_level": first.upsell_level,
            }
            assert _event(baseline, "audio")["audio_voice"] == first.voice

            second_id = store.add_weight_version(second)
            store.activate(second_id)
            socket.send_json({"type": "text", "text": "Can you add oat milk?", "audio": True})
            updated = _receive_turn(socket)
            assert _event(updated, "profile")["profile"] == asdict(second)
            assert _event(updated, "reply")["profile_version"] == 8
            assert _event(updated, "reply")["dials"] == second.emotion_weights
            assert _event(updated, "reply")["steering"] == {
                "profile_id": second_id, "voice": second.voice, "pace": second.pace,
                "upsell_level": second.upsell_level,
            }
            assert _event(updated, "audio")["audio_voice"] == second.voice
            assert [profile for _, profile in providers.clips] == [first, second]
            assert providers.completions[0][1][-1] == {"role": "user", "content": "What does drip coffee cost?"}
            history = providers.completions[1][1]
            assert [(message["role"], message["content"]) for message in history if message["role"] == "user"] == [
                ("user", "What does drip coffee cost?"), ("user", "Can you add oat milk?"),
            ]
            assert any(message["role"] == "assistant" and "$3.50" in message["content"] for message in history)

        assert store.active_profile()[1] == second
        assert store.conn.execute("SELECT COUNT(*) FROM weight_versions").fetchone()[0] == 2
        assert store.conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 0
        assert store.trials() == []
    assert providers.closed_audio == providers.opened_audio


def test_live_reports_rate_limit_and_allows_a_retry_without_creating_a_db(tmp_path, providers):
    path = tmp_path / "missing.db"
    response = SimpleNamespace(request=SimpleNamespace(headers={}), status_code=429, headers={},
                               history=[], next_request=None)
    providers.replies.append(RateLimitError("Provider-only diagnostic", response=response, body=None))
    with TestClient(_app(path)) as client, client.websocket_connect("/ws/live") as socket:
        ready = socket.receive_json()
        assert ready["profile_source"] == "initial"
        socket.send_json({"type": "text", "text": "One drip coffee, please.", "audio": False})
        failed = _receive_turn(socket)
        failure = _event(failed, "error")
        assert failure["scope"] == "llm"
        assert "429" in failure["message"]
        assert "Provider-only diagnostic" not in failure["message"]

        socket.send_json({"type": "text", "text": "Is drip coffee available?", "audio": False})
        retry = _receive_turn(socket)
        assert _event(retry, "reply")["text"] == "Sure, drip coffee is $3.50."
        assert not providers.clips
    assert not path.exists()


def test_live_switches_from_a_rejected_direct_key_to_the_managed_model(tmp_path, providers, monkeypatch):
    response = SimpleNamespace(request=SimpleNamespace(headers={}), status_code=400, headers={},
                               history=[], next_request=None)
    providers.replies.append(BadRequestError(
        "API key not valid. Provider-only diagnostic",
        response=response,
        body={"status": "INVALID_ARGUMENT", "details": [{"reason": "API_KEY_INVALID"}]},
    ))
    managed_calls = []
    managed_texts = iter(["I can make that iced.", "Oat milk works for that iced latte."])

    async def managed_reply(api_key, prompt, history, text):
        managed_calls.append((api_key, prompt, [message.copy() for message in history], text))
        return next(managed_texts)

    monkeypatch.setattr(live, "managed_reply", managed_reply)
    with TestClient(_app(tmp_path / "missing.db")) as client, client.websocket_connect("/ws/live") as socket:
        ready = socket.receive_json()
        assert ready["model"] == "mock-cafe-model"
        socket.send_json({"type": "text", "text": "Can I get an iced latte?", "audio": False})
        switched = _receive_turn(socket)
        assert "deepgram" in _event(switched, "model")["model"].lower()
        assert _event(switched, "reply")["text"] == "I can make that iced."

        socket.send_json({"type": "text", "text": "Could I have oat milk in it?", "audio": False})
        next_turn = _receive_turn(socket)
        assert _event(next_turn, "reply")["text"] == "Oat milk works for that iced latte."
        assert not any(event["type"] == "model" for event in next_turn)

    assert len(providers.completions) == 1
    assert "Provider-only diagnostic" not in str(switched)
    assert [(key, text) for key, _, _, text in managed_calls] == [
        ("mock-deepgram-key", "Can I get an iced latte?"),
        ("mock-deepgram-key", "Could I have oat milk in it?"),
    ]
    assert managed_calls[0][2] == []
    assert managed_calls[1][2] == [
        {"role": "user", "content": "Can I get an iced latte?"},
        {"role": "assistant", "content": "I can make that iced."},
    ]


def test_live_sends_flux_transcript_to_the_same_conversation(tmp_path, providers):
    pcm = b"\x01\x00" * 320
    with TestClient(_app(tmp_path / "missing.db")) as client, client.websocket_connect("/ws/live") as socket:
        assert socket.receive_json()["type"] == "ready"
        socket.send_json({"type": "mic", "enabled": True, "audio": False})
        enabled = socket.receive_json()
        assert enabled["type"] == "mic" and enabled["enabled"] is True
        socket.send_bytes(pcm)
        events = _receive_turn(socket)
        assert _event(events, "partial")["text"] == "One drip"
        assert _event(events, "user")["text"] == "One drip coffee, please."
        assert _event(events, "reply")["text"] == "Sure, drip coffee is $3.50."
        assert providers.completions[0][1][-1]["content"] == "One drip coffee, please."
        [microphone] = providers.microphones
        assert microphone.frames == [pcm]
        socket.send_json({"type": "mic", "enabled": False, "audio": False})
        disabled = socket.receive_json()
        assert disabled["type"] == "mic" and disabled["enabled"] is False
    assert microphone.closed


@pytest.mark.parametrize(
    ("feedback", "outcome"),
    [("Yes, I'm happy with my order.", "satisfied"), ("No, I'm not happy with my order.", "dissatisfied")],
)
def test_live_completes_order_and_stops_listening(tmp_path, providers, feedback, outcome):
    with TestClient(_app(tmp_path / "missing.db")) as client, client.websocket_connect("/ws/live") as socket:
        ready = socket.receive_json()
        assert ready["type"] == "ready"
        assert ready["order"] == {"phase": "ordering", "outcome": None}
        socket.send_json({"type": "mic", "enabled": True, "audio": True})
        assert socket.receive_json() == {"type": "mic", "enabled": True}

        providers.replies[:] = ["OFFER | Your drip coffee is $3.50. Would you like a pastry?"]
        socket.send_json({"type": "text", "text": "One drip coffee, please.", "audio": False})
        first_turn = _receive_turn(socket)
        assert "$3.50" in _event(first_turn, "reply")["text"]

        providers.replies[:] = ["CHECKOUT | One drip coffee comes to $3.50."]
        socket.send_json({"type": "text", "text": "No thanks, that’s all.", "audio": False})
        checkout = _receive_turn(socket)
        assert _event(checkout, "order")["phase"] == "feedback"
        assert _event(checkout, "order")["outcome"] is None
        assert _event(checkout, "reply")["text"].count("?") == 1

        socket.send_json({"type": "text", "text": feedback, "audio": True})
        final_turn = _receive_turn(socket)
        assert _event(final_turn, "order")["phase"] == "closed"
        assert _event(final_turn, "order")["outcome"] == outcome
        assert _event(final_turn, "mic")["enabled"] is False
        assert "?" not in _event(final_turn, "reply")["text"]
        assert _event(final_turn, "audio")["audio"] == "mock-deepgram-wav"
        [microphone] = providers.microphones
        assert microphone.closed

        completed_requests = len(providers.completions)
        socket.send_bytes(b"\x01\x00" * 320)
        socket.send_json({"type": "text", "text": "Can I get another coffee?", "audio": True})
        socket.send_json({"type": "reset"})
        assert socket.receive_json()["scope"] == "input"
        assert socket.receive_json() == {"type": "reset", "order": {"phase": "ordering", "outcome": None}}
        assert len(providers.completions) == completed_requests
        assert microphone.frames == []

        providers.replies[:] = ["CONTINUE | One latte is $5.25."]
        socket.send_json({"type": "text", "text": "One latte, please.", "audio": False})
        new_turn = _receive_turn(socket)
        assert _event(new_turn, "reply")["text"] == "One latte is $5.25."
        assert [message["content"] for message in providers.completions[-1][1] if message["role"] == "user"] == [
            "One latte, please.",
        ]


def test_live_can_correct_an_order_then_close_without_guessing_satisfaction(tmp_path, providers):
    with TestClient(_app(tmp_path / "missing.db")) as client, client.websocket_connect("/ws/live") as socket:
        assert socket.receive_json()["type"] == "ready"
        providers.replies[:] = ["CHECKOUT | One latte comes to $5.25."]
        socket.send_json({"type": "text", "text": "One latte, and that's everything.", "audio": False})
        assert _event(_receive_turn(socket), "order")["phase"] == "feedback"

        providers.replies[:] = ["CORRECT | I'll make that an iced latte."]
        socket.send_json({"type": "text", "text": "Actually, make it iced.", "audio": False})
        correction = _receive_turn(socket)
        assert _event(correction, "order")["phase"] == "ordering"
        assert _event(correction, "order")["outcome"] is None

        providers.replies[:] = ["CHECKOUT | One iced latte comes to $5.25."]
        socket.send_json({"type": "text", "text": "That's everything.", "audio": False})
        assert _event(_receive_turn(socket), "order")["phase"] == "feedback"

        providers.replies[:] = ["UNCLEAR | Thanks for stopping by."]
        socket.send_json({"type": "text", "text": "I don't know.", "audio": False})
        unrated = _receive_turn(socket)
        assert _event(unrated, "order")["phase"] == "closed"
        assert _event(unrated, "order")["outcome"] == "unrated"
        assert "?" not in _event(unrated, "reply")["text"]


def test_live_skips_feedback_question_when_customer_is_already_happy(tmp_path, providers):
    providers.replies[:] = ["CHECKOUT | One latte comes to $5.25. Would you like a pastry?"]
    with TestClient(_app(tmp_path / "missing.db")) as client, client.websocket_connect("/ws/live") as socket:
        assert socket.receive_json()["type"] == "ready"
        socket.send_json({"type": "text", "text": "One latte. That’s all. I’m happy with my order.", "audio": False})
        finished = _receive_turn(socket)
        assert _event(finished, "order")["phase"] == "closed"
        assert _event(finished, "order")["outcome"] == "satisfied"
        reply = _event(finished, "reply")["text"]
        assert "$5.25" in reply
        assert "?" not in reply
        assert "pastry" not in reply
    assert len(providers.completions) == 1
