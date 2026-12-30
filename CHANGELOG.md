# Changelog
## 0.9.0 — 2026-12-30
- Resource envelope: oversized work is refused by name before
  allocation at every door (SDK InputContractError /
  TelemetryContractError / ForecastContractError, API 400 naming the
  field, CLI exit 3, client pre-check, worker job error). Measured
  on 0.8.0: 20 duplicate API strategies re-ran the same 720 h
  simulation 20 times (5.253 s vs 0.298 s, identical 463-byte reply;
  ~450k duplicates fit the 5 MB body cap), ~826,856 horizon hours
  fit that body cap at ~0.45 ms/h of MPC dispatch (8760 h measured
  3.95 s), grid_series(10**7) allocated a 10M list in 0.551 s (RSS
  18->94 MB) from one integer and hours_per_day=2,000,000 looped
  0.349 s to fill 24 h, telemetry(limit=-1) returned all 20,000
  stored rows bypassing the 8760 default while limit=2.5/'x'
  crashed with a bare sqlite IntegrityError, one ingest batch built
  an unbounded IN (...) placeholder list (this SQLite build refuses
  >~250k-300k variables, reachable inside the body cap), and API
  ghi=5 / strategies=5 / string ghi_hist dropped the connection
  with a bare TypeError; a 10-value forecast history silently
  returned 10 values as the 'next day'.
- Named caps (boundaries accepted and measured): MAX_HORIZON_HOURS
  =26,280 (3 years hourly), MAX_GROUPS=256 feeders,
  MAX_GROUP_HOURS=1,000,000 feeder-hours per plan, MAX_STRATEGIES=8
  distinct strategies (duplicates refused), grid_series hours
  0..26,280 and hours_per_day 0..24, MAX_TELEMETRY_BATCH=100,000
  with chunked stored-row lookup, MAX_TELEMETRY_LIMIT=87,600,
  MAX_DRAIN_JOBS=10,000, forecast history 24..87,600 finite GHI
  values and w_persist in [0, 1], gate scenario series capped at
  the horizon cap. Client gains simulate/forecast with the same
  pre-checks before anything is sent. 720 h control byte-identical
  to 0.8.0 (unmet 6126.7 / 6314.6 kWh).
- Measured and rejected as input-proportional/safe (documented, not
  capped for amplification): forecast history length (1M values in
  0.1 ms; the length bound is a declared consistency cap),
  drain(max_jobs=10**9) on an empty queue (instant, queue-bounded),
  subscriber/period scalars, ledger/sites/feeders reads
  (proportional to stored records; pagination future work), enqueue
  payload (proportional; API body already capped).
- Declared breaking losses: duplicate strategies, horizons/feeders/
  batches/reads beyond the caps, telemetry limit=-1 as 'all rows',
  sub-day forecast histories, negative grid_series arguments, and
  non-list series/groups are now refused and must be split, paged
  or fixed; plan jobs over >256 feeders or >26,280 stored hours
  fail by name. Residuals: synchronous API simulate at the caps is
  still seconds-to-minutes of CPU per request (8 strategies x
  26,280 h), ThreadingHTTPServer thread count is unbounded, and
  list reads have no pagination yet. Audit:
  scripts/resource_envelope_benchmark.py, docs/resource-envelope.json,
  screenshot 11 (PIL rendering of real benchmark output). Dispatch
  headline unchanged (declared, not re-run). 43 tests.
## 0.8.0 — 2026-12-30
- Master-data integrity: site/feeder creation — the config that decides
  billing amounts and allocation weights — now refuses impossible or
  conflicting values by name (MasterDataContractError; API 400).
  Measured on 0.7.0: 23 of 23 impossible feeders silently stored
  (orphan site_id 9999, site_id '1'/True, empty/int/padded feeder_key,
  subscribers 0/-3/2.5/True/'many'/10^9, ampere_tier 0/-5/NaN/inf/
  True/'5A', critical_kw -1/NaN, vulnerability -1/1000/NaN) and 12 of
  12 impossible sites (name ''/123/None, city 42, lat 999/NaN/'north'/
  True, lon -999, config list/str/None); API returned 201 for all.
- No silent overwrite: add_feeder used INSERT OR REPLACE, so re-adding
  feeder-a as 240 subscribers x 15A instead of 24 x 5A silently raised
  the next monthly bill 10,700.48 -> 13,693.28 (+28.0%). Now an
  identical re-add is idempotent (created=False, API 200), a conflicting
  re-add is refused with stored data untouched, and corrections go
  through explicit update_feeder / POST /api/feeders/update (validated,
  audited old -> new; SDK client.update_feeder). Billing control
  identical in both periods (10,700.48) despite the refused overwrite.
- Declared bounds/losses: subscribers 1..1,000,000 per feeder,
  ampere_tier (0, 1000], vulnerability [0, 10], lat/lon physical
  ranges, config must be a JSON object; values beyond them are refused
  and must be split/modelled differently. Residuals: plausible-but-wrong
  values within bounds (tier 50 typed for 5) cannot be detected — the
  contract catches impossible/conflicting, not intent; invalid rows
  already in a pre-0.8.0 database are not migrated or refused at open
  (downstream plan/billing contracts still catch most), and past silent
  overwrites are unrecoverable. Audit:
  scripts/master_data_integrity_benchmark.py,
  docs/master-data-integrity.json, screenshot 10 (PIL rendering of real
  benchmark output). Dispatch headline unchanged (declared, not
  re-run). 37 tests.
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
