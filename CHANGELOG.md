# Changelog
## 0.7.0 — 2026-12-29
- Telemetry integrity: ingest preflights the whole batch before any
  write and refuses by name (TelemetryContractError; API
  POST /api/telemetry 400, CLI seed exit 3) — unknown site, non-list
  rows, missing/bool/float/negative ts, unknown fields, non-finite or
  out-of-range values (ghi 0..2000, temp -60..60, soc 0..1,
  grid/diesel >= 0). Measured on 0.6.0: 14 of 16 impossible rows
  silently stored (incl. ghi='sunny', NaN as NULL, ts=True as 1), a
  nonexistent site accepted rows, and a failed batch's prefix stayed
  dangling until the next successful ingest silently committed it.
- Exactly-once per (site, ts): identical duplicates are idempotent
  skips (re-ingest returns 0); conflicting duplicates — including
  stored NULL vs a provided value — are refused with stored data
  untouched. On 0.6.0 a corrected re-ingest returned 0 like an
  identical one and the correction was silently lost. Declared loss:
  corrections are refused until an explicit correction path exists.
- Plan jobs refuse empty/gappy telemetry by name (missing count + first
  gap ts range) instead of compressing time: on 0.6.0, 72h with
  ts 24..47 deleted planned 'done' over 48 rows as consecutive hours
  (demand 1,722.1 vs 2,583.2 kWh). Consecutive control plan identical
  to 0.6.0 (unmet 27.2). Declared loss: gappy telemetry now fails the
  plan; out-of-range sensor rows (e.g. seed temp fill -999) are
  refused at ingest. Audit: scripts/telemetry_integrity_benchmark.py,
  docs/telemetry-integrity.json, screenshot 09 (PIL rendering of real
  benchmark output). Dispatch headline unchanged (declared, not
  re-run). 33 tests.
## 0.6.0 — 2026-12-27
- CI dispatch-equity gate: `munawaba gate --baseline --candidate
  [--max-unmet-increase-pct 2] [--max-critical-increase-pct 2]
  [--max-worst-feeder-drop-pp 2] [--max-fuel-increase-pct 5]
  [--format text|json]` simulates both scenarios on the same twin, exit 1
  with named violations / 0 / 3 refusal by name; composite action.yml;
  examples/ci-gate fixtures (720h real NASA POWER Sanaa 2024): passing
  identical worst-feeder 80.0% exit 0, regressed greedy_rich_first keeps
  total unmet 4,905.9 kWh while worst-feeder falls to 68.1% (-11.88pp)
  exit 1. CI dispatch-equity-gate job runs the shipped action on the
  passing pair and asserts the regressed pair fails. Residual declared:
  policy gate over twin simulation, operator thresholds. Dispatch
  headline unchanged (declared, not re-run). 29 tests. CITATION version
  stale 0.3.0 -> 0.6.0.
## 0.5.0 — 2026-12-26
- Job-claim integrity: conditional claim (UPDATE ... WHERE status='queued')
  under a store RLock serialising the shared sqlite connection; terminal
  job states only from 'running' and never overwritten. Measured live on
  0.4.0: 10 threads draining 30 jobs claimed 32 times with thread errors;
  failed->done and done->failed overwrites both succeeded. Now 30/30
  unique claims, 0 errors, overwrites refused (return False).
- HTTP integrity: /metrics requires auth (was 200 open); 5 MB body cap
  (413, discarded without storing); malformed JSON, missing fields and
  non-numeric job ids are named 400s (were dropped connections); console
  escapes site/alert text; nosniff/DENY/no-referrer headers. Audit:
  scripts/job_integrity_benchmark.py, docs/job-integrity.json, screenshot 07.
  Dispatch headline unchanged (declared, not re-run). 27 tests.
## 0.4.0 — 2026-12-25
- Billing exactly-once: monthly billing jobs require `period` (YYYY-MM),
  preflight the full payload before any ledger write, and carry a unique
  idempotency key per (site, period, feeder) (store schema v3 migration).
  Measured on the example neighborhood: a duplicate run had charged
  21,400.96 instead of 10,700.48; a partial failure left 5 entries and the
  retry totalled 19,574.56. Now duplicates skip-and-report, partial
  payloads bill nobody. Audit: scripts/billing_idempotency_benchmark.py,
  docs/billing-idempotency.json, screenshot 06.
- Billing contract: negative/NaN/bool kWh, non-positive tier, unknown
  tariff keys, missing/extra feeder kWh refused by name
  (BillingContractError; API /api/bill 400, CLI bill exit 3). Clean bills
  unchanged; dispatch headline unchanged (declared, not re-run). 24 tests.
## 0.3.0 — 2026-12-24
- Plan-input contract: `simulate()` refuses impossible inputs by name
  (`InputContractError`) — negative/NaN GHI, negative grid, temperature
  outside [-60, 60] (a -999 fill value inflated demand 6.5x), mismatched
  or empty series, duplicate feeder ids, unknown strategy, invalid
  assets/groups. A -50 W/m2 GHI offset on real Sanaa 2024 data had raised
  unmet +24.7% / critical +31.6% silently.
- Zero vulnerability weight is neutral (1.0), never exclusion: it stranded
  5 of 15 kW allocatable in the audit scenario; now 0 wasted. Negative
  vulnerability refused.
- `start_hour` aligns the evening-peaking demand profile when a series
  does not start at midnight (API/worker/CLI threaded; default 0 =
  pre-0.3.0 exactly). 138 non-midnight 30-day starts, six cities: median
  unmet error 3.9%, max critical error 35.0% (pre-registered median >=5%
  bar did not trip — stated plainly).
- Worker: 0 C is a measurement, not missing. Clean six-city headline
  unchanged (unmet 600,535 / critical 51,134); 21 tests.
## 0.2.0 — 2026-12-23
- Order-blind allocation: exact weighted water-filling (solve for lambda)
  replaces shrinking-pool handout that gave equal feeders 7.52 vs 3.02 kW
  by config order alone. Permutation-invariant (720/720, deviation 0).
- Six-city benchmark rerun: worst feeder 69.4% -> 71.1% at identical
  fuel/unmet/critical; load-following worst feeder also corrected
  63.5% -> 67.6%. Fairness audit script + docs/fairness-allocation.json,
  2 regression tests (18 total).
## 0.1.0 — 2026-12-20
- MUNAWABA dispatch: MPC energy layer + fairness-debt rotation + fuel pacing.
- Adapted solar forecast (persistence/profile blend); clear-sky Holt rejected with data.
- Platform: SQLite store (schema v2), operator auth/roles, telemetry ingest,
  job worker (plan/billing), hash-chained ledger, Arabic RTL console, REST API,
  Python SDK, CLI, Docker/compose, backup.
- Benchmark on NASA POWER 2024, six Arab cities (docs/evaluation.json).
