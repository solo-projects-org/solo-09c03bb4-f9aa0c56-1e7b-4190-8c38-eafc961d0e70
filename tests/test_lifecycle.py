"""Report lifecycle: staleness after supplements/corrections, publish rules."""

from conftest import make_report, post_series, post_trial, day_payload

BEFORE = "2026-06-01"
AFTER = "2026-06-03"


def setup_trial(client):
    post_trial(client, day_payload(candidates=[{"string_id": "A", "rated_kw": 100.0}]))
    post_series(client, "t1", "T", BEFORE, AFTER, [10, 10], [11, 11])
    post_series(client, "t1", "A", BEFORE, AFTER, [10, 10], [10.1, 10.1])


def test_supplementing_readings_marks_old_report_stale(client):
    setup_trial(client)
    first = make_report(client, "t1")
    assert first["status"] == "draft"
    assert first["stale"] is False

    # Supplement a previously missing quarter for both the test string and the
    # control, creating one more pair.
    client.post(
        "/trials/t1/readings",
        json={
            "string_id": "A",
            "readings": [
                {"reading_date": BEFORE, "quarter_index": 2, "energy_kwh": 10},
                {"reading_date": AFTER, "quarter_index": 2, "energy_kwh": 10.1},
            ],
        },
    )
    client.post(
        "/trials/t1/readings",
        json={
            "string_id": "T",
            "readings": [
                {"reading_date": BEFORE, "quarter_index": 2, "energy_kwh": 10},
                {"reading_date": AFTER, "quarter_index": 2, "energy_kwh": 11},
            ],
        },
    )
    old = client.get(f"/reports/{first['report_id']}").json()
    assert old["status"] == "stale"
    assert old["stale"] is True
    assert old["based_on_current_inputs"] is False

    # Publishing the old one is refused; the payload is unchanged (it is the
    # historical result), but it must not be issued.
    resp = client.post(f"/reports/{first['report_id']}/publish")
    assert resp.status_code == 409
    assert "recompute" in resp.json()["detail"]

    fresh = make_report(client, "t1")
    assert fresh["status"] == "draft"
    assert fresh["payload"]["groups"][0]["pair_count"] == 3
    assert client.post(f"/reports/{fresh['report_id']}/publish").status_code == 200


def test_correcting_a_reading_marks_old_report_stale(client):
    setup_trial(client)
    first = make_report(client, "t1")
    client.post(f"/reports/{first['report_id']}/publish")
    # Correct an already-reported value.
    client.post(
        "/trials/t1/readings",
        json={
            "string_id": "A",
            "readings": [{"reading_date": AFTER, "quarter_index": 0, "energy_kwh": 10.2}],
        },
    )
    old = client.get(f"/reports/{first['report_id']}").json()
    assert old["status"] == "stale"
    # A published report that went stale keeps its published_at as history but
    # reports stale status and cannot be re-published until recomputed.
    assert old["published_at"] is not None
    assert client.post(f"/reports/{first['report_id']}/publish").status_code == 409


def test_correcting_cleaning_record_marks_old_report_stale_and_restores(client):
    post_trial(
        client,
        day_payload(
            group_size=2,
            candidates=[{"string_id": "A", "rated_kw": 100.0}, {"string_id": "B", "rated_kw": 100.0}],
        ),
    )
    for sid in ("T", "A", "B"):
        post_series(client, "t1", sid, BEFORE, AFTER, [10], [10.5])
    report = make_report(client, "t1")
    assert report["payload"]["eligible_comparison_strings"] == ["A", "B"]

    # Wrongly recorded cleaning; correcting it (deleting) must invalidate the report.
    wrong = client.post("/cleanings", json={"string_id": "B", "cleaned_date": "2026-06-02"}).json()
    stale = client.get(f"/reports/{report['report_id']}").json()
    assert stale["status"] == "stale"

    client.delete(f"/cleanings/{wrong['cleaning_id']}")
    restored = client.get(f"/reports/{report['report_id']}").json()
    assert restored["status"] == "draft"
    assert restored["based_on_current_inputs"] is True
    assert client.post(f"/reports/{report['report_id']}/publish").status_code == 200


def test_correcting_a_cleaning_date_marks_old_report_stale(client):
    post_trial(
        client,
        day_payload(
            group_size=2,
            candidates=[{"string_id": "A", "rated_kw": 100.0}, {"string_id": "B", "rated_kw": 100.0}],
        ),
    )
    for sid in ("T", "A", "B"):
        post_series(client, "t1", sid, BEFORE, AFTER, [10], [10.5])
    report = make_report(client, "t1")
    # A cleaning recorded on a harmless day (outside the window)...
    record = client.post("/cleanings", json={"string_id": "B", "cleaned_date": "2026-05-01"}).json()
    assert client.get(f"/reports/{report['report_id']}").json()["status"] == "draft"
    # ...corrected to a day inside the window.
    patched = client.patch(
        f"/cleanings/{record['cleaning_id']}", json={"cleaned_date": "2026-06-02"}
    )
    assert patched.status_code == 200
    assert patched.json()["previous"] == {"string_id": "B", "cleaned_date": "2026-05-01"}
    assert client.get(f"/reports/{report['report_id']}").json()["status"] == "stale"
    fresh = make_report(client, "t1")["payload"]
    assert fresh["eligible_comparison_strings"] == ["A"]


def test_list_reports_shows_each_status(client):
    setup_trial(client)
    a = make_report(client, "t1")
    client.post(f"/reports/{a['report_id']}/publish")
    client.post(
        "/trials/t1/readings",
        json={
            "string_id": "A",
            "readings": [{"reading_date": BEFORE, "quarter_index": 1, "energy_kwh": 10.2}],
        },
    )
    b = make_report(client, "t1")
    assert b["report_id"] != a["report_id"]
    rows = client.get("/trials/t1/reports").json()
    assert [r["status"] for r in rows] == ["stale", "draft"]
    assert all("payload" not in r for r in rows)


def test_readings_shared_across_trials_invalidate_both(client):
    """One physical string's data feeds every trial that uses it."""
    post_trial(client, day_payload(trial_id="t1", candidates=[{"string_id": "A", "rated_kw": 100.0}]))
    post_trial(client, day_payload(trial_id="t2", candidates=[{"string_id": "A", "rated_kw": 100.0}]))
    for tid in ("t1", "t2"):
        post_series(client, tid, "T", BEFORE, AFTER, [10], [10.5])
        post_series(client, tid, "A", BEFORE, AFTER, [10], [10.1])
    r1 = make_report(client, "t1")
    r2 = make_report(client, "t2")
    client.post(
        "/trials/t1/readings",
        json={
            "string_id": "A",
            "readings": [{"reading_date": AFTER, "quarter_index": 0, "energy_kwh": 10.2}],
        },
    )
    assert client.get(f"/reports/{r1['report_id']}").json()["status"] == "stale"
    assert client.get(f"/reports/{r2['report_id']}").json()["status"] == "stale"


def test_duplicate_trial_id_is_conflict(client):
    post_trial(client, day_payload())
    resp = client.post("/trials", json=day_payload())
    assert resp.status_code == 409


def test_unknown_ids_return_404(client):
    assert client.post("/trials/nope/reports").status_code == 404
    assert client.get("/reports/nope").status_code == 404
    assert client.get("/trials/nope").status_code == 404
    assert client.delete("/cleanings/999").status_code == 404
