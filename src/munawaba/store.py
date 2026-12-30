"""SQLite persistence: operators/roles, sites, feeders, telemetry (idempotent),
jobs queue, plans, ledger, alerts, audit. Schema-versioned with migration."""
from __future__ import annotations
import functools, hashlib, hmac, json, math, os, secrets, sqlite3, threading, time

class TelemetryContractError(ValueError):
    """Telemetry refused by name (0.7.0): impossible rows, unknown site,
    or a conflicting duplicate (a correction is never silently dropped
    or silently overwritten)."""

class MasterDataContractError(ValueError):
    """Site/feeder master data refused by name (0.8.0): impossible
    values, an unknown site, or a conflicting re-add. Master data
    decides billing amounts and allocation weights, so a correction is
    an explicit, audited update_feeder call — never a silent
    INSERT OR REPLACE overwrite (on 0.7.0 re-adding feeder-a as
    240 subscribers x 15A instead of 24 x 5A silently raised the next
    monthly bill 10,700.48 -> 13,693.28)."""

# Generous physical/contract bounds for master data, consistent with the
# telemetry ranges: outside them is a typo or a broken client, not a
# neighborhood. Declared losses: >1e6 subscribers on one feeder, a
# per-subscriber tier above 1000A, or a vulnerability weight above 10
# are refused and must be split/modelled differently.
_MAX_SUBSCRIBERS = 1_000_000
_MAX_AMPERE_TIER = 1000.0
_MAX_VULNERABILITY = 10.0

def _master_num(name, value, lo, hi, *, exclusive_lo=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(value):
        raise MasterDataContractError(
            f"{name} must be a finite number, got {value!r}")
    if (value <= lo if exclusive_lo else value < lo) or value > hi:
        op = ">" if exclusive_lo else ">="
        raise MasterDataContractError(
            f"{name} must be {op} {lo:g} and <= {hi:g}, got {value!r}")
    return float(value)

def _validate_site(name, city, lat, lon, config):
    if not isinstance(name, str) or not name.strip() or len(name) > 200:
        raise MasterDataContractError(
            f"site name must be a non-empty string (<=200 chars), got {name!r}")
    if not isinstance(city, str) or len(city) > 200:
        raise MasterDataContractError(
            f"site city must be a string (<=200 chars), got {city!r}")
    lat = _master_num("site lat", lat, -90.0, 90.0)
    lon = _master_num("site lon", lon, -180.0, 180.0)
    if not isinstance(config, dict) \
            or not all(isinstance(k, str) for k in config):
        raise MasterDataContractError(
            f"site config must be an object with string keys, got {config!r}")
    try:
        json.dumps(config)
    except (TypeError, ValueError) as e:
        raise MasterDataContractError(
            f"site config must be JSON-serializable: {e}") from e
    return lat, lon

def _validate_feeder(site_id, key, subscribers, tier, critical_kw,
                     vulnerability):
    if isinstance(site_id, bool) or not isinstance(site_id, int):
        raise MasterDataContractError(
            f"site_id must be an integer, got {site_id!r}")
    if not isinstance(key, str) or not key or key != key.strip() \
            or len(key) > 128:
        raise MasterDataContractError(
            f"feeder_key must be a non-empty string without surrounding "
            f"whitespace (<=128 chars), got {key!r}")
    if isinstance(subscribers, bool) or not isinstance(subscribers, int) \
            or not 1 <= subscribers <= _MAX_SUBSCRIBERS:
        raise MasterDataContractError(
            f"feeder {key} subscribers must be an integer in "
            f"[1, {_MAX_SUBSCRIBERS}], got {subscribers!r}")
    tier = _master_num(f"feeder {key} ampere_tier", tier, 0.0,
                       _MAX_AMPERE_TIER, exclusive_lo=True)
    critical_kw = _master_num(f"feeder {key} critical_kw", critical_kw,
                              0.0, float("inf"))
    vulnerability = _master_num(f"feeder {key} vulnerability", vulnerability,
                                0.0, _MAX_VULNERABILITY)
    return tier, critical_kw, vulnerability

# Resource envelope (0.9.0): named caps refused before allocation.
# On 0.8.0 telemetry(limit=-1) silently bypassed the 8760-row default
# and materialised the whole table (20,000 rows in the probe),
# limit=2.5/'x' crashed with a bare sqlite IntegrityError, and one
# ingest batch built an IN (...) placeholder per row with no bound —
# a minimal-row batch inside the 5 MB API body cap can exceed this
# SQLite build's variable limit (~250k-300k) and drop the connection.
# The stored-row lookup is now chunked, and batches/reads beyond the
# caps are refused by name and must be split/paged (declared loss).
MAX_TELEMETRY_BATCH = 100_000
MAX_TELEMETRY_LIMIT = 87_600    # 10 years hourly in one read

_TELEMETRY_FIELDS = {"ts", "ghi", "temp", "grid_kw", "soc", "diesel_kw"}
# Generous physical ranges, consistent with the dispatch input contract
# (ghi/temp) — a sensor outside them is broken, not extreme weather.
_TELEMETRY_RANGES = {"ghi": (0.0, 2000.0), "temp": (-60.0, 60.0),
                     "grid_kw": (0.0, None), "soc": (0.0, 1.0),
                     "diesel_kw": (0.0, None)}

SCHEMA_VERSION = 3
DDL = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS operators(id INTEGER PRIMARY KEY, name TEXT UNIQUE,
  role TEXT, pw_hash TEXT, token_hash TEXT, created REAL);
CREATE TABLE IF NOT EXISTS sites(id INTEGER PRIMARY KEY, name TEXT, city TEXT,
  lat REAL, lon REAL, config TEXT, created REAL);
CREATE TABLE IF NOT EXISTS feeders(id INTEGER PRIMARY KEY, site_id INTEGER,
  feeder_key TEXT, subscribers INTEGER, ampere_tier REAL, critical_kw REAL,
  vulnerability REAL, UNIQUE(site_id, feeder_key));
CREATE TABLE IF NOT EXISTS telemetry(id INTEGER PRIMARY KEY, site_id INTEGER,
  ts INTEGER, ghi REAL, temp REAL, grid_kw REAL, soc REAL, diesel_kw REAL,
  UNIQUE(site_id, ts));
CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY, kind TEXT, payload TEXT,
  status TEXT DEFAULT 'queued', result TEXT, created REAL, done REAL);
CREATE TABLE IF NOT EXISTS ledger(id INTEGER PRIMARY KEY, seq INTEGER, kind TEXT,
  account TEXT, amount REAL, note TEXT, prev TEXT, hash TEXT);
CREATE TABLE IF NOT EXISTS alerts(id INTEGER PRIMARY KEY, site_id INTEGER,
  level TEXT, message TEXT, created REAL, ack INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, actor TEXT, action TEXT,
  detail TEXT, created REAL);
"""

def _hash_pw(pw: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 120_000).hex()

def _locked(fn):
    """Serialise the shared sqlite connection across server/worker threads."""
    @functools.wraps(fn)
    def wrapper(self, *a, **kw):
        with self._lock:
            return fn(self, *a, **kw)
    return wrapper

class Store:
    def __init__(self, path: str):
        self._lock = threading.RLock()
        self.path = path
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.migrate()
    @_locked
    def migrate(self):
        self.db.executescript(DDL)
        # v3: ledger idempotency keys (billing exactly-once per site/period/feeder)
        cols = [r[1] for r in self.db.execute("PRAGMA table_info(ledger)")]
        if "idempotency_key" not in cols:
            self.db.execute("ALTER TABLE ledger ADD COLUMN idempotency_key TEXT")
        self.db.execute("CREATE UNIQUE INDEX IF NOT EXISTS ledger_idem "
                        "ON ledger(idempotency_key) WHERE idempotency_key IS NOT NULL")
        row = self.db.execute("SELECT v FROM meta WHERE k='schema'").fetchone()
        if not row:
            self.db.execute("INSERT INTO meta VALUES('schema',?)", (str(SCHEMA_VERSION),))
        elif int(row[0]) < SCHEMA_VERSION:
            self.db.execute("UPDATE meta SET v=? WHERE k='schema'", (str(SCHEMA_VERSION),))
        self.db.commit()
    # operators / auth
    @_locked
    def create_operator(self, name, password, role="operator"):
        salt = secrets.token_hex(8)
        token = secrets.token_urlsafe(24)
        self.db.execute("INSERT INTO operators(name,role,pw_hash,token_hash,created) VALUES(?,?,?,?,?)",
            (name, role, salt + "$" + _hash_pw(password, salt),
             hashlib.sha256(token.encode()).hexdigest(), time.time()))
        self.db.commit(); return token
    @_locked
    def auth_token(self, token):
        if not token: return None
        row = self.db.execute("SELECT name,role FROM operators WHERE token_hash=?",
                              (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()
        return dict(row) if row else None
    @_locked
    def check_password(self, name, password):
        row = self.db.execute("SELECT pw_hash FROM operators WHERE name=?", (name,)).fetchone()
        if not row: return False
        salt, h = row["pw_hash"].split("$")
        return hmac.compare_digest(h, _hash_pw(password, salt))
    # sites / feeders / telemetry
    @_locked
    def create_site(self, name, city, lat, lon, config: dict):
        lat, lon = _validate_site(name, city, lat, lon, config)
        cur = self.db.execute("INSERT INTO sites(name,city,lat,lon,config,created) VALUES(?,?,?,?,?,?)",
                              (name, city, lat, lon, json.dumps(config), time.time()))
        self.db.commit(); return cur.lastrowid
    def _require_site(self, site_id):
        if not self.db.execute("SELECT 1 FROM sites WHERE id=?",
                               (site_id,)).fetchone():
            raise MasterDataContractError(f"site_id {site_id} does not exist")
    @staticmethod
    def _feeder_conflicts(row, subscribers, tier, critical_kw, vulnerability):
        return [f"{field}: stored={row[field]!r}, provided={provided!r}"
                for field, provided in
                (("subscribers", subscribers), ("ampere_tier", tier),
                 ("critical_kw", critical_kw),
                 ("vulnerability", vulnerability))
                if row[field] != provided]
    @_locked
    def add_feeder(self, site_id, key, subscribers, tier, critical_kw=0.0, vulnerability=1.0):
        """Add a feeder; returns True if created, False if an identical
        feeder already exists (idempotent re-add). A conflicting re-add
        is refused by name with stored data untouched — use
        update_feeder for a deliberate, audited correction."""
        tier, critical_kw, vulnerability = _validate_feeder(
            site_id, key, subscribers, tier, critical_kw, vulnerability)
        self._require_site(site_id)
        row = self.db.execute(
            "SELECT * FROM feeders WHERE site_id=? AND feeder_key=?",
            (site_id, key)).fetchone()
        if row is not None:
            conflicts = self._feeder_conflicts(
                row, subscribers, tier, critical_kw, vulnerability)
            if conflicts:
                raise MasterDataContractError(
                    f"feeder {key!r} already exists on site {site_id} with "
                    f"different values ({'; '.join(conflicts)}); refusing "
                    f"to silently overwrite master data — call "
                    f"update_feeder for an explicit correction")
            return False
        self.db.execute("INSERT INTO feeders(site_id,feeder_key,subscribers,ampere_tier,critical_kw,vulnerability) VALUES(?,?,?,?,?,?)",
                        (site_id, key, subscribers, tier, critical_kw, vulnerability))
        self.db.commit(); return True
    @_locked
    def update_feeder(self, site_id, key, subscribers, tier, critical_kw=0.0, vulnerability=1.0):
        """Explicit feeder correction; returns True if applied, False if
        the stored feeder already has exactly these values. Validated
        like add_feeder, refused by name for an unknown site/feeder,
        and audited with old -> new values."""
        tier, critical_kw, vulnerability = _validate_feeder(
            site_id, key, subscribers, tier, critical_kw, vulnerability)
        self._require_site(site_id)
        row = self.db.execute(
            "SELECT * FROM feeders WHERE site_id=? AND feeder_key=?",
            (site_id, key)).fetchone()
        if row is None:
            raise MasterDataContractError(
                f"feeder {key!r} does not exist on site {site_id}; "
                f"call add_feeder to create it")
        if not self._feeder_conflicts(row, subscribers, tier, critical_kw,
                                      vulnerability):
            return False
        old = {f: row[f] for f in ("subscribers", "ampere_tier",
                                   "critical_kw", "vulnerability")}
        new = {"subscribers": subscribers, "ampere_tier": tier,
               "critical_kw": critical_kw, "vulnerability": vulnerability}
        self.db.execute(
            "UPDATE feeders SET subscribers=?,ampere_tier=?,critical_kw=?,"
            "vulnerability=? WHERE site_id=? AND feeder_key=?",
            (subscribers, tier, critical_kw, vulnerability, site_id, key))
        self.db.execute(
            "INSERT INTO audit(actor,action,detail,created) VALUES(?,?,?,?)",
            ("store", "update_feeder",
             json.dumps({"site_id": site_id, "feeder_key": key,
                         "old": old, "new": new}), time.time()))
        self.db.commit(); return True
    @_locked
    def feeders(self, site_id):
        return [dict(r) for r in self.db.execute("SELECT * FROM feeders WHERE site_id=?", (site_id,))]
    @_locked
    def sites(self):
        return [dict(r) for r in self.db.execute("SELECT * FROM sites")]
    @_locked
    def ingest_telemetry(self, site_id, rows):
        """Ingest hourly telemetry, exactly-once per (site, ts).

        Full preflight before any write: a bad batch ingests nothing.
        Identical duplicates (within the batch or already stored) are
        idempotent skips; a conflicting duplicate — same ts, different
        values, where a stored NULL vs a provided value also conflicts —
        is refused by name, never silently ignored or overwritten.
        Corrections need an explicit future path, not a re-ingest.
        Returns the number of newly inserted rows.
        """
        if isinstance(site_id, bool) or not isinstance(site_id, int):
            raise TelemetryContractError(f"site_id must be an integer, got {site_id!r}")
        if not self.db.execute("SELECT 1 FROM sites WHERE id=?", (site_id,)).fetchone():
            raise TelemetryContractError(f"site_id {site_id} does not exist")
        if not isinstance(rows, list):
            raise TelemetryContractError(
                f"rows must be a list of telemetry row objects, got {type(rows).__name__}")
        if len(rows) > MAX_TELEMETRY_BATCH:
            raise TelemetryContractError(
                f"telemetry batch has {len(rows)} rows, above the "
                f"resource-envelope cap MAX_TELEMETRY_BATCH="
                f"{MAX_TELEMETRY_BATCH}; split the batch")
        normalised = {}  # ts -> {field: float|None}, first occurrence wins
        for i, r in enumerate(rows):
            row = self._validate_telemetry_row(i, r)
            prev = normalised.get(row["ts"])
            if prev is not None:
                self._refuse_telemetry_conflict(i, row, prev, "earlier in this batch")
                continue
            normalised[row["ts"]] = row
        if normalised:
            # Chunked lookup (0.9.0): one placeholder per row in a
            # single IN (...) hits SQLite's variable limit on large
            # batches; 500-row chunks stay far below it at any cap.
            stored = {}
            ts_list = list(normalised)
            for i in range(0, len(ts_list), 500):
                chunk = ts_list[i:i + 500]
                marks = ",".join("?" * len(chunk))
                stored.update({r["ts"]: r for r in self.db.execute(
                    f"SELECT ts,ghi,temp,grid_kw,soc,diesel_kw FROM telemetry "
                    f"WHERE site_id=? AND ts IN ({marks})",
                    (site_id, *chunk))})
            for i, r in enumerate(rows):
                row = normalised[r["ts"]]
                if r["ts"] in stored:
                    self._refuse_telemetry_conflict(
                        i, row, dict(stored[r["ts"]]), "already stored")
            new = [row for ts, row in normalised.items() if ts not in stored]
        else:
            new = []
        try:
            for row in new:
                self.db.execute(
                    "INSERT INTO telemetry(site_id,ts,ghi,temp,grid_kw,soc,diesel_kw) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (site_id, row["ts"], row["ghi"], row["temp"], row["grid_kw"],
                     row["soc"], row["diesel_kw"]))
        except Exception:
            self.db.rollback(); raise
        self.db.commit(); return len(new)

    @staticmethod
    def _validate_telemetry_row(i, r):
        if not isinstance(r, dict):
            raise TelemetryContractError(
                f"telemetry row {i}: must be an object, got {type(r).__name__} {r!r}")
        unknown = sorted(set(r) - _TELEMETRY_FIELDS)
        if unknown:
            raise TelemetryContractError(
                f"telemetry row {i}: unknown field(s) {unknown}; "
                f"allowed {sorted(_TELEMETRY_FIELDS)}")
        if "ts" not in r:
            raise TelemetryContractError(f"telemetry row {i}: ts is required")
        ts = r["ts"]
        if isinstance(ts, bool) or not isinstance(ts, int) or ts < 0:
            raise TelemetryContractError(
                f"telemetry row {i}: ts must be a non-negative integer hour, got {ts!r}")
        row = {"ts": ts}
        for field, (lo, hi) in _TELEMETRY_RANGES.items():
            v = r.get(field)
            if v is None:
                row[field] = None; continue
            if isinstance(v, bool) or not isinstance(v, (int, float)) \
                    or not math.isfinite(v):
                raise TelemetryContractError(
                    f"telemetry row {i}: {field} must be a finite number or null, got {v!r}")
            if v < lo or (hi is not None and v > hi):
                raise TelemetryContractError(
                    f"telemetry row {i}: {field}={v!r} outside physical range "
                    f"[{lo:g}, {hi:g}]" if hi is not None else
                    f"telemetry row {i}: {field}={v!r} must be >= {lo:g}")
            row[field] = float(v)
        return row

    @staticmethod
    def _refuse_telemetry_conflict(i, row, other, where):
        for field in _TELEMETRY_RANGES:
            if row[field] != other[field]:
                raise TelemetryContractError(
                    f"telemetry row {i}: ts={row['ts']} conflicts with telemetry "
                    f"{where}: {field} {where}={other[field]!r}, provided={row[field]!r} "
                    f"(identical re-ingest is idempotent; corrections are refused, "
                    f"never silently dropped or overwritten)")
    @_locked
    def telemetry(self, site_id, limit=8760):
        if isinstance(limit, bool) or not isinstance(limit, int) \
                or not 1 <= limit <= MAX_TELEMETRY_LIMIT:
            raise TelemetryContractError(
                f"telemetry limit must be an integer in "
                f"[1, MAX_TELEMETRY_LIMIT={MAX_TELEMETRY_LIMIT}], "
                f"got {limit!r} (limit=-1 no longer means 'all rows')")
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM telemetry WHERE site_id=? ORDER BY ts DESC LIMIT ?", (site_id, limit))][::-1]
    # jobs
    @_locked
    def enqueue(self, kind, payload):
        cur = self.db.execute("INSERT INTO jobs(kind,payload,created) VALUES(?,?,?)",
                              (kind, json.dumps(payload), time.time()))
        self.db.commit(); return cur.lastrowid
    @_locked
    def next_job(self):
        """Claim exactly one queued job; conditional UPDATE so a job can
        never be handed to two workers, even across processes."""
        while True:
            row = self.db.execute(
                "SELECT * FROM jobs WHERE status='queued' ORDER BY id LIMIT 1").fetchone()
            if not row: return None
            cur = self.db.execute(
                "UPDATE jobs SET status='running' WHERE id=? AND status='queued'",
                (row["id"],))
            self.db.commit()
            if cur.rowcount == 1:
                return dict(row)
            # lost the race to another process; try the next queued job
    @_locked
    def finish_job(self, job_id, result, status="done"):
        """Terminal transition only from 'running'; returns False (no write)
        if the job is already done/failed, so a late duplicate worker can
        never overwrite a recorded outcome."""
        if status not in ("done", "failed"):
            raise ValueError(f"finish_job status must be done/failed, got {status!r}")
        cur = self.db.execute(
            "UPDATE jobs SET status=?,result=?,done=? WHERE id=? AND status='running'",
            (status, json.dumps(result), time.time(), job_id))
        self.db.commit(); return cur.rowcount == 1
    @_locked
    def job(self, job_id):
        row = self.db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return dict(row) if row else None
    # ledger / alerts / audit
    @_locked
    def ledger_has_key(self, idempotency_key):
        return self.db.execute("SELECT 1 FROM ledger WHERE idempotency_key=?",
                               (idempotency_key,)).fetchone() is not None
    @_locked
    def ledger_append(self, entry, idempotency_key=None):
        """Append one entry; returns False (no write) if the idempotency key exists."""
        try:
            self.db.execute("INSERT INTO ledger(seq,kind,account,amount,note,prev,hash,idempotency_key) VALUES(?,?,?,?,?,?,?,?)",
                (entry["seq"], entry["kind"], entry["account"], entry["amount"],
                 entry["note"], entry["prev"], entry["hash"], idempotency_key))
        except sqlite3.IntegrityError:
            self.db.rollback(); return False
        self.db.commit(); return True
    @_locked
    def ledger_entries(self):
        return [dict(r) for r in self.db.execute("SELECT * FROM ledger ORDER BY seq")]
    @_locked
    def alert(self, site_id, level, message):
        self.db.execute("INSERT INTO alerts(site_id,level,message,created) VALUES(?,?,?,?)",
                        (site_id, level, message, time.time())); self.db.commit()
    @_locked
    def alerts(self, site_id=None):
        q = "SELECT * FROM alerts" + (" WHERE site_id=?" if site_id else "") + " ORDER BY id DESC LIMIT 100"
        return [dict(r) for r in self.db.execute(q, (site_id,) if site_id else ())]
    @_locked
    def audit(self, actor, action, detail=""):
        self.db.execute("INSERT INTO audit(actor,action,detail,created) VALUES(?,?,?,?)",
                        (actor, action, detail, time.time())); self.db.commit()
    @_locked
    def stats(self):
        out = {}
        for t in ("operators", "sites", "feeders", "telemetry", "jobs", "ledger", "alerts"):
            out[t] = self.db.execute(f"SELECT COUNT(*) c FROM {t}").fetchone()["c"]
        return out
    @_locked
    def backup(self, dest):
        import shutil; self.db.commit(); shutil.copyfile(self.path, dest); return dest
