"""Boundary cases: full-day pairing, group sizes, candidate cap, demo seed."""

from conftest import make_report, post_series, post_trial, day_payload

BEFORE = "2026-06-01"
AFTER = "2026-06-03"


def test_full_utc_day_pairs_all_96_quarters(client):
    post_trial(client, day_payload(min_pairs=96))
    quarters = list(range(96))
    post_series(client, "t1", "T", BEFORE, AFTER, [1.0] * 96, [1.1] * 96)
    post_series(client, "t1", "A", BEFORE, AFTER, [1.0] * 96, [1.01] * 96)
    payload = make_report(client, "t1")["payload"]
    assert payload["comparable"] is True
    assert payload["groups"][0]["pair_count"] == 96
    assert payload["groups"][0]["paired_quarters"] == quarters


def test_group_of_one_is_supported(client):
    post_trial(client, day_payload(group_size=1))
    post_series(client, "t1", "T", BEFORE, AFTER, [10, 10], [11, 11])
    post_series(client, "t1", "A", BEFORE, AFTER, [10, 10], [10.2, 10.2])
    post_series(client, "t1", "B", BEFORE, AFTER, [10, 10], [10.4, 10.4])
    payload = make_report(client, "t1")["payload"]
    assert payload["compared_group_count"] == 2
    # Default conftest capacities: A = 50 kW, B = 200 kW.
    # T: +1 kWh / 100 kW = +0.01 kWh/kW.
    # A: +0.2 kWh / 50 kW = +0.004 -> gain 0.006.
    # B: +0.4 kWh / 200 kW = +0.002 -> gain 0.008.
    gains = {tuple(g["group"]): g["gain_per_kw"] for g in payload["groups"]}
    assert gains == {("A",): 0.006, ("B",): 0.008}
    assert payload["lower_bound"]["group"] == ["A"]
    assert payload["upper_bound"]["group"] == ["B"]


def test_twelve_candidates_are_allowed(client):
    candidates = [{"string_id": f"C{i:02d}", "rated_kw": 100.0} for i in range(12)]
    post_trial(client, day_payload(group_size=12, min_pairs=1, candidates=candidates))
    assert client.get("/trials/t1").json()["group_size"] == 12


def test_demo_seed_is_reproducible_and_idempotent(client):
    first = client.post("/admin/seed-demo")
    assert first.status_code == 200
    assert first.json()["created"] is True
    second = client.post("/admin/seed-demo")
    assert second.json()["created"] is False
    payload = make_report(client, "demo-2026-06-01")["payload"]
    assert payload["eligible_comparison_strings"] == ["C1", "C2", "C3"]
    assert payload["excluded_comparison_strings"] == ["C4", "C5"]
    assert payload["compared_group_count"] == 3
    assert payload["all_groups_positive_gain"] is True
    assert payload["gain_lower_bound_per_kw"] < payload["gain_upper_bound_per_kw"]
    # Recomputing from unchanged data gives an identical payload.
    again = make_report(client, "demo-2026-06-01")["payload"]
    assert again == payload


def test_repeated_readings_upsert_counts(client):
    post_trial(client, day_payload())
    resp = post_series(client, "t1", "A", BEFORE, AFTER, [10], [10.5])
    assert resp["inserted"] == 2 and resp["updated"] == 0
    resp = post_series(client, "t1", "A", BEFORE, AFTER, [10], [10.6])
    assert resp["inserted"] == 0 and resp["updated"] == 2


def test_duplicate_quarter_in_one_request_is_rejected(client):
    post_trial(client, day_payload())
    resp = client.post(
        "/trials/t1/readings",
        json={
            "string_id": "A",
            "readings": [
                {"reading_date": BEFORE, "quarter_index": 1, "energy_kwh": 1},
                {"reading_date": BEFORE, "quarter_index": 1, "energy_kwh": 2},
            ],
        },
    )
    assert resp.status_code == 400
