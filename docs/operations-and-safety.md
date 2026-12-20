# Operations & safety
- **Never** auto-disconnect below the daily lifeline; critical feeders are
  served first in every allocation path (tested).
- The system advises and records; physical switching stays with the operator.
  No grid-code compliance is claimed.
- Auth: PBKDF2 password hashing, bearer tokens shown once, viewer role read-only,
  every write audited. Run behind TLS in production; rotate tokens on staff change.
- Backup: `munawaba backup`; restore by replacing the DB file. Ledger hash
  chain detects tampering (tested). Telemetry ingest is idempotent.
- Alerts fire on critical unmet and worst-feeder service <60% in plan horizon.
- Threat model: operator account compromise (audit + roles), ledger tampering
  (hash chain), telemetry spoofing (token-gated ingest; validate ranges upstream).
