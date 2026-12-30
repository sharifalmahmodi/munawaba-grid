# Operations & safety
- **Never** auto-disconnect below the daily lifeline; critical feeders are
  served first in every allocation path (tested).
- The system advises and records; physical switching stays with the operator.
  No grid-code compliance is claimed.
- Auth: PBKDF2 password hashing, bearer tokens shown once, viewer role read-only,
  every write audited. Run behind TLS in production; rotate tokens on staff change.
- Backup: `munawaba backup`; restore by replacing the DB file. Ledger hash
  chain detects tampering (tested). Telemetry ingest is idempotent for
  identical rows and refuses impossible rows and conflicting duplicates
  by name (0.7.0); corrections to stored telemetry are refused until an
  explicit correction path exists — never silently dropped/overwritten.
  Plan jobs fail by name on empty/gappy telemetry (backfill the gap).
  Site/feeder master data refuses impossible or conflicting values by
  name (0.8.0); feeder corrections are explicit update_feeder calls,
  audited old -> new — re-adding a feeder with different subscribers or
  tier never silently rewrites the next bill.
- Alerts fire on critical unmet and worst-feeder service <60% in plan horizon.
- Threat model: operator account compromise (audit + roles), ledger tampering
  (hash chain), telemetry spoofing (token-gated ingest; physical ranges and site
  existence validated at ingest since 0.7.0).
- Resource envelope (0.9.0): one request/job cannot amplify into
  unbounded work — duplicate strategies, over-cap horizons/feeders/
  batches/reads are refused by name before allocation (caps in
  docs/cli-reference.md). Residuals: a synchronous API simulate at
  the caps is still seconds-to-minutes of CPU, the HTTP server's
  thread count is unbounded, and ledger/sites/feeders reads have no
  pagination yet — run behind a reverse proxy with timeouts and
  connection limits in production.
