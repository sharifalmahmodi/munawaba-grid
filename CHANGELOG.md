# Changelog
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
