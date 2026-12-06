"""Exercise the director's read-only view of the profile applied to live replies."""

from contextlib import closing
from dataclasses import asdict, replace

from starlette.testclient import TestClient

from cafe.contract import LineItem, OrderResult, Profile, Utterance
from cafe.review.dashboard import create_app
from cafe.review.director import director_snapshot
from cafe.store import Store


def test_director_view_without_a_database_does_not_create_one(tmp_path):
    path = tmp_path / "missing.db"
    expected = {"active_profile": None, "decision": None}

    assert director_snapshot(path) == expected
    with TestClient(create_app(path)) as client:
        response = client.get("/api/live/director")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == expected
    assert not path.exists()


def test_director_view_follows_active_review_and_shows_applied_changes(tmp_path):
    path = tmp_path / "cafe.db"
    baseline = Profile(version=1, base_dials={"accent_scotland": 0.5},
                       emotion_weights={"excited": 0.8}, pace=1.3, upsell_level=0.9)
    updated = replace(baseline, version=2, voice="flux-maeve-en", pace=1.2, upsell_level=0.6,
                      base_dials={}, emotion_weights={"excited": 0.6, "calm": 0.4})

    with closing(Store(str(path))) as store, TestClient(create_app(path)) as client:
        baseline_id = store.add_weight_version(baseline)
        store.activate(baseline_id)
        assert client.get("/api/live/director").json() == {
            "active_profile": {"id": baseline_id, "profile": asdict(baseline)},
            "decision": None,
        }

        trial_id = store.start_trial(day=1, weight_version_id=baseline_id)
        store.add_order(trial_id, OrderResult(
            persona_id=1, completed=True, turns=3, rating=4,
            items=[LineItem("drip_coffee", 1, 3.50, 0.40)],
            utterances=[Utterance("customer", "Private conversation transcript")],
        ))
        trial = store.close_trial(trial_id)
        review_id = store.add_review(
            trial_id,
            input_summary={"conversation": "Private review input", "secret": "fixture-provider-token"},
            proposal={"source": "external", "expected_effect": "A calmer voice and fewer upsells",
                      "changes": {"pace": 0.4}, "raw_reply": "Private provider response"},
            rationale="Test a calmer voice and a slower pace.",
            validated={"profile": asdict(updated), "clamped": [{"field": "pace"}],
                       "dropped": [{"field": "invalid"}]},
            accepted=True,
        )
        updated_id = store.add_weight_version(updated, review_id)
        store.activate(updated_id)

        newer_trial_id = store.start_trial(day=2, weight_version_id=updated_id)
        store.close_trial(newer_trial_id)
        newer_review_id = store.add_review(
            newer_trial_id, {}, {"source": "rule"}, "An unrelated later review.", {}, True,
        )
        newer = replace(updated, version=3, pace=1.1)
        newer_id = store.add_weight_version(newer, newer_review_id)

        response = client.get("/api/live/director")
        assert response.status_code == 200
        snapshot = response.json()
        assert snapshot["active_profile"] == {"id": updated_id, "profile": asdict(updated)}
        decision = snapshot["decision"]
        assert decision["id"] == review_id
        assert decision["source"] == "external"
        assert decision["rationale"] == "Test a calmer voice and a slower pace."
        assert decision["expected_effect"] == "A calmer voice and fewer upsells"
        assert decision["accepted"] is True
        assert decision["created_at"]
        assert decision["trial"] == {"day": 1, "n_orders": 1, "mean_sat": trial.mean_sat,
                                     "objective": trial.objective}
        assert decision["validation"] == {"clamped": 1, "dropped": 1}
        assert {(item["field"], item.get("dial")): (item["before"], item["after"])
                for item in decision["changes"]} == {
            ("voice", None): ("flux-kit-en", "flux-maeve-en"),
            ("pace", None): (1.3, 1.2),
            ("upsell_level", None): (0.9, 0.6),
            ("base_dials", "accent_scotland"): (0.5, 0.0),
            ("emotion_weights", "excited"): (0.8, 0.6),
            ("emotion_weights", "calm"): (0.0, 0.4),
        }
        for private in ("Private conversation transcript", "Private review input", "fixture-provider-token",
                        "Private provider response", "An unrelated later review."):
            assert private not in response.text

        store.activate(newer_id)
        next_snapshot = client.get("/api/live/director").json()
        assert next_snapshot["active_profile"] == {"id": newer_id, "profile": asdict(newer)}
        assert next_snapshot["decision"]["id"] == newer_review_id
        assert next_snapshot["decision"]["changes"] == [{"field": "pace", "before": 1.2, "after": 1.1}]
        assert len(store.orders(trial_id)) == 1
