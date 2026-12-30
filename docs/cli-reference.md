# CLI reference
```
munawaba init --db munawaba.db --password <pw>     # create admin, print token once
munawaba seed --db munawaba.db --city sanaa --data data/sanaa-2024.json
munawaba simulate --data data/sanaa-2024.json --fuel-monthly 2800 --sheet [--start-hour 18]
munawaba bill --amps 5 --kwh 150
munawaba serve --db munawaba.db --port 8765        # API + Arabic console
munawaba worker --db munawaba.db                   # drain plan/billing jobs
munawaba backup --db munawaba.db --dest backup.db
```
API: GET /health /metrics /api/stats /api/sites /api/alerts /api/ledger /api/jobs/{id};
POST /api/sites /api/feeders /api/feeders/update /api/telemetry /api/jobs
/api/worker/drain /api/bill /api/forecast /api/simulate (accepts start_hour;
impossible inputs -> 400). Bearer token required except /health and console.

Master data (0.8.0): POST /api/sites and /api/feeders refuse impossible or
conflicting values by name (400) — unknown site, subscribers outside
1..1,000,000 or non-integer, ampere_tier outside (0, 1000], negative/NaN
critical_kw, vulnerability outside [0, 10], lat/lon out of range, non-object
config. Identical feeder re-add is idempotent (200, created=false); a
conflicting re-add is refused — use POST /api/feeders/update for an explicit,
audited correction (200, updated=true/false).

Billing job payload: {"site_id", "period": "YYYY-MM", "kwh_by_feeder": {...}} — idempotent per (site, period, feeder); already-billed feeders are skipped and reported.

Telemetry ingest (POST /api/telemetry {"site_id", "rows": [{"ts", "ghi",
"temp", "grid_kw", "soc", "diesel_kw"}]}; CLI seed ingests ts=0..n-1):
whole batch preflighted before any write; impossible rows, unknown
site/fields and conflicting duplicates are refused by name (API 400,
CLI seed exit 3). Identical re-ingest is idempotent (returns 0 new
rows); a stored NULL vs a provided value counts as a conflict.
Plan jobs require non-empty, consecutive-hourly telemetry and fail by
name on gaps (missing count + first gap ts range).

Resource envelope (0.9.0): oversized work is refused by name before
allocation — API 400 naming the field, CLI exit 3. Caps:
MAX_HORIZON_HOURS=26280, MAX_GROUPS=256, MAX_GROUP_HOURS=1000000
feeder-hours, MAX_STRATEGIES=8 distinct strategies (duplicates
refused), MAX_TELEMETRY_BATCH=100000 rows per ingest,
MAX_TELEMETRY_LIMIT=87600 rows per read (limit=-1 no longer means
'all rows'), MAX_DRAIN_JOBS=10000, forecast ghi_hist 24..87600
values. Split windows/sites/batches beyond the caps. The SDK client
checks the same caps before sending (client.simulate/forecast).
