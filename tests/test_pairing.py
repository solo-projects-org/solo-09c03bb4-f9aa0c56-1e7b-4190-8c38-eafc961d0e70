"""Pairing, control-eligibility and bound-enumeration behaviour."""

from conftest import make_report, post_series, post_trial, day_payload

BEFORE = "2026-06-01"
AFTER = "2026-06-03"


def test_pairing_is_per_quarter_and_uses_intersection(client):
    """A quarter pairs only when the test string AND every control have both days."""
    post_trial(
        client,
        day_payload(
            group_size=2,
            min_pairs=1,
            candidates=[{"string_id": "A", "rated_kw": 100.0}, {"string_id": "B", "rated_kw": 100.0}],
        ),
    )
    post_series(client, "t1", "T", BEFORE, AFTER, [10, 10, 10], [11, 11, 11], start_quarter=0)
    post_series(client, "t1", "A", BEFORE, AFTER, [10, 10, 10], [10.1, 10.1, 10.1], start_quarter=0)
    # B is missing its after-day reading at q1 and its before-day reading at q2.
    client.post(
        "/trials/t1/readings",
        json={
            "string_id": "B",
            "readings": [
                {"reading_date": BEFORE, "quarter_index": 0, "energy_kwh": 10},
                {"reading_date": AFTER, "quarter_index": 0, "energy_kwh": 10.1},
                {"reading_date": BEFORE, "quarter_index": 1, "energy_kwh": 10},
                {"reading_date": AFTER, "quarter_index": 2, "energy_kwh": 10.1},
            ],
        },
    )
    group = make_report(client, "t1")["payload"]["groups"][0]
    assert group["pair_count"] == 1
    assert group["meets_min_pairs"] is True


def test_min_pairs_filters_groups(client):
    post_trial(
        client,
        day_payload(
            group_size=2,
            min_pairs=3,
            candidates=[
                {"string_id": "A", "rated_kw": 100.0},
                {"string_id": "B", "rated_kw": 100.0},
                {"string_id": "C", "rated_kw": 100.0},
            ],
        ),
    )
    # Test string +5%, A and B +2%, so the group gain is +3% per kW.
    post_series(client, "t1", "T", BEFORE, AFTER, [10, 10, 10], [10.5, 10.5, 10.5])
    for sid in ("A", "B"):
        post_series(client, "t1", sid, BEFORE, AFTER, [10, 10, 10], [10.2, 10.2, 10.2])
    # C has only two paired quarters -> groups containing C fail min_pairs=3.
    post_series(client, "t1", "C", BEFORE, AFTER, [10, 10], [10.2, 10.2])
    payload = make_report(client, "t1")["payload"]
    assert payload["evaluated_group_count"] == 3
    assert payload["compared_group_count"] == 1
    assert payload["groups"][0]["group"] == ["A", "B"]
    assert payload["groups_excluded_for_pairs"] == 2
    assert payload["every_group_estimated"] is False
    assert payload["all_comparable_groups_positive_gain"] is True
    # Not every candidate group was estimated, so a universal positive-gain
    # conclusion must be withheld.
    assert payload["all_groups_positive_gain"] is False
    assert "not established for every group" in payload["conclusion"]


def test_cleaned_control_is_excluded_any_day_in_window(client):
    post_trial(
        client,
        day_payload(
            group_size=2,
            candidates=[
                {"string_id": "A", "rated_kw": 100.0},
                {"string_id": "B", "rated_kw": 100.0},
                {"string_id": "C", "rated_kw": 100.0},
            ],
        ),
    )
    for sid in ("T", "A", "B", "C"):
        post_series(client, "t1", sid, BEFORE, AFTER, [10], [10.5])
    # B cleaned on the in-between day, C cleaned on the after day.
    client.post("/cleanings", json={"string_id": "B", "cleaned_date": "2026-06-02"})
    client.post("/cleanings", json={"string_id": "C", "cleaned_date": AFTER})
    payload = make_report(client, "t1")["payload"]
    assert payload["eligible_comparison_strings"] == ["A"]
    assert payload["excluded_comparison_strings"] == ["B", "C"]
    assert payload["comparable"] is False
    assert payload["reason"] == "insufficient_comparison_strings"


def test_cleaning_outside_window_does_not_exclude(client):
    post_trial(client, day_payload(candidates=[{"string_id": "A", "rated_kw": 100.0}]))
    post_series(client, "t1", "T", BEFORE, AFTER, [10], [10.5])
    post_series(client, "t1", "A", BEFORE, AFTER, [10], [10.1])
    client.post("/cleanings", json={"string_id": "A", "cleaned_date": "2026-05-31"})
    client.post("/cleanings", json={"string_id": "A", "cleaned_date": "2026-06-04"})
    payload = make_report(client, "t1")["payload"]
    assert payload["eligible_comparison_strings"] == ["A"]
    assert payload["comparable"] is True


def test_bounds_attained_by_enumerated_groups(client):
    """Every group of the requested size is tried and both bounds are attained."""
    post_trial(
        client,
        day_payload(
            group_size=2,
            min_pairs=2,
            candidates=[
                {"string_id": "A", "rated_kw": 100.0},
                {"string_id": "B", "rated_kw": 100.0},
                {"string_id": "C", "rated_kw": 100.0},
            ],
        ),
    )
    post_series(client, "t1", "T", BEFORE, AFTER, [10, 10], [12, 12])  # +20%
    post_series(client, "t1", "A", BEFORE, AFTER, [10, 10], [10.1, 10.1])  # +1%
    post_series(client, "t1", "B", BEFORE, AFTER, [10, 10], [10.2, 10.2])  # +2%
    post_series(client, "t1", "C", BEFORE, AFTER, [10, 10], [10.3, 10.3])  # +3%
    payload = make_report(client, "t1")["payload"]
    gains = {tuple(g["group"]): g["gain_per_kw"] for g in payload["groups"]}
    assert gains == {
        ("A", "B"): 0.0185,
        ("A", "C"): 0.018,
        ("B", "C"): 0.0175,
    }
    assert payload["gain_upper_bound_per_kw"] == 0.0185
    assert payload["gain_lower_bound_per_kw"] == 0.0175
    assert payload["upper_bound"]["group"] == ["A", "B"]
    assert payload["lower_bound"]["group"] == ["B", "C"]
    assert payload["all_groups_positive_gain"] is True
