import json
import sqlite3
from contextlib import closing

import pytest

from cafe.contract import LineItem, OrderResult, Profile, TrialSummary, Utterance
from cafe.dials import ACCENTS, CHARACTERS, EMOTIONS, PACE_RANGE, VOICES, clamp, group
from cafe.menu import load_menu, max_margin_per_order
from cafe.scoring import SAT_FLOOR, TURN_CAP, W_PROFIT, W_SAT, daily_summary, order_profit, order_sat
from cafe.store import Store, profile_from_json, profile_to_json


@pytest.mark.parametrize(
    ("expected_group", "catalog", "groups_by_maximum"),
    [
        (
            "emotion", EMOTIONS,
            {
                1.0: (
                    "affectionate aggressive amazed angry apologetic confident curious elated enthusiastic "
                    "enunciate excited flirtatious frustrated humorous joyful panicked playful_animated "
                    "playful_chill sad sarcastic serene skeptical sympathetic terrified tired whisper angry_wow"
                ),
                1.25: "whisper_wow",
                1.5: "serene_wow",
                4.0: "laugh_wow",
            },
        ),
        (
            "accent", ACCENTS,
            {
                1.0: (
                    "accent_australia accent_england accent_hongkong accent_india accent_ireland accent_malaysia "
                    "accent_newzealand accent_philippines accent_scotland accent_singapore accent_southafrica "
                    "accent_wales accent_westindies"
                ),
            },
        ),
        (
            "character", CHARACTERS,
            {
                0.5: "phone underwater",
                1.0: (
                    "chipmunks deep_authoritative dr_evil dr_strangelove horse_announcer nervous old_timey_radio "
                    "plugged_nose"
                ),
                1.5: "cowboy golf_announcer stadium_announcer",
                2.0: "auctioneer drunk_cowboy out_of_breath",
                3.0: "drunk",
            },
        ),
    ],
    ids=["emotions", "accents", "characters"],
)
def test_dial_catalog_matches_steering_reference(expected_group, catalog, groups_by_maximum):
    expected = {
        name: (0.0, maximum)
        for maximum, names in groups_by_maximum.items()
        for name in names.split()
    }
    assert catalog == expected
    for name, (minimum, maximum) in expected.items():
        assert group(name) == expected_group
        assert clamp(name, minimum - 1.0) == minimum
        assert clamp(name, maximum / 2) == maximum / 2
        assert clamp(name, maximum + 1.0) == maximum


def test_voice_catalog_and_unknown_dial():
    voice_names = (
        "alexis bree brittany brooke bruce clark cliff cole colin conor deepa donovan drew elise gemma hal haley "
        "hannah harriet heather hendrik jack kai kelsey kit krista luke maeve marcelo marcus meena meghan miles "
        "naveen nora paige priya renee robbie robyn rufus russ sean sharon sienna steve tanner tara wade wes"
    )
    assert set(VOICES) == {f"flux-{name}-en" for name in voice_names.split()}
    assert len(VOICES) == len(set(VOICES)) == 50
    assert PACE_RANGE == (0.7, 1.4)
    assert group("not_a_dial") is None
    assert clamp("not_a_dial", 0.4) is None


@pytest.fixture
def menu():
    return {
        "drip_coffee": {"price": 4.0, "cost": 1.0, "category": "drink"},
        "espresso": {"price": 3.0, "cost": 1.25, "category": "drink"},
        "pastry": {"price": 4.0, "cost": 3.0, "category": "food"},
        "extra_shot": {"price": 1.5, "cost": 0.25, "category": "addon"},
        "syrup": {"price": 1.0, "cost": 0.25, "category": "addon"},
        "cream": {"price": 0.5, "cost": 0.25, "category": "addon"},
    }


def test_default_and_custom_menu(tmp_path, menu):
    default = load_menu()
    assert {entry["category"] for entry in default.values()} == {"drink", "food", "addon"}
    assert sum(entry["category"] == "addon" for entry in default.values()) >= 4
    assert all(0 <= entry["cost"] < entry["price"] for entry in default.values())

    path = tmp_path / "custom-menu.json"
    path.write_text(json.dumps(menu), encoding="utf-8")
    assert load_menu(str(path)) == menu
    assert max_margin_per_order(menu) == pytest.approx(6.0)


@pytest.fixture
def orders():
    return [
        OrderResult(
            persona_id=8,
            completed=True,
            turns=6,
            rating=5,
            items=[LineItem("drip_coffee", 2, 4.0, 1.0), LineItem("extra_shot", 1, 1.5, 0.25, True)],
            utterances=[
                Utterance("cafe", "Welcome. What can I get you?", {"sympathetic": 0.55}),
                Utterance("customer", "Two drip coffees, please."),
                Utterance("cafe", "Would you like an extra shot?", {"affectionate": 0.3}),
                Utterance("customer", "Yes, thanks."),
                Utterance("cafe", "Two drip coffees and an extra shot."),
                Utterance("customer", "That's right."),
            ],
            review_text="The offer was helpful.",
        ),
        OrderResult(
            persona_id=None,
            completed=True,
            turns=13,
            rating=4,
            items=[LineItem("pastry", 1, 4.0, 3.0)],
            utterances=[Utterance("cafe", "Welcome.")] + [
                line
                for _ in range(6)
                for line in (Utterance("customer", "A pastry, please."), Utterance("cafe", "A pastry."))
            ],
            review_text="A little slow, but fine.",
        ),
        OrderResult(
            persona_id=11,
            completed=False,
            turns=2,
            rating=None,
            items=[LineItem("drip_coffee", 1, 4.0, 1.0)],
            utterances=[Utterance("cafe", "Hello!"), Utterance("customer", "I have to go.")],
            review_text="I left before ordering.",
        ),
    ]


def test_profit_and_satisfaction(orders):
    assert (TURN_CAP, W_PROFIT, W_SAT, SAT_FLOOR) == (12, 0.5, 0.5, 0.6)
    assert [order_profit(order) for order in orders] == pytest.approx([7.25, 1.0, 0.0])
    assert [order_sat(order) for order in orders] == pytest.approx([0.9, 0.65, 0.0])


def test_daily_summary_objective_and_satisfaction_floor(menu, orders):
    summary = daily_summary(orders, menu, trial_id=21, day=3, weight_version_id=5)
    assert (summary.trial_id, summary.day, summary.weight_version_id, summary.n_orders) == (21, 3, 5, 3)
    assert summary.mean_profit == pytest.approx(2.75)
    assert summary.mean_sat == pytest.approx(1.55 / 3)
    assert summary.objective == pytest.approx(0.5 * (2.75 / 6 + 1.55 / 3))
    assert summary.valid is False

    above_floor = daily_summary(orders[:1], menu, 22, 4, 5)
    assert above_floor.mean_profit == pytest.approx(7.25)
    assert above_floor.objective == pytest.approx(0.95)
    assert above_floor.valid is True

    empty = daily_summary([], menu, 23, 5, 5)
    assert empty == TrialSummary(23, 5, 5, 0, 0.0, 0.0, 0.0, False)


def test_profile_serialization_and_in_memory_round_trip(menu, orders):
    profile = Profile(
        version=1,
        voice="flux-alexis-en",
        base_dials={"accent_ireland": 0.5},
        emotion_weights={"confident": 0.4, "sympathetic": 0.55},
        pace=0.91,
        upsell_level=0.37,
    )
    assert profile_from_json(profile_to_json(profile)) == profile

    store = Store(":memory:", menu)
    version_id = store.add_weight_version(profile)
    store.activate(version_id)
    assert store.active_profile() == (version_id, profile)
    assert store.profile(version_id) == profile

    trial_id = store.start_trial(3, version_id)
    order_ids = [store.add_order(trial_id, order) for order in orders]
    assert len(set(order_ids)) == len(orders)

    closed = store.close_trial(trial_id)
    assert closed == daily_summary(orders, menu, trial_id, 3, version_id)
    assert store.trials() == [closed]
    assert store.orders(trial_id) == [(order, order_profit(order), order_sat(order)) for order in orders]
    store.close()


def test_activation_preserves_trial_and_review_lineage(tmp_path, menu, orders):
    path = tmp_path / "lineage.sqlite"
    store = Store(str(path), menu)
    first = store.add_weight_version(Profile(version=1))
    store.activate(first)
    trial_id = store.start_trial(1, first)
    store.add_order(trial_id, orders[0])
    first_summary = store.close_trial(trial_id)
    open_trial = store.start_trial(2, first)

    review_id = store.add_review(trial_id, {"orders": 1}, {"pace": 0.9}, "A calmer pace", {"pace": 0.9}, True)
    new_profile = Profile(version=2, pace=0.9)
    second = store.add_weight_version(new_profile, review_id)
    store.activate(second)
    assert store.active_profile() == (second, new_profile)

    store.add_order(open_trial, orders[2])
    open_trial_summary = store.close_trial(open_trial)
    new_trial = store.start_trial(3, second, source="live")
    live_order_id = store.add_order(new_trial, orders[1])
    second_summary = store.close_trial(new_trial)

    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute(
            "SELECT id, status, review_id FROM weight_versions ORDER BY id"
        ).fetchall() == [(first, "retired", None), (second, "active", review_id)]
        assert connection.execute(
            "SELECT trial_id, weight_version_id FROM orders ORDER BY id"
        ).fetchall() == [(trial_id, first), (open_trial, first), (new_trial, second)]
        review = connection.execute(
            "SELECT trial_id, input_summary_json, proposal_json, rationale, validated_json, accepted "
            "FROM reviews WHERE id = ?",
            (review_id,),
        ).fetchone()
        assert (review[0], review[3], review[5]) == (trial_id, "A calmer pace", 1)
        assert [json.loads(review[index]) for index in (1, 2, 4)] == [{"orders": 1}, {"pace": 0.9}, {"pace": 0.9}]
        assert connection.execute("SELECT source FROM trials WHERE id=?", (new_trial,)).fetchone() == ("live",)
        assert connection.execute("SELECT persona_id FROM orders WHERE id=?", (live_order_id,)).fetchone() == (None,)

    store.close()
    with closing(Store(str(path), menu)) as reopened:
        assert reopened.active_profile() == (second, new_profile)
        assert reopened.trials() == [first_summary, open_trial_summary, second_summary]
        assert reopened.orders(new_trial)[0][0] == orders[1]


def test_closed_trial_stays_consistent_across_connections(tmp_path, menu, orders):
    path = str(tmp_path / "trial.sqlite")
    with closing(Store(path, menu)) as writer, closing(Store(path, menu)) as closer:
        profile_id = writer.add_weight_version(Profile(version=1))
        writer.activate(profile_id)
        with pytest.raises(sqlite3.IntegrityError):
            writer.start_trial(1, profile_id + 1)

        trial_id = writer.start_trial(1, profile_id)
        writer.add_order(trial_id, orders[0])
        summary = closer.close_trial(trial_id)

        with pytest.raises(ValueError, match="closed"):
            writer.add_order(trial_id, orders[1])

        assert writer.close_trial(trial_id) == summary
        assert [result for result, _, _ in closer.orders(trial_id)] == [orders[0]]
