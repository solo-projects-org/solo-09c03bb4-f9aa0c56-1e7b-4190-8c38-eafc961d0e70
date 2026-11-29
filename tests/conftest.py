"""Test fixtures: each test gets its own SQLite database and app lifespan."""

from __future__ import annotations

import importlib

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("PV_DB_PATH", str(tmp_path / "test.db"))
    from app import db

    importlib.reload(db)
    from app import main

    importlib.reload(main)
    with TestClient(main.app) as c:
        yield c


def day_payload(
    *,
    trial_id: str = "t1",
    test_id: str = "T",
    test_kw: float = 100.0,
    before: str = "2026-06-01",
    after: str = "2026-06-03",
    group_size: int = 1,
    min_pairs: int = 1,
    candidates=None,
) -> dict:
    return {
        "trial_id": trial_id,
        "test_string_id": test_id,
        "test_rated_kw": test_kw,
        "before_date": before,
        "after_date": after,
        "group_size": group_size,
        "min_pairs": min_pairs,
        "candidates": candidates
        or [
            {"string_id": "A", "rated_kw": 50.0},
            {"string_id": "B", "rated_kw": 200.0},
        ],
    }


def post_trial(client, payload):
    resp = client.post("/trials", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()


def post_series(client, trial_id: str, string_id: str, before_day: str, after_day: str, before, after, start_quarter: int = 0):
    readings = []
    for i in range(max(len(before), len(after))):
        q = start_quarter + i
        if i < len(before):
            readings.append({"reading_date": before_day, "quarter_index": q, "energy_kwh": before[i]})
        if i < len(after):
            readings.append({"reading_date": after_day, "quarter_index": q, "energy_kwh": after[i]})
    resp = client.post(f"/trials/{trial_id}/readings", json={"string_id": string_id, "readings": readings})
    assert resp.status_code == 200, resp.text
    return resp.json()


def make_report(client, trial_id: str) -> dict:
    resp = client.post(f"/trials/{trial_id}/reports")
    assert resp.status_code == 201, resp.text
    return resp.json()
