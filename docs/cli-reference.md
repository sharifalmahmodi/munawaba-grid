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
POST /api/sites /api/feeders /api/telemetry /api/jobs /api/worker/drain /api/bill
/api/forecast /api/simulate (accepts start_hour; impossible inputs -> 400). Bearer token required except /health, /metrics, console.

Billing job payload: {"site_id", "period": "YYYY-MM", "kwh_by_feeder": {...}} — idempotent per (site, period, feeder); already-billed feeders are skipped and reported.
