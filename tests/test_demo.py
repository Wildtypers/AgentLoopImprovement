"""Check the offline investor demo against the real cafe review loop."""

import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest
from openai import RateLimitError

from cafe.review import demo, loop
from cafe.review.demo import run_demo


async def _collect(scenario="commuter", drink="drip_coffee", review_mode="rule", **options):
    events = []

    async def emit(event):
        events.append(event)

    await run_demo(scenario, drink, review_mode, emit, delay=0, **options)
    return events


def test_demo_compares_real_orders_after_activating_the_reviewed_profile(monkeypatch):
    simulate_order = loop.simulate_order
    cases = {}

    async def record(profile, persona, menu, rng, mode):
        random_state = rng.getstate()
        result = await simulate_order(profile, persona, menu, rng, mode)
        cases.setdefault(profile.version, []).append((persona, random_state, result))
        return result

    monkeypatch.setattr(loop, "simulate_order", record)
    events = asyncio.run(_collect())
    assert [event["type"] for event in events if event["type"] != "utterance"] == [
        "trial", "result", "review", "trial", "result", "review", "finished",
    ]
    before, after = (event for event in events if event["type"] == "trial")
    first_review, second_review = (event for event in events if event["type"] == "review")
    assert before["profile"]["version"] == 1
    assert after["profile"]["version"] == 2
    assert before["customer"] == after["customer"]
    assert before["drink"] == after["drink"]
    assert first_review["source"] == "rule"
    assert first_review["rationale"]
    assert first_review["changes"]["pace"] == pytest.approx(1.2)
    assert first_review["previous_profile"] == before["profile"]
    assert first_review["profile"] == after["profile"]
    assert second_review["previous_profile"] == after["profile"]
    assert events[-1]["profile"] == second_review["profile"]

    assert [case[:2] for case in cases[1]] == [case[:2] for case in cases[2]]
    assert len(cases[1]) == len(cases[2]) == 6
    results = [event for event in events if event["type"] == "result"]
    assert [event["order"]["completed"] for event in results] == [False, True]
    assert [event["completed_orders"] for event in results] == [1, 6]
    for day, result in enumerate(results, 1):
        assert result["summary"]["weight_version_id"] == day
        assert result["summary"]["n_orders"] == len(cases[day])
        featured = cases[day][0][2]
        messages = [(event["speaker"], event["text"], event["dials"]) for event in events
                    if event["type"] == "utterance" and event["day"] == day]
        assert messages == [(line.speaker, line.text, line.dials) for line in featured.utterances]


def test_demo_runs_are_deterministic_and_isolated(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    async def compare():
        return await asyncio.gather(_collect(), _collect())

    first, second = asyncio.run(compare())
    assert first == second
    assert not any(tmp_path.iterdir())


def test_demo_falls_back_when_external_reviewer_is_not_configured(monkeypatch):
    monkeypatch.delenv("CAFE_REVIEW_AGENT_URL", raising=False)
    events = asyncio.run(_collect(review_mode="external"))
    reviews = [event for event in events if event["type"] == "review"]
    assert len(reviews) == 2
    assert all(event["source"] == "rule" and event["reviewer_error"] for event in reviews)


@pytest.mark.parametrize("fail", [False, True])
def test_demo_deepgram_speaks_the_recorded_lines_using_each_trial_profile(monkeypatch, fail):
    from cafe.review.demo_audio import DemoAudio

    calls = []
    closed = []

    class Audio:
        async def render(self, line, profile):
            calls.append((line.speaker, line.text, profile.version, profile.pace))
            if fail:
                raise RuntimeError("Provider-only diagnostic")
            voice = profile.voice if line.speaker == "cafe" else "flux-marcus-en"
            return {"audio": "mock-wav", "audio_voice": voice, "audio_pace": 1.0,
                    "audio_steered": line.speaker == "cafe"}, 0.0

        async def close(self):
            closed.append(True)

    async def make_audio():
        return Audio()

    monkeypatch.setenv("DEEPGRAM_API_KEY", "mock-key")
    monkeypatch.setattr(DemoAudio, "from_env", staticmethod(make_audio))
    events = asyncio.run(_collect(audio=True))
    utterances = [event for event in events if event["type"] == "utterance"]

    assert events[-1]["type"] == "finished"
    assert closed == [True]
    assert len(utterances) > 2
    if fail:
        assert len(calls) == 1
        assert sum(bool(line.get("audio_error")) for line in utterances) == 1
        assert not any(line.get("audio") for line in utterances)
        assert "Provider-only diagnostic" not in str(events)
    else:
        pace_by_day = {1: 1.3, 2: 1.2}
        assert calls == [(line["speaker"], line["text"], line["day"], pace_by_day[line["day"]])
                         for line in utterances]
        assert all(line["audio"] == "mock-wav" for line in utterances)
        assert {line["audio_voice"] for line in utterances} == {"flux-kit-en", "flux-marcus-en"}


def test_demo_llm_dialogue_rewrites_one_order_per_six_order_trial(monkeypatch):
    simulate_order = loop.simulate_order
    review_trial = loop.review_trial
    calls = {}
    rewrites = []
    reviewed_orders = []

    async def record(profile, persona, menu, rng, mode):
        state = rng.getstate()
        result = await simulate_order(profile, persona, menu, rng, mode)
        calls.setdefault(profile.version, []).append((mode, persona, state, result))
        return result

    async def generate_dialogue(order, persona, profile):
        rewrites.append((profile.version, persona, order))
        first, *rest = order.utterances
        rewritten = replace(first, text=f"AI greeting for profile {profile.version}.")
        return replace(order, utterances=[rewritten, *rest])

    async def record_review(store, summary, profile, mode):
        reviewed_orders.append([order for order, _, _ in store.orders(summary.trial_id)])
        await review_trial(store, summary, profile, mode)

    monkeypatch.setenv("GEMINI_API_KEY", "mock-key")
    monkeypatch.setattr(loop, "simulate_order", record)
    monkeypatch.setattr(loop, "review_trial", record_review)
    monkeypatch.setattr(demo, "generate_dialogue", generate_dialogue)
    events = asyncio.run(_collect(dialogue_mode="llm"))

    assert len(calls[1]) == len(calls[2]) == 6
    assert [call[:3] for call in calls[1]] == [call[:3] for call in calls[2]]
    assert all(call[0] == "rule" for call in calls[1])
    assert rewrites == [(day, calls[day][0][1], calls[day][0][3]) for day in (1, 2)]
    results = [event["summary"] for event in events if event["type"] == "result"]
    assert [(result["day"], result["n_orders"]) for result in results] == [(1, 6), (2, 6)]
    for day, orders in enumerate(reviewed_orders, 1):
        assert orders[1:] == [call[3] for call in calls[day][1:]]
        assert orders[0].utterances[0].text == f"AI greeting for profile {day}."
        assert replace(orders[0], utterances=calls[day][0][3].utterances) == calls[day][0][3]
        notice = next(event for event in events if event["type"] == "dialogue" and event["day"] == day)
        first_line = next(event for event in events if event["type"] == "utterance" and event["day"] == day)
        assert notice["source"] == "llm"
        assert events.index(notice) < events.index(first_line)
        assert first_line["text"] == orders[0].utterances[0].text


def test_demo_rate_limit_keeps_orders_reviews_and_audio_running(monkeypatch):
    from cafe.review.demo_audio import DemoAudio

    requests = []
    response = SimpleNamespace(request=SimpleNamespace(headers={}), status_code=429, headers={},
                               history=[], next_request=None)

    async def generate_dialogue(order, persona, profile):
        requests.append(profile.version)
        raise RateLimitError("Provider-only diagnostic", response=response, body=None)

    async def render(line, profile):
        return {"audio": "mock-wav"}, 0.0

    async def close():
        pass

    async def make_audio():
        return SimpleNamespace(render=render, close=close)

    monkeypatch.setenv("GEMINI_API_KEY", "mock-key")
    monkeypatch.setattr(demo, "generate_dialogue", generate_dialogue)
    monkeypatch.setattr(DemoAudio, "from_env", staticmethod(make_audio))
    scripted = asyncio.run(_collect(audio=True))
    events = asyncio.run(_collect(dialogue_mode="llm", audio=True))

    assert requests == [1]
    assert events[-1]["type"] == "finished"
    notices = [event for event in events if event["type"] == "dialogue"]
    assert [(event["day"], event["source"]) for event in notices] == [(1, "rule"), (2, "rule")]
    assert "429" in notices[0]["message"]
    assert "Provider-only diagnostic" not in str(events)
    assert [event for event in events if event["type"] != "dialogue"] == scripted


@pytest.mark.parametrize(
    ("scenario", "drink", "review_mode"),
    [
        ("unknown", "drip_coffee", "rule"),
        ("commuter", "unknown", "rule"),
        ("commuter", "drip_coffee", "unknown"),
    ],
)
def test_demo_rejects_invalid_selections(scenario, drink, review_mode):
    with pytest.raises(ValueError):
        asyncio.run(_collect(scenario, drink, review_mode))
