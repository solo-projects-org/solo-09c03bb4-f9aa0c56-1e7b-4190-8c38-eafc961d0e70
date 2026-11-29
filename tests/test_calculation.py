"""Exact arithmetic checks for the gain calculation.

Hand-computed scenario (normalisation matters):

test string T, 100 kW; controls A, 50 kW, B, 200 kW; group_size 2.
Quarters 0 and 1, before day and after day.

                q0 before / after      q1 before / after
T   (100 kW)    10 / 11                20 / 22
A   (50 kW)      4 /  4.1               8 /  8.3
B   (200 kW)    16 / 16.4              32 / 33.2

Normalised deltas (kWh/kW):
T: q0 = 1/100 = 0.01 ; q1 = 2/100 = 0.02      -> effect 0.015
A: q0 = 0.1/50 = 0.002 ; q1 = 0.3/50 = 0.006  -> effect 0.004
B: q0 = 0.4/200 = 0.002 ; q1 = 1.2/200 = 0.006 -> effect 0.004

Only one group exists, so gain = 0.015 - 0.004 = 0.011 in both bounds.

The second test shows capacity normalisation is not cosmetic: with raw kWh the
controls would average (0.1+0.4)/2 = 0.25 against the test's 1.5, giving a very
different (and wrong) number.
"""

from conftest import make_report, post_series, post_trial, day_payload

BEFORE = "2026-06-01"
AFTER = "2026-06-03"


def test_gain_matches_hand_computation(client):
    post_trial(
        client,
        day_payload(
            group_size=2,
            candidates=[
                {"string_id": "A", "rated_kw": 50.0},
                {"string_id": "B", "rated_kw": 200.0},
            ],
        ),
    )
    post_series(client, "t1", "T", BEFORE, AFTER, [10, 20], [11, 22])
    post_series(client, "t1", "A", BEFORE, AFTER, [4, 8], [4.1, 8.3])
    post_series(client, "t1", "B", BEFORE, AFTER, [16, 32], [16.4, 33.2])

    report = make_report(client, "t1")
    payload = report["payload"]
    assert payload["comparable"] is True
    assert payload["compared_group_count"] == 1
    group = payload["groups"][0]
    assert group["group"] == ["A", "B"]
    assert group["pair_count"] == 2
    assert group["test_effect_per_kw"] == 0.015
    assert group["comparison_effects_per_kw"] == {"A": 0.004, "B": 0.004}
    assert group["comparison_mean_effect_per_kw"] == 0.004
    assert group["gain_per_kw"] == 0.011
    assert payload["gain_lower_bound_per_kw"] == 0.011
    assert payload["gain_upper_bound_per_kw"] == 0.011
    assert payload["all_groups_positive_gain"] is True


def test_capacity_normalisation_changes_the_answer(client):
    # Same raw kWh, but controls have very different capacities.
    post_trial(
        client,
        day_payload(
            group_size=2,
            candidates=[
                {"string_id": "A", "rated_kw": 10.0},
                {"string_id": "B", "rated_kw": 1000.0},
            ],
        ),
    )
    post_series(client, "t1", "T", BEFORE, AFTER, [10], [11])
    post_series(client, "t1", "A", BEFORE, AFTER, [10], [11])
    post_series(client, "t1", "B", BEFORE, AFTER, [10], [10.1])
    payload = make_report(client, "t1")["payload"]
    group = payload["groups"][0]
    # A: 1/10 = 0.1 ; B: 0.1/1000 = 0.0001 -> mean 0.05005; test 1/100 = 0.01
    assert group["comparison_effects_per_kw"] == {"A": 0.1, "B": 0.0001}
    assert group["gain_per_kw"] == round(0.01 - 0.05005, 9)
    assert payload["all_groups_positive_gain"] is False
    assert payload["non_positive_groups"] == [{"group": ["A", "B"], "gain_per_kw": round(0.01 - 0.05005, 9)}]
    assert "positive-gain conclusion depends" in payload["conclusion"]
