# Munawaba مناوبة — fair operations for ampere-subscription microgrids

**Millions of households in Yemen, Lebanon, Iraq and Gaza buy electricity by
the ampere from a neighborhood generator. When fuel runs short, someone
decides who sits in darkness. Munawaba makes that decision fair, auditable
and cheaper: critical loads first, contracted amperes respected, and a
fairness-debt ledger that remembers who was cut — من قُطع أمس يتقدم اليوم.**

Measured on real NASA POWER 2024 sun for six Arab cities (Sanaa, Aden, Taiz,
Beirut, Baghdad, Gaza), identical assets and fuel: **MUNAWABA dispatch cuts
unmet energy 1.8% and critical unmet 8.0% vs HOMER-style load-following,
and lifts worst-feeder service from 67.6% to 71.1%** — and vs rich-first
allocation, worst feeder +12.4 points at *identical* fuel. Fairness costs
no diesel. Load is modeled and disclosed; critical unmet remains large
under a tight fuel ration — Munawaba rations darkness fairly, it does not
abolish it. No pilot, users or revenue are claimed yet.

![Neighborhood year](docs/screenshots/01-neighborhood-year.png)
![Six cities](docs/screenshots/02-six-cities.png)
![Arabic operator sheet](docs/screenshots/03-arabic-sheet.png)
![Order-blind allocation audit](docs/screenshots/04-order-blind-allocation.png)
![Plan-input contract audit](docs/screenshots/05-input-contract.png)
![Billing idempotency audit](docs/screenshots/06-billing-idempotency.png)
![Job-claim integrity audit](docs/screenshots/07-job-integrity.png)
![CI dispatch-equity gate](docs/screenshots/08-ci-gate.png)
![Telemetry integrity audit](docs/screenshots/09-telemetry-integrity.png)
![Master-data integrity audit](docs/screenshots/10-master-data-integrity.png)

## The system (very giant, zero dependencies)
Domain model · adapted solar forecast · **MUNAWABA** dispatch (MPC energy
layer + fairness-debt rotation + fuel-ration pacing) · prepaid billing with
hash-chained ledger and lifeline protection · SQLite store with operator
auth/roles · job worker (plan/billing) with alerts · REST API · Arabic RTL
operations console · Python SDK · CLI · Docker/compose · backup/rollback.
Self-host on a $5 VPS or a laptop in the neighborhood; works offline-first
by design (single-file database, no external services).

## Quick start
```bash
pip install .
munawaba init --db munawaba.db --password 'choose-a-password'   # token shown once
python scripts/fetch_data.py data                               # NASA POWER, free
munawaba seed --db munawaba.db --city sanaa --data data/sanaa-2024.json
munawaba simulate --data data/sanaa-2024.json --sheet           # Arabic operator sheet
munawaba bill --amps 5 --kwh 150
munawaba serve --db munawaba.db --port 8765                     # API + Arabic console
docker compose up                                               # API + worker
```

## Algorithms
- **MUNAWABA** (original, Sharif AL-MAHMODI): MPC candidate rollout in
  litre-equivalents with fuel-pacing, then entitlement water-filling
  corrected by a decaying fairness-debt ledger. Ablations: no-debt,
  no-MPC and no-lookahead are each measurably worse; an efficient-block
  diesel design was implemented, lost to load-following, and replaced —
  documented, not hidden. See [docs/algorithms.md](docs/algorithms.md).
- **Order-blind allocation (0.2.0):** the pre-0.2.0 handout shared scarce
  energy from a shrinking pool in feeder-list order — equal feeders got
  7.52 vs 3.02 kW purely by config order (max/min 2.49×). Allocation is
  now exact weighted water-filling (solve for λ), verified identical
  under all 720 feeder permutations; six-city worst feeder rose
  69.4% → 71.1% at identical fuel/unmet. Audit:
  `scripts/fairness_benchmark.py`, `docs/fairness-allocation.json`.
- **Plan-input contract (0.3.0):** impossible inputs used to silently
  rewrite the plan — a −50 W/m² GHI sensor offset on real Sanaa data raised
  unmet +24.7% and critical unmet +31.6% with no warning, a −999 temperature
  fill inflated demand 6.5×, a zero vulnerability weight stranded 5 of 15 kW
  allocatable, and the demand profile assumed every series starts at
  midnight. Now each is refused by name (`InputContractError`), zero weight
  is neutral, and `start_hour` aligns the evening peak; clean-input
  six-city headline is unchanged. Audit:
  `scripts/input_contract_benchmark.py`, `docs/input-contract.json`.
- **Billing idempotency (0.4.0):** a retried or re-enqueued monthly billing
  job used to charge every feeder twice (measured 10,700.48 → 21,400.96 on
  the example neighborhood), and a mid-loop failure left 5 of 6 feeders
  billed so the corrected retry double-charged them (19,574.56). Billing
  now requires a `period` (`YYYY-MM`), preflights the whole payload before
  any ledger write, and is exactly-once per (site, period, feeder) via a
  unique idempotency key (schema v3); already-billed feeders are skipped
  and reported, corrections are explicit adjustment entries. Negative/NaN
  kWh and other impossible bills are refused by name
  (`BillingContractError`, API 400, CLI exit 3). Clean bills and the
  dispatch headline are unchanged. Audit:
  `scripts/billing_idempotency_benchmark.py`, `docs/billing-idempotency.json`.
- **Job-claim / HTTP integrity (0.5.0):** ten worker threads draining 30
  jobs on 0.4.0 claimed 32 times with sqlite thread errors (select-then-
  update on an unserialised shared connection), a finished job could be
  overwritten failed→done or done→failed, `/metrics` answered without a
  token, a 6 MB body was accepted, and malformed JSON / missing fields /
  a non-numeric job id dropped the connection with no error. Claims are
  now conditional (`UPDATE … WHERE status='queued'`) under a store lock,
  terminal states cannot be overwritten, metrics require auth, bodies are
  capped at 5 MB (413), bad requests get named 400s, the console escapes
  site/alert text, and security headers are sent. Fixed probes: 30/30
  unique claims, 0 errors. Dispatch headline unchanged. Audit:
  `scripts/job_integrity_benchmark.py`, `docs/job-integrity.json`.
- **CI dispatch-equity gate (0.6.0):** a dispatch-config change used to
  pass any pipeline silently — `simulate` exits 0 for every valid config,
  and there was no GitHub Action. On the shipped fixture (first 720 h of
  real NASA POWER Sanaa 2024) switching to `greedy_rich_first` keeps total
  unmet exactly equal (4,905.9 kWh) while worst-feeder service falls
  80.0% → 68.1%: a total-only check cannot see who sits in darkness.
  `munawaba gate --baseline --candidate` simulates both scenarios on the
  same twin and fails CI (exit 1, named violations) when unmet, critical
  unmet, worst-feeder service or diesel regress beyond operator
  thresholds; uninterpretable scenarios are refused by name (exit 3).
  Composite `action.yml` included; this repo's CI runs the shipped action
  on the passing pair and asserts the regressed pair fails. Policy gate
  over twin simulation, not realised field service; dispatch headline
  unchanged (declared, not re-run). Audit:
  `scripts/ci_gate_benchmark.py`, `docs/ci-gate.json`.
- **Telemetry integrity (0.7.0):** ingest used to store almost anything
  — 14 of 16 impossible rows were silently stored on 0.6.0 (ghi −50 and
  99999, temp −999, NaN as NULL, ghi `'sunny'` as text, bool/float/
  negative ts, soc 7), a nonexistent site accepted rows, a batch failing
  mid-loop left its prefix dangling until the next successful ingest
  silently committed it, a corrected re-ingest returned 0 exactly like
  an identical one (correction silently lost), and a plan over 72 h with
  ts 24..47 deleted still finished `done`, planning the remaining 48
  rows as consecutive hours (demand 1,722 vs 2,583 kWh — time silently
  compressed). Ingest now preflights the whole batch before any write
  and refuses by name (`TelemetryContractError`, API 400): unknown site,
  non-list rows, missing/bool/float/negative ts, unknown fields,
  non-finite or out-of-physical-range values (ghi 0..2000, temp
  −60..60, soc 0..1, grid/diesel ≥ 0). Identical duplicates stay
  idempotent (re-ingest returns 0); conflicting duplicates — including
  stored NULL vs a provided value — are refused, stored data untouched.
  Plan jobs refuse empty or gappy telemetry by name (missing count +
  first gap range) instead of compressing time; the consecutive control
  plan is identical to 0.6.0. Declared losses: corrections to stored
  telemetry are now refused (an explicit correction path is future
  work, not a silent overwrite), gappy telemetry fails the plan instead
  of producing one, and out-of-range sensor rows are refused at ingest
  (seed data with fill values such as temp −999 is refused, CLI exit 3).
  Screenshot 09 is a PIL rendering of the real benchmark output.
  Dispatch headline unchanged (declared, not re-run). Audit:
  `scripts/telemetry_integrity_benchmark.py`,
  `docs/telemetry-integrity.json`.
- **Master-data integrity (0.8.0):** site/feeder config — the data that
  decides billing amounts and allocation weights — had no contract while
  telemetry, billing payloads and plan inputs all did. On 0.7.0, 23 of
  23 impossible feeders and 12 of 12 impossible sites were silently
  stored (orphan site_id, subscribers −3/2.5/`'many'`/10⁹, tier NaN,
  lat 999, config as a list), the API returned 201 for all of them, and
  `add_feeder`'s INSERT OR REPLACE silently overwrote feeder-a
  24×5A → 240×15A, raising the next monthly bill 10,700.48 → 13,693.28
  (+28.0%) with no warning. Creation now refuses impossible or
  conflicting values by name (`MasterDataContractError`, API 400):
  unknown site, non-integer/bool/out-of-bound subscribers
  (1..1,000,000), tier outside (0, 1000], negative/NaN critical load,
  vulnerability outside [0, 10], padded/empty feeder keys, lat/lon
  outside physical ranges, non-object config. An identical re-add is
  idempotent (`created=False`, API 200); a conflicting re-add is refused
  with stored data untouched; legitimate corrections go through explicit
  `update_feeder` / `POST /api/feeders/update`, validated and audited
  old → new. Billing control is identical in both periods (10,700.48)
  despite the refused overwrite. Declared residuals: plausible-but-wrong
  values within bounds cannot be detected (the contract catches
  impossible/conflicting, not intent), and invalid rows already in a
  pre-0.8.0 database are not migrated at open. Screenshot 10 is a PIL
  rendering of the real benchmark output. Dispatch headline unchanged
  (declared, not re-run). Audit:
  `scripts/master_data_integrity_benchmark.py`,
  `docs/master-data-integrity.json`.
- **Adapted forecast** (Bates–Granger combination): persistence + 7-day
  profile blend, MAE 21.1 W/m² vs 22.6 persistence across six cities;
  clear-sky-index Holt variant rejected with data.
- Baselines: HOMER load-following and cycle-charging, reimplemented on
  identical assets/fuel. Full tables: [docs/benchmarks.md](docs/benchmarks.md).

## Who pays
Generator and solar-microgrid operators (fuel is their largest cost,
fairness disputes their largest headache), municipalities and energy-access
NGOs. Open core MIT; hosting/support is the livelihood path. Prior art and
market: [docs/prior-art-and-market.md](docs/prior-art-and-market.md).

## Docs
[Architecture](docs/architecture.md) · [Algorithms](docs/algorithms.md) ·
[Benchmarks](docs/benchmarks.md) · [CLI/API](docs/cli-reference.md) ·
[Operations & safety](docs/operations-and-safety.md) · [FAQ](docs/faq.md) ·
[Scorecard & harsh judge](docs/scorecard-and-harsh-judge.md) · ADRs in docs/adr/

MIT license. Built with AI assistance; algorithms, benchmarks and limits
are documented so the author can defend every number. Cite via CITATION.cff.
