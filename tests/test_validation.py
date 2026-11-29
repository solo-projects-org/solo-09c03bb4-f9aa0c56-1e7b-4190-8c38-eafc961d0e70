"""Validation rules and the two 'no comparable group' diagnoses."""

from conftest import make_report, post_series, post_trial, day_payload

BEFORE = "2026-06-01"
AFTER = "2026-06-03"


def test_rejects_more_than_twelve_candidates(client):
    candidates = [{"string_id": f"C{i}", "rated_kw": 100.0} for i in range(13)]
    resp = client.post("/trials", json=day_payload(group_size=1, candidates=candidates))
    assert resp.status_code == 422
    assert "12" in resp.text


def test_rejects_test_string_among_candidates(client):
    payload = day_payload(candidates=[{"string_id": "T", "rated_kw": 100.0}])
    resp = client.post("/trials", json=payload)
    assert resp.status_code == 422


def test_rejects_group_size_larger_than_candidates(client):
    payload = day_payload(group_size=3, candidates=[{"string_id": "A", "rated_kw": 1.0}])
    assert client.post("/trials", json=payload).status_code == 400


def test_rejects_bad_dates_pairs_and_quarters(client):
    assert client.post("/trials", json=day_payload(before="2026-06-03", after="2026-06-01")).status_code == 422
    assert client.post("/trials", json=day_payload(before="6/1/2026")).status_code == 422
    post_trial(client, day_payload())
    bad_quarter = {
        "string_id": "A",
        "readings": [{"reading_date": BEFORE, "quarter_index": 96, "energy_kwh": 1}],
    }
    assert client.post("/trials/t1/readings", json=bad_quarter).status_code == 400
    wrong_day = {
        "string_id": "A",
        "readings": [{"reading_date": "2026-07-01", "quarter_index": 0, "energy_kwh": 1}],
    }
    assert client.post("/trials/t1/readings", json=wrong_day).status_code == 400
    unregistered = {
        "string_id": "ZZ",
        "readings": [{"reading_date": BEFORE, "quarter_index": 0, "energy_kwh": 1}],
    }
    assert client.post("/trials/t1/readings", json=unregistered).status_code == 400
    negative = {
        "string_id": "A",
        "readings": [{"reading_date": BEFORE, "quarter_index": 0, "energy_kwh": -1}],
    }
    assert client.post("/trials/t1/readings", json=negative).status_code == 400


def test_reason_is_insufficient_comparison_strings(client):
    post_trial(
        client,
        day_payload(
            group_size=2,
            candidates=[{"string_id": "A", "rated_kw": 100.0}, {"string_id": "B", "rated_kw": 100.0}],
        ),
    )
    post_series(client, "t1", "T", BEFORE, AFTER, [10], [11])
    post_series(client, "t1", "A", BEFORE, AFTER, [10], [10.1])
    post_series(client, "t1", "B", BEFORE, AFTER, [10], [10.1])
    client.post("/cleanings", json={"string_id": "B", "cleaned_date": "2026-06-02"})
    payload = make_report(client, "t1")["payload"]
    assert payload["comparable"] is False
    assert payload["reason"] == "insufficient_comparison_strings"
    assert "cleaning record" in payload["reason_detail"]


def test_reason_is_insufficient_paired_quarters(client):
    post_trial(
        client,
        day_payload(
            group_size=2,
            min_pairs=5,
            candidates=[{"string_id": "A", "rated_kw": 100.0}, {"string_id": "B", "rated_kw": 100.0}],
        ),
    )
    # Only two paired quarters; min_pairs is five.
    for sid in ("T", "A", "B"):
        post_series(client, "t1", sid, BEFORE, AFTER, [10, 10], [10.5, 10.5])
    payload = make_report(client, "t1")["payload"]
    assert payload["comparable"] is False
    assert payload["reason"] == "insufficient_paired_quarters"
    assert payload["best_pair_count"] == 2
    assert payload["test_string_data"]["paired_both_days"] == 2


def test_missing_test_string_data_is_insufficient_paired_quarters(client):
    post_trial(client, day_payload(candidates=[{"string_id": "A", "rated_kw": 100.0}]))
    post_series(client, "t1", "A", BEFORE, AFTER, [10], [10.1])
    payload = make_report(client, "t1")["payload"]
    assert payload["comparable"] is False
    assert payload["reason"] == "insufficient_paired_quarters"
    assert payload["test_string_data"] == {
        "before_day_quarters": 0,
        "after_day_quarters": 0,
        "paired_both_days": 0,
    }


def test_no_bounds_when_nothing_comparable(client):
    post_trial(client, day_payload(candidates=[{"string_id": "A", "rated_kw": 100.0}]))
    post_series(client, "t1", "T", BEFORE, AFTER, [10], [10.5])
    payload = make_report(client, "t1")["payload"]
    assert payload["comparable"] is False
    assert "gain_lower_bound_per_kw" not in payload
    assert "all_groups_positive_gain" not in payload
