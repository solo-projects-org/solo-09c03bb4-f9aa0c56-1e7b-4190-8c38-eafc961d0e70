#!/usr/bin/env bash
# End-to-end walkthrough against a running API (http://localhost:8000 by default).
# Usage: BASE_URL=http://localhost:8000 ./examples/walkthrough.sh
#
# Re-runnable: string and trial identifiers get a per-run suffix.  Readings and
# cleaning records are keyed by physical string id, so fresh ids keep each run
# independent on a shared database.
set -euo pipefail

BASE="${BASE_URL:-http://localhost:8000}"
SUFFIX="$(date -u +%H%M%S)-$RANDOM"
TRIAL="tower-A-$SUFFIX"
T="T1-$SUFFIX"
C1="C1-$SUFFIX"; C2="C2-$SUFFIX"; C3="C3-$SUFFIX"; C4="C4-$SUFFIX"

say() { printf '\n=== %s ===\n' "$1"; }
post() { curl -fsS -X POST "$BASE$1" -H 'Content-Type: application/json' -d "$2"; echo; }
get() { curl -fsS "$BASE$1"; echo; }
jqpy() { python3 -c 'import json,sys; d=json.load(sys.stdin); print(json.dumps(d, ensure_ascii=False, indent=2))'; }

say "1. Register trial $TRIAL (test $T, four controls, group of 2, min 3 pairs)"
post /trials '{
  "trial_id": "'"$TRIAL"'",
  "test_string_id": "'"$T"'",
  "test_rated_kw": 100.0,
  "before_date": "2026-06-01",
  "after_date": "2026-06-03",
  "group_size": 2,
  "min_pairs": 3,
  "candidates": [
    {"string_id": "'"$C1"'", "rated_kw": 100.0},
    {"string_id": "'"$C2"'", "rated_kw": 120.0},
    {"string_id": "'"$C3"'", "rated_kw": 80.0},
    {"string_id": "'"$C4"'", "rated_kw": 100.0}
  ]
}' >/dev/null

say "2. Report before any readings (diagnoses the gap)"
post "/trials/$TRIAL/reports" '' \
  | python3 -c 'import json,sys; p=json.load(sys.stdin)["payload"]; print(json.dumps({k:p[k] for k in ("comparable","reason","reason_detail","test_string_data")}, ensure_ascii=False, indent=2))'

say "3. Submit quarter-hour energy for both days (quarters 40-42 shown)"
submit() {  # submit <string_id> <before_kwh_list> <after_kwh_list>
  local sid="$1" before="$2" after="$3" body="" i=0
  local -a quarters=(40 41 42)
  for i in 0 1 2; do
    local b a
    b=$(echo "$before" | cut -d, -f$((i + 1)))
    a=$(echo "$after" | cut -d, -f$((i + 1)))
    body+="{\"reading_date\":\"2026-06-01\",\"quarter_index\":${quarters[$i]},\"energy_kwh\":$b},"
    body+="{\"reading_date\":\"2026-06-03\",\"quarter_index\":${quarters[$i]},\"energy_kwh\":$a},"
  done
  post "/trials/$TRIAL/readings" "{\"string_id\":\"$sid\",\"readings\":[${body%,}]}" >/dev/null
  echo "submitted $sid"
}
submit "$T"  "10.0,10.4,10.8" "10.6,11.02,11.45"
submit "$C1" "10.0,10.2,10.4" "10.1,10.3,10.5"
submit "$C2" "12.0,12.2,12.4" "12.24,12.44,12.65"
submit "$C3" "8.0,8.1,8.2"    "8.24,8.34,8.45"
submit "$C4" "10.0,10.0,10.0" "10.0,10.0,10.0"

say "4. Record that $C4 was cleaned on 2026-06-02 (strictly between the days)"
post /cleanings '{"string_id":"'"$C4"'","cleaned_date":"2026-06-02"}'

say "5. Compute a report"
REPORT=$(curl -fsS -X POST "$BASE/trials/$TRIAL/reports")
echo "$REPORT" | python3 -c 'import json,sys; p=json.load(sys.stdin)["payload"]; print(json.dumps({k:p[k] for k in ("eligible_comparison_strings","excluded_comparison_strings","compared_group_count","gain_lower_bound_per_kw","gain_upper_bound_per_kw","all_groups_positive_gain","conclusion")}, ensure_ascii=False, indent=2))'
echo "$REPORT" | python3 -c 'import json,sys; p=json.load(sys.stdin)["payload"]; print(json.dumps({"lower_bound":p["lower_bound"]["extreme_quarter"],"upper_bound":p["upper_bound"]["extreme_quarter"]}, ensure_ascii=False))'
REPORT_ID=$(echo "$REPORT" | python3 -c 'import json,sys; print(json.load(sys.stdin)["report_id"])')

say "6. Publish it"
post "/reports/$REPORT_ID/publish" '' | python3 -c 'import json,sys; r=json.load(sys.stdin); print({k:r[k] for k in ("report_id","status","published_at")})'

say "7. Supplement a reading -> the old report becomes stale"
post "/trials/$TRIAL/readings" '{"string_id":"'"$C1"'","readings":[{"reading_date":"2026-06-01","quarter_index":43,"energy_kwh":9.9}]}' >/dev/null
get "/reports/$REPORT_ID" | python3 -c 'import json,sys; r=json.load(sys.stdin); print({k:r[k] for k in ("status","stale","based_on_current_inputs","published_at")})'

say "8. Publishing the stale report is refused (expect HTTP 409)"
curl -s -o /tmp/publish_body -w 'HTTP %{http_code}\n' -X POST "$BASE/reports/$REPORT_ID/publish"; cat /tmp/publish_body; echo

say "9. Recompute and publish the refreshed report"
NEW_ID=$(curl -fsS -X POST "$BASE/trials/$TRIAL/reports" | python3 -c 'import json,sys; print(json.load(sys.stdin)["report_id"])')
post "/reports/$NEW_ID/publish" '' | python3 -c 'import json,sys; r=json.load(sys.stdin); print({k:r[k] for k in ("report_id","status","published_at")})'

say "10. List report history (stale + published)"
get "/trials/$TRIAL/reports" | python3 -c 'import json,sys; [print(r["report_id"][:8], r["status"]) for r in json.load(sys.stdin)]'
