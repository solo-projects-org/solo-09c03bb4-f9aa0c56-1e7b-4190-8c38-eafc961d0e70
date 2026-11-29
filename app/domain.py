"""Domain logic: validation, registration helpers and the gain calculation.

Conventions
-----------
* Every date is a UTC calendar day; a day has 96 quarter-hour slots indexed
  0..95, where 0 is 00:00-00:15 UTC.  A slot is ``(reading_date, quarter_index)``.
* A *pair* (配对刻钟) is a quarter index q for which the test string and
  **every** string of the comparison group have an energy reading on both the
  before day and the after day.  Pairing is per quarter; neighbouring quarters
  need not be present.
* A comparison group is one fixed set of strings used for both days.  Its size
  is set when the trial is created.  A candidate is eligible only if it has no
  cleaning record on the before day, the after day, or any day in between.
* Each string's paired-quarter energies are normalised by its rated capacity
  (kWh/kW).  For both days the mean normalised energy over the paired quarters
  is taken, and the string's effect is ``mean_after - mean_before``.
* The group's effect is the arithmetic mean of its members' effects.  The
  reported *gain* is the test string's effect minus the group's effect.
* Only groups whose pair count reaches ``min_pairs`` are compared.
* Reports are a pure function of the registered data; the report row records a
  fingerprint of the inputs it was computed from.
"""

from __future__ import annotations

import datetime as dt
import itertools
import math
from typing import Any, Iterable

from .errors import ConflictError, DomainError

MAX_CANDIDATES = 12
SLOTS_PER_DAY = 96
# C(12, 6) = 924, so this cap never binds for the allowed input space; it is a
# guard against future changes to MAX_CANDIDATES.
MAX_ENUMERATED_GROUPS = 20_000
OUTPUT_DP = 9


def rounded(value: float) -> float:
    """Stable report precision; normalises -0.0 to 0.0."""
    out = round(float(value), OUTPUT_DP)
    return 0.0 if out == 0 else out


def parse_day(value: Any, field: str) -> dt.date:
    if not isinstance(value, str):
        raise DomainError(f"{field} must be an ISO date string (YYYY-MM-DD)")
    try:
        parsed = dt.date.fromisoformat(value)
    except ValueError as exc:
        raise DomainError(f"{field} must be an ISO date (YYYY-MM-DD), got {value!r}") from exc
    if parsed.isoformat() != value:
        raise DomainError(f"{field} must be a zero-padded ISO date, got {value!r}")
    return parsed


def float_or_error(value: Any, field: str, *, minimum: float = 0.0, strict: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise DomainError(f"{field} must be a finite number")
    if strict and value <= minimum:
        raise DomainError(f"{field} must be greater than {minimum}")
    if not strict and value < minimum:
        raise DomainError(f"{field} must be >= {minimum}")
    return float(value)


def int_in_range(value: Any, field: str, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise DomainError(f"{field} must be an integer")
    if not lo <= value <= hi:
        raise DomainError(f"{field} must be in [{lo}, {hi}]")
    return value


# ---------------------------------------------------------------------------
# Trial creation
# ---------------------------------------------------------------------------


def create_trial(conn, payload: dict[str, Any]) -> dict[str, Any]:
    trial_id = str(payload.get("trial_id", "")).strip()
    test_id = str(payload.get("test_string_id", "")).strip()
    if not trial_id:
        raise DomainError("trial_id must be non-empty")
    if not test_id:
        raise DomainError("test_string_id must be non-empty")
    before = parse_day(payload.get("before_date"), "before_date")
    after = parse_day(payload.get("after_date"), "after_date")
    if before >= after:
        raise DomainError("before_date must be strictly earlier than after_date")
    test_cap = float_or_error(payload.get("test_rated_kw"), "test_rated_kw", strict=True)
    group_size = int_in_range(payload.get("group_size"), "group_size", 1, MAX_CANDIDATES)
    min_pairs = int_in_range(payload.get("min_pairs"), "min_pairs", 1, SLOTS_PER_DAY)

    raw_candidates = payload.get("candidates")
    if not isinstance(raw_candidates, list) or not raw_candidates:
        raise DomainError("candidates must be a non-empty list")
    if len(raw_candidates) > MAX_CANDIDATES:
        raise DomainError(
            f"at most {MAX_CANDIDATES} candidate comparison strings are allowed, "
            f"got {len(raw_candidates)}"
        )
    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()
    for cand in raw_candidates:
        if not isinstance(cand, dict):
            raise DomainError("each candidate must be an object")
        sid = str(cand.get("string_id", "")).strip()
        if not sid:
            raise DomainError("candidate string_id must be non-empty")
        if sid == test_id:
            raise DomainError("the test string cannot also be a candidate comparison string")
        if sid in seen:
            raise DomainError(f"duplicate candidate string_id {sid!r}")
        seen.add(sid)
        candidates.append(
            {
                "string_id": sid,
                "rated_kw": float_or_error(cand.get("rated_kw"), f"rated_kw of {sid}", strict=True),
            }
        )
    if group_size > len(candidates):
        raise DomainError(
            f"group_size {group_size} exceeds the {len(candidates)} registered candidates"
        )
    if math.comb(len(candidates), group_size) > MAX_ENUMERATED_GROUPS:
        raise DomainError("too many comparison groups to enumerate; reduce group_size")

    if conn.execute("SELECT 1 FROM trials WHERE trial_id = ?", (trial_id,)).fetchone():
        raise ConflictError(f"trial_id {trial_id!r} already exists")

    conn.execute(
        """INSERT INTO trials (trial_id, test_string_id, test_rated_kw, before_date,
                               after_date, group_size, min_pairs)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (trial_id, test_id, test_cap, before.isoformat(), after.isoformat(), group_size, min_pairs),
    )
    conn.executemany(
        "INSERT INTO candidates (trial_id, string_id, rated_kw) VALUES (?, ?, ?)",
        [(trial_id, c["string_id"], c["rated_kw"]) for c in candidates],
    )
    return get_trial(conn, trial_id)


def get_trial(conn, trial_id: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM trials WHERE trial_id = ?", (trial_id,)).fetchone()
    if row is None:
        raise KeyError(trial_id)
    cands = conn.execute(
        "SELECT string_id, rated_kw FROM candidates WHERE trial_id = ? ORDER BY string_id",
        (trial_id,),
    ).fetchall()
    return {
        "trial_id": row["trial_id"],
        "test_string_id": row["test_string_id"],
        "test_rated_kw": row["test_rated_kw"],
        "before_date": row["before_date"],
        "after_date": row["after_date"],
        "group_size": row["group_size"],
        "min_pairs": row["min_pairs"],
        "candidates": [{"string_id": r["string_id"], "rated_kw": r["rated_kw"]} for r in cands],
    }


# ---------------------------------------------------------------------------
# Readings and cleanings
# ---------------------------------------------------------------------------


def submit_readings(
    conn, *, trial_id: str, string_id: str, readings: list[dict[str, Any]]
) -> dict[str, Any]:
    trial = conn.execute(
        "SELECT test_string_id, before_date, after_date FROM trials WHERE trial_id = ?",
        (trial_id,),
    ).fetchone()
    if trial is None:
        raise KeyError(trial_id)
    string_id = str(string_id).strip()
    if not string_id:
        raise DomainError("string_id must be non-empty")
    is_candidate = conn.execute(
        "SELECT 1 FROM candidates WHERE trial_id = ? AND string_id = ?", (trial_id, string_id)
    ).fetchone()
    if not is_candidate and string_id != trial["test_string_id"]:
        raise DomainError(
            f"string {string_id!r} is neither the test string nor a registered candidate "
            f"of trial {trial_id!r}"
        )
    if not isinstance(readings, list) or not readings:
        raise DomainError("readings must be a non-empty list")

    allowed = {trial["before_date"], trial["after_date"]}
    prepared: list[tuple] = []
    seen: set[tuple[str, int]] = set()
    for item in readings:
        if not isinstance(item, dict):
            raise DomainError("each reading must be an object")
        day = parse_day(item.get("reading_date"), "reading_date").isoformat()
        if day not in allowed:
            raise DomainError(
                f"reading_date {day} is neither before_date ({trial['before_date']}) nor "
                f"after_date ({trial['after_date']}) of trial {trial_id!r}"
            )
        qi = int_in_range(item.get("quarter_index"), "quarter_index", 0, SLOTS_PER_DAY - 1)
        kwh = float_or_error(item.get("energy_kwh"), "energy_kwh")
        key = (day, qi)
        if key in seen:
            raise DomainError(f"duplicate quarter {qi} for {day} in the same request")
        seen.add(key)
        prepared.append((string_id, day, qi, kwh))

    inserted = updated = 0
    for params in prepared:
        exists = conn.execute(
            """SELECT 1 FROM readings
               WHERE string_id = ? AND reading_date = ? AND quarter_index = ?""",
            params[:3],
        ).fetchone()
        conn.execute(
            """INSERT INTO readings (string_id, reading_date, quarter_index, energy_kwh)
               VALUES (?, ?, ?, ?)
               ON CONFLICT (string_id, reading_date, quarter_index)
               DO UPDATE SET energy_kwh = excluded.energy_kwh,
                             reported_at = strftime('%Y-%m-%dT%H:%M:%SZ','now')""",
            params,
        )
        if exists:
            updated += 1
        else:
            inserted += 1

    return {
        "trial_id": trial_id,
        "string_id": string_id,
        "inserted": inserted,
        "updated": updated,
        "given_days": sorted({day for day, _ in seen}),
    }


def register_cleaning(conn, *, string_id: str, cleaned_date: str) -> dict[str, Any]:
    sid = str(string_id).strip()
    if not sid:
        raise DomainError("string_id must be non-empty")
    day = parse_day(cleaned_date, "cleaned_date").isoformat()
    row = conn.execute(
        "SELECT cleaning_id, created_at FROM cleanings WHERE string_id = ? AND cleaned_date = ?",
        (sid, day),
    ).fetchone()
    if row:
        return {
            "cleaning_id": row["cleaning_id"],
            "string_id": sid,
            "cleaned_date": day,
            "created_at": row["created_at"],
            "already_recorded": True,
        }
    cur = conn.execute(
        "INSERT INTO cleanings (string_id, cleaned_date) VALUES (?, ?)", (sid, day)
    )
    return {
        "cleaning_id": cur.lastrowid,
        "string_id": sid,
        "cleaned_date": day,
        "already_recorded": False,
    }


def delete_cleaning(conn, cleaning_id: int) -> dict[str, Any]:
    row = conn.execute(
        "SELECT string_id, cleaned_date FROM cleanings WHERE cleaning_id = ?", (cleaning_id,)
    ).fetchone()
    if row is None:
        raise KeyError(cleaning_id)
    conn.execute("DELETE FROM cleanings WHERE cleaning_id = ?", (cleaning_id,))
    return {
        "cleaning_id": cleaning_id,
        "string_id": row["string_id"],
        "cleaned_date": row["cleaned_date"],
    }


def update_cleaning(
    conn, cleaning_id: int, *, string_id: str | None, cleaned_date: str | None
) -> dict[str, Any]:
    """Correct an existing record (date and/or string).

    Returns both the previous and the new value so the caller can invalidate
    every trial that either version affects.
    """
    row = conn.execute(
        "SELECT string_id, cleaned_date FROM cleanings WHERE cleaning_id = ?", (cleaning_id,)
    ).fetchone()
    if row is None:
        raise KeyError(cleaning_id)
    new_string = str(string_id).strip() if string_id is not None else row["string_id"]
    if not new_string:
        raise DomainError("string_id must be non-empty")
    new_date = (
        parse_day(cleaned_date, "cleaned_date").isoformat()
        if cleaned_date is not None
        else row["cleaned_date"]
    )
    clash = conn.execute(
        """SELECT 1 FROM cleanings
           WHERE string_id = ? AND cleaned_date = ? AND cleaning_id != ?""",
        (new_string, new_date, cleaning_id),
    ).fetchone()
    if clash:
        raise ConflictError(
            f"a cleaning record for {new_string!r} on {new_date} already exists"
        )
    conn.execute(
        "UPDATE cleanings SET string_id = ?, cleaned_date = ? WHERE cleaning_id = ?",
        (new_string, new_date, cleaning_id),
    )
    return {
        "cleaning_id": cleaning_id,
        "string_id": new_string,
        "cleaned_date": new_date,
        "previous": {"string_id": row["string_id"], "cleaned_date": row["cleaned_date"]},
    }


# ---------------------------------------------------------------------------
# Data access used by the calculation
# ---------------------------------------------------------------------------


def cleaned_dates_in_window(
    conn, string_ids: Iterable[str], before_s: str, after_s: str
) -> dict[str, list[str]]:
    ids = sorted(set(string_ids))
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    rows = conn.execute(
        f"""SELECT string_id, cleaned_date FROM cleanings
            WHERE string_id IN ({marks}) AND cleaned_date BETWEEN ? AND ?
            ORDER BY string_id, cleaned_date""",
        (*ids, before_s, after_s),
    ).fetchall()
    out: dict[str, list[str]] = {}
    for r in rows:
        out.setdefault(r["string_id"], []).append(r["cleaned_date"])
    return out


def load_readings(
    conn, string_ids: Iterable[str], days: Iterable[str]
) -> dict[tuple[str, str], dict[int, float]]:
    ids = sorted(set(string_ids))
    days = sorted(set(days))
    if not ids or not days:
        return {}
    imarks = ",".join("?" * len(ids))
    dmarks = ",".join("?" * len(days))
    rows = conn.execute(
        f"""SELECT string_id, reading_date, quarter_index, energy_kwh FROM readings
            WHERE string_id IN ({imarks}) AND reading_date IN ({dmarks})""",
        (*ids, *days),
    ).fetchall()
    out: dict[tuple[str, str], dict[int, float]] = {}
    for r in rows:
        out.setdefault((r["string_id"], r["reading_date"]), {})[r["quarter_index"]] = float(
            r["energy_kwh"]
        )
    return out


# ---------------------------------------------------------------------------
# Calculation
# ---------------------------------------------------------------------------


def _quarter_point(quarter: int, values: dict[int, float]) -> dict[str, Any]:
    return {"quarter_index": quarter, "delta_per_kw": rounded(values[quarter])}


def evaluate(conn, trial_id: str) -> dict[str, Any]:
    """Compute the report payload for the trial's current registered data."""
    t = get_trial(conn, trial_id)
    before_s, after_s = t["before_date"], t["after_date"]
    gsize, min_pairs = t["group_size"], t["min_pairs"]
    rated = {c["string_id"]: c["rated_kw"] for c in t["candidates"]}
    test_id = t["test_string_id"]
    test_cap = t["test_rated_kw"]

    dirty = cleaned_dates_in_window(conn, rated, before_s, after_s)
    eligible = [s for s in sorted(rated) if s not in dirty]
    excluded = sorted(dirty)
    readings = load_readings(conn, [test_id, *eligible], [before_s, after_s])

    def slots(sid: str, day: str) -> set[int]:
        return set(readings.get((sid, day), {}))

    test_paired = slots(test_id, before_s) & slots(test_id, after_s)

    def test_counts() -> dict[str, int]:
        return {
            "before_day_quarters": len(slots(test_id, before_s)),
            "after_day_quarters": len(slots(test_id, after_s)),
            "paired_both_days": len(test_paired),
        }

    base = {
        "trial_id": trial_id,
        "test_string_id": test_id,
        "before_date": before_s,
        "after_date": after_s,
        "group_size": gsize,
        "min_pairs": min_pairs,
        "eligible_comparison_strings": eligible,
        "excluded_comparison_strings": excluded,
        "excluded_details": [
            {"string_id": s, "cleaning_dates_in_window": dirty[s]} for s in excluded
        ],
        "excluded_reason": (
            f"has a cleaning record on a day inside {before_s}..{after_s} (inclusive)"
            if excluded
            else None
        ),
    }

    if len(eligible) < gsize:
        return {
            **base,
            "comparable": False,
            "reason": "insufficient_comparison_strings",
            "reason_detail": (
                f"{len(eligible)} eligible comparison string(s) after excluding {len(excluded)} "
                f"with a cleaning record inside the window; a group of {gsize} is required"
            ),
            "test_string_data": test_counts(),
            "groups": [],
        }

    def group_metrics(group: tuple[str, ...]) -> tuple[dict[str, Any], dict[str, Any] | None]:
        pair_slots = set(test_paired)
        for sid in group:
            pair_slots &= slots(sid, before_s) & slots(sid, after_s)
        n = len(pair_slots)
        detail: dict[str, Any] = {
            "group": list(group),
            "pair_count": n,
            "meets_min_pairs": n >= min_pairs,
        }
        if n < min_pairs:
            return detail, None

        def slot_delta(sid: str, cap: float) -> dict[int, float]:
            b, a = readings[(sid, before_s)], readings[(sid, after_s)]
            return {q: (a[q] - b[q]) / cap for q in pair_slots}

        test_slot = slot_delta(test_id, test_cap)
        comp_slot = {sid: slot_delta(sid, rated[sid]) for sid in group}
        test_effect = math.fsum(test_slot.values()) / n
        comp_effects = {sid: math.fsum(v.values()) / n for sid, v in comp_slot.items()}
        comp_effect = math.fsum(comp_effects.values()) / len(group)
        gain = test_effect - comp_effect

        # Per-quarter gain, used to point at the extreme quarter of each bound.
        comp_slot_mean = {
            q: math.fsum(comp_slot[sid][q] for sid in group) / len(group) for q in pair_slots
        }
        slot_gain = {q: test_slot[q] - comp_slot_mean[q] for q in pair_slots}

        detail.update(
            {
                "paired_quarters": sorted(pair_slots),
                "test_effect_per_kw": rounded(test_effect),
                "comparison_mean_effect_per_kw": rounded(comp_effect),
                "comparison_effects_per_kw": {
                    sid: rounded(v) for sid, v in comp_effects.items()
                },
                "gain_per_kw": rounded(gain),
                "test_min_quarter": _quarter_point(
                    min(sorted(test_slot), key=lambda q: test_slot[q]), test_slot
                ),
                "test_max_quarter": _quarter_point(
                    max(sorted(test_slot), key=lambda q: test_slot[q]), test_slot
                ),
            }
        )
        aux = {
            "pair_slots": sorted(pair_slots),
            "test_slot": test_slot,
            "comp_slot_mean": comp_slot_mean,
            "slot_gain": slot_gain,
            "gain_unrounded": gain,
        }
        return detail, aux

    evaluated = [group_metrics(g) for g in itertools.combinations(eligible, gsize)]
    results = [d for d, _ in evaluated]
    comparable = [(d, a) for d, a in evaluated if d["meets_min_pairs"]]

    if not comparable:
        best = max((d["pair_count"] for d in results), default=0)
        return {
            **base,
            "comparable": False,
            "reason": "insufficient_paired_quarters",
            "reason_detail": (
                f"{len(results)} candidate group(s) evaluated; the best reached {best} paired "
                f"quarter(s), below the minimum of {min_pairs}"
            ),
            "test_string_data": test_counts(),
            "best_pair_count": best,
            "groups": results,
        }

    lo_d, lo_a = min(comparable, key=lambda da: (da[1]["gain_unrounded"], da[0]["group"]))
    hi_d, hi_a = max(comparable, key=lambda da: (da[1]["gain_unrounded"], da[0]["group"]))
    non_positive = [
        {"group": d["group"], "gain_per_kw": d["gain_per_kw"]}
        for d, a in comparable
        if a["gain_unrounded"] <= 0
    ]
    all_positive = not non_positive
    estimated = len(comparable)
    every_estimated = len(results) == estimated
    # "Every group has a positive gain" only holds when all candidate groups
    # reached the pair threshold (so every one was estimated) and every
    # comparable group is positive.  The two conditions are also reported
    # separately so the caller can see why it is false.
    all_groups_positive = every_estimated and all_positive

    if all_groups_positive:
        conclusion = (
            f"all {estimated} comparable group(s) were estimated and every one yields a "
            f"positive gain; the gain lies in [{lo_d['gain_per_kw']}, {hi_d['gain_per_kw']}] "
            f"kWh per rated kW"
        )
    elif not all_positive:
        conclusion = (
            f"{len(non_positive)} of {estimated} comparable group(s) do not yield a positive "
            f"gain, so the positive-gain conclusion depends on which control group is chosen"
        )
    else:
        conclusion = (
            f"all {estimated} comparable group(s) yield a positive gain, but "
            f"{len(results) - estimated} candidate group(s) fell below min_pairs and were not "
            f"estimated, so a positive gain is not established for every group"
        )

    def bound(detail: dict[str, Any], aux: dict[str, Any], which: str) -> dict[str, Any]:
        """Describe the group attaining a bound and the quarter that drives it.

        ``extreme_quarter`` is the paired quarter with the smallest (lower
        bound) / largest (upper bound) per-quarter gain -- test string delta
        minus the group-mean control delta.  The bound itself is the group-level
        mean over every paired quarter, not that quarter's value.
        """
        if which == "lower":
            q = min(aux["pair_slots"], key=lambda x: (aux["slot_gain"][x], x))
        else:
            q = max(aux["pair_slots"], key=lambda x: (aux["slot_gain"][x], -x))
        return {
            "group": detail["group"],
            "gain_per_kw": detail["gain_per_kw"],
            "pair_count": detail["pair_count"],
            "test_effect_per_kw": detail["test_effect_per_kw"],
            "comparison_mean_effect_per_kw": detail["comparison_mean_effect_per_kw"],
            "comparison_effects_per_kw": detail["comparison_effects_per_kw"],
            "paired_quarters": aux["pair_slots"],
            "quarter_gains": [
                {
                    "quarter_index": x,
                    "test_delta_per_kw": rounded(aux["test_slot"][x]),
                    "comparison_mean_delta_per_kw": rounded(aux["comp_slot_mean"][x]),
                    "gain_per_kw": rounded(aux["slot_gain"][x]),
                }
                for x in aux["pair_slots"]
            ],
            "extreme_quarter": {
                "quarter_index": q,
                "test_delta_per_kw": rounded(aux["test_slot"][q]),
                "comparison_mean_delta_per_kw": rounded(aux["comp_slot_mean"][q]),
                "gain_per_kw": rounded(aux["slot_gain"][q]),
            },
        }

    return {
        **base,
        "comparable": True,
        "evaluated_group_count": len(results),
        "compared_group_count": estimated,
        "groups_excluded_for_pairs": len(results) - estimated,
        "every_group_estimated": every_estimated,
        "gain_lower_bound_per_kw": lo_d["gain_per_kw"],
        "gain_upper_bound_per_kw": hi_d["gain_per_kw"],
        "lower_bound": bound(lo_d, lo_a, "lower"),
        "upper_bound": bound(hi_d, hi_a, "upper"),
        "all_comparable_groups_positive_gain": all_positive,
        "all_groups_positive_gain": all_groups_positive,
        "any_group_positive_gain": any(a["gain_unrounded"] > 0 for _, a in comparable),
        "non_positive_groups": non_positive,
        "conclusion": conclusion,
        "groups": [d for d, _ in comparable],
    }
