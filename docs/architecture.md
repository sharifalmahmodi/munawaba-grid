# Architecture — a very giant system, zero dependencies

Layers (all Python stdlib, self-hostable on a $5 VPS or a laptop in the neighborhood):
- **Domain** (`domain.py`): feeders, ampere entitlement, assets, tariff, genset fuel curve.
- **Forecast** (`solar.py`): adapted blend forecast + clear-sky geometry.
- **Dispatch** (`dispatch.py`): MUNAWABA MPC + fairness-debt allocation, LF/CC baselines, digital twin.
- **Billing** (`billing.py`): fixed-by-tier + metered formula, lifeline rule, hash-chained ledger.
- **Store** (`store.py`): SQLite, schema-versioned, operators/roles (PBKDF2 + bearer tokens),
  sites/feeders with a named master-data contract (0.8.0: impossible or
  conflicting site/feeder values refused, identical re-add idempotent,
  corrections via explicit audited update_feeder — never silent REPLACE),
  telemetry with a named ingest contract (0.7.0: whole-batch
  preflight, physical ranges, identical-duplicate idempotence, conflicting
  duplicates refused), jobs queue, alerts, audit, backup.
- **Worker** (`worker.py`): plan + billing jobs, alert generation, failure isolation.
- **API + console** (`server.py`): REST, Arabic RTL ops console, /health, /metrics.
- **SDK + CLI** (`client.py`, `cli.py`): init/seed/simulate/bill/serve/worker/backup.
- **Deploy**: Dockerfile + compose (API + worker services, named volume).

Data flow: telemetry ingest (contract-checked) → worker plan job (refuses
empty/gappy telemetry by name rather than compressing time) → MUNAWABA
dispatch → alerts +
Arabic operator sheet → monthly billing job → hash-chained ledger → audit.
Migration: schema version in `meta`; backup is a file copy; rollback = restore.
