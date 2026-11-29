"""Application services: transactional use cases and report lifecycle.

Report lifecycle
----------------
A report stores the payload computed at creation time plus a fingerprint of
every input it used.  Its status is *derived on read* from that fingerprint:

* ``draft``     -- computed from the current inputs, not yet published.
* ``published`` -- computed from the current inputs and published.
* ``stale``     -- inputs changed after it was computed; it is pending
                   recalculation and must not be published.

Because staleness is derived rather than latched, supplementing readings,
correcting or deleting a cleaning record all mark every affected old report as
``stale`` immediately, with no invalidation hook that could be missed.  The
publish endpoint re-checks the fingerprint, so only results based on the
current data can be issued.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

from . import domain
from .db import transaction
from .errors import ConflictError, NotFoundError

STALE = "stale"
DRAFT = "draft"
PUBLISHED = "published"


# ---------------------------------------------------------------------------
# Input fingerprint
# ---------------------------------------------------------------------------


def input_fingerprint(conn, trial_id: str) -> str:
    """Hash every input the report depends on.

    Covers the trial definition and candidate capacities, every reading of a
    string the trial uses on either comparison day, and every cleaning record
    of such a string whose date lies inside the comparison window (both
    endpoint days and days between).
    """
    trial = domain.get_trial(conn, trial_id)
    strings = sorted({trial["test_string_id"], *(c["string_id"] for c in trial["candidates"])})
    marks = ",".join("?" * len(strings))
    readings = conn.execute(
        f"""SELECT string_id, reading_date, quarter_index, energy_kwh FROM readings
            WHERE string_id IN ({marks}) AND reading_date IN (?, ?)
            ORDER BY string_id, reading_date, quarter_index""",
        (*strings, trial["before_date"], trial["after_date"]),
    ).fetchall()
    cleanings = conn.execute(
        f"""SELECT string_id, cleaned_date FROM cleanings
            WHERE string_id IN ({marks}) AND cleaned_date BETWEEN ? AND ?
            ORDER BY string_id, cleaned_date""",
        (*strings, trial["before_date"], trial["after_date"]),
    ).fetchall()
    canonical = {
        "trial": {k: trial[k] for k in (
            "trial_id",
            "test_string_id",
            "test_rated_kw",
            "before_date",
            "after_date",
            "group_size",
            "min_pairs",
        )},
        "candidates": [
            {"string_id": c["string_id"], "rated_kw": c["rated_kw"]} for c in trial["candidates"]
        ],
        "readings": [
            [r["string_id"], r["reading_date"], r["quarter_index"], r["energy_kwh"]]
            for r in readings
        ],
        "cleanings": [[c["string_id"], c["cleaned_date"]] for c in cleanings],
    }
    blob = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(blob).hexdigest()


def _trials_using_string(conn, string_id: str, cleaned_date: str) -> list[str]:
    rows = conn.execute(
        """SELECT DISTINCT t.trial_id FROM trials t
           WHERE (t.test_string_id = ?
                  OR EXISTS (SELECT 1 FROM candidates c
                             WHERE c.trial_id = t.trial_id AND c.string_id = ?))
             AND ? BETWEEN t.before_date AND t.after_date
           ORDER BY t.trial_id""",
        (string_id, string_id, cleaned_date),
    ).fetchall()
    return [r["trial_id"] for r in rows]


def _stamp_invalidations(conn, trial_ids: list[str]) -> None:
    """Persist 'pending recalculation' on reports whose inputs just changed.

    The reported status is still derived from the fingerprint on read, so this
    stamp is an audit trail rather than the source of truth.
    """
    for tid in trial_ids:
        fingerprint = input_fingerprint(conn, tid)
        conn.execute(
            """UPDATE reports
               SET invalidated_at = strftime('%Y-%m-%dT%H:%M:%SZ','now')
               WHERE trial_id = ? AND inputs_fingerprint != ? AND invalidated_at IS NULL""",
            (tid, fingerprint),
        )


# ---------------------------------------------------------------------------
# Use cases
# ---------------------------------------------------------------------------


def create_trial(payload: dict[str, Any]) -> dict[str, Any]:
    with transaction() as conn:
        return domain.create_trial(conn, payload)


def get_trial(trial_id: str) -> dict[str, Any]:
    with transaction() as conn:
        try:
            return domain.get_trial(conn, trial_id)
        except KeyError:
            raise NotFoundError(trial_id)


def submit_readings(
    trial_id: str, string_id: str, readings: list[dict[str, Any]]
) -> dict[str, Any]:
    with transaction() as conn:
        try:
            result = domain.submit_readings(
                conn, trial_id=trial_id, string_id=string_id, readings=readings
            )
        except KeyError:
            raise NotFoundError(trial_id)
        # Readings are shared per physical string, so the change can affect any
        # trial that uses this string on the reported days (the domain layer
        # already validated every reading_date).
        days = result["given_days"]
        affected: set[str] = set()
        for day in days:
            affected |= set(_trials_using_string(conn, result["string_id"], day))
        _stamp_invalidations(conn, sorted(affected))
        return {k: v for k, v in result.items() if k != "given_days"}


def register_cleaning(string_id: str, cleaned_date: str) -> dict[str, Any]:
    with transaction() as conn:
        result = domain.register_cleaning(conn, string_id=string_id, cleaned_date=cleaned_date)
        affected = _trials_using_string(conn, result["string_id"], result["cleaned_date"])
        if not result["already_recorded"]:
            _stamp_invalidations(conn, affected)
        return {**result, "affected_trials": affected}


def delete_cleaning(cleaning_id: int) -> dict[str, Any]:
    with transaction() as conn:
        try:
            result = domain.delete_cleaning(conn, cleaning_id)
        except KeyError:
            raise NotFoundError(cleaning_id)
        affected = _trials_using_string(conn, result["string_id"], result["cleaned_date"])
        _stamp_invalidations(conn, affected)
        return {**result, "affected_trials": affected}


def update_cleaning(
    cleaning_id: int, *, string_id: str | None, cleaned_date: str | None
) -> dict[str, Any]:
    with transaction() as conn:
        try:
            result = domain.update_cleaning(
                conn, cleaning_id, string_id=string_id, cleaned_date=cleaned_date
            )
        except KeyError:
            raise NotFoundError(cleaning_id)
        affected = set(
            _trials_using_string(conn, result["string_id"], result["cleaned_date"])
        ) | set(
            _trials_using_string(
                conn, result["previous"]["string_id"], result["previous"]["cleaned_date"]
            )
        )
        _stamp_invalidations(conn, sorted(affected))
        return {**result, "affected_trials": sorted(affected)}


# ---------------------------------------------------------------------------
# Reports
# ---------------------------------------------------------------------------


def _report_view(row, current_fingerprint: str) -> dict[str, Any]:
    current = row["inputs_fingerprint"] == current_fingerprint
    if not current:
        status = STALE
    elif row["published_at"] is not None:
        status = PUBLISHED
    else:
        status = DRAFT
    return {
        "report_id": row["report_id"],
        "trial_id": row["trial_id"],
        "status": status,
        "stale": not current,
        "based_on_current_inputs": current,
        "requires_recomputation": not current,
        "next_action": "recompute" if not current else ("none" if row["published_at"] else "publish"),
        "inputs_fingerprint": row["inputs_fingerprint"],
        "created_at": row["created_at"],
        "published_at": row["published_at"],
        "invalidated_at": row["invalidated_at"],
        "payload": json.loads(row["payload"]),
    }


def _summary(view: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in view.items() if k != "payload"}


def create_report(trial_id: str) -> dict[str, Any]:
    with transaction() as conn:
        try:
            payload = domain.evaluate(conn, trial_id)
        except KeyError:
            raise NotFoundError(trial_id)
        fingerprint = input_fingerprint(conn, trial_id)
        report_id = uuid.uuid4().hex
        conn.execute(
            """INSERT INTO reports (report_id, trial_id, inputs_fingerprint, payload)
               VALUES (?, ?, ?, ?)""",
            (report_id, trial_id, fingerprint, json.dumps(payload, ensure_ascii=False)),
        )
        row = conn.execute("SELECT * FROM reports WHERE report_id = ?", (report_id,)).fetchone()
        return _report_view(row, fingerprint)


def get_report(report_id: str) -> dict[str, Any]:
    with transaction() as conn:
        row = conn.execute("SELECT * FROM reports WHERE report_id = ?", (report_id,)).fetchone()
        if row is None:
            raise NotFoundError(report_id)
        return _report_view(row, input_fingerprint(conn, row["trial_id"]))


def list_reports(trial_id: str) -> list[dict[str, Any]]:
    with transaction() as conn:
        if not conn.execute("SELECT 1 FROM trials WHERE trial_id = ?", (trial_id,)).fetchone():
            raise NotFoundError(trial_id)
        fingerprint = input_fingerprint(conn, trial_id)
        rows = conn.execute(
            "SELECT * FROM reports WHERE trial_id = ? ORDER BY created_at, rowid", (trial_id,)
        ).fetchall()
        return [_summary(_report_view(r, fingerprint)) for r in rows]


def publish_report(report_id: str) -> dict[str, Any]:
    """Publish only a report computed from the current inputs.

    A report whose fingerprint differs from the current data is pending
    recalculation and is rejected with HTTP 409 (and stamped invalidated).
    Staleness is not a one-way latch: if the data is later restored to exactly
    the inputs the report used, it is again based on current data and may be
    published.
    """
    with transaction() as conn:
        row = conn.execute("SELECT * FROM reports WHERE report_id = ?", (report_id,)).fetchone()
        if row is None:
            raise NotFoundError(report_id)
        current = input_fingerprint(conn, row["trial_id"])
        if current != row["inputs_fingerprint"]:
            conn.execute(
                """UPDATE reports
                   SET invalidated_at = strftime('%Y-%m-%dT%H:%M:%SZ','now')
                   WHERE report_id = ? AND invalidated_at IS NULL""",
                (report_id,),
            )
            raise ConflictError(
                "report is stale: inputs changed after it was computed; recompute it"
            )
        conn.execute(
            """UPDATE reports
               SET published_at = COALESCE(published_at, strftime('%Y-%m-%dT%H:%M:%SZ','now')),
                   invalidated_at = NULL
               WHERE report_id = ?""",
            (report_id,),
        )
        fresh = conn.execute("SELECT * FROM reports WHERE report_id = ?", (report_id,)).fetchone()
        return _report_view(fresh, current)


# ---------------------------------------------------------------------------
# Demo seeding
# ---------------------------------------------------------------------------

DEMO_TRIAL_ID = "demo-2026-06-01"


def seed_demo() -> dict[str, Any]:
    """Create a deterministic, self-consistent demo trial (idempotent).

    Before day 2026-06-01, after day 2026-06-03 (06-02 strictly between),
    group_size 2, min_pairs 3.

    * Five candidates C1..C5 rated 100/120/80/100/100 kW.
    * C4 was cleaned on 06-01 (before day) and C5 on 06-02 (strictly between),
      so both are ineligible; eligible = C1, C2, C3.
    * Quarters 40..45 hold all readings.
    * The test string's gain ramps 6%..11% across quarters; controls gain
      1%/2%/3%.  Before-day energy differs per string and quarter, so the
      extreme quarter of each bound is unambiguous.
    """
    trial_id = DEMO_TRIAL_ID
    with transaction() as conn:
        if conn.execute("SELECT 1 FROM trials WHERE trial_id = ?", (trial_id,)).fetchone():
            return {"trial_id": trial_id, "created": False}
        domain.create_trial(
            conn,
            {
                "trial_id": trial_id,
                "test_string_id": "T1",
                "test_rated_kw": 100.0,
                "before_date": "2026-06-01",
                "after_date": "2026-06-03",
                "group_size": 2,
                "min_pairs": 3,
                "candidates": [
                    {"string_id": "C1", "rated_kw": 100.0},
                    {"string_id": "C2", "rated_kw": 120.0},
                    {"string_id": "C3", "rated_kw": 80.0},
                    {"string_id": "C4", "rated_kw": 100.0},
                    {"string_id": "C5", "rated_kw": 100.0},
                ],
            },
        )
        quarters = [40, 41, 42, 43, 44, 45]
        before_kwh = {
            "T1": [10.0, 10.5, 11.0, 10.0, 9.5, 9.0],
            "C1": [10.0, 10.2, 10.4, 10.1, 9.8, 9.6],
            "C2": [12.0, 12.2, 12.4, 12.1, 11.8, 11.6],
            "C3": [8.0, 8.1, 8.2, 8.0, 7.9, 7.8],
            "C4": [10.0] * 6,
            "C5": [10.0] * 6,
        }
        test_gain = [0.06, 0.07, 0.08, 0.09, 0.10, 0.11]
        control_gain = {"C1": 0.01, "C2": 0.02, "C3": 0.03, "C4": 0.0, "C5": 0.0}
        rows = []
        for sid, values in before_kwh.items():
            for idx, qi in enumerate(quarters):
                gain = test_gain[idx] if sid == "T1" else control_gain[sid]
                rows.append((sid, "2026-06-01", qi, values[idx]))
                rows.append((sid, "2026-06-03", qi, round(values[idx] * (1 + gain), 6)))
        conn.executemany(
            """INSERT INTO readings (string_id, reading_date, quarter_index, energy_kwh)
               VALUES (?, ?, ?, ?)""",
            rows,
        )
        conn.executemany(
            "INSERT INTO cleanings (string_id, cleaned_date) VALUES (?, ?)",
            [("C4", "2026-06-01"), ("C5", "2026-06-02")],
        )
        return {"trial_id": trial_id, "created": True}
