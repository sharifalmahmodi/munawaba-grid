"""SQLite persistence: operators/roles, sites, feeders, telemetry (idempotent),
jobs queue, plans, ledger, alerts, audit. Schema-versioned with migration."""
from __future__ import annotations
import functools, hashlib, hmac, json, os, secrets, sqlite3, threading, time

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
        cur = self.db.execute("INSERT INTO sites(name,city,lat,lon,config,created) VALUES(?,?,?,?,?,?)",
                              (name, city, lat, lon, json.dumps(config), time.time()))
        self.db.commit(); return cur.lastrowid
    @_locked
    def add_feeder(self, site_id, key, subscribers, tier, critical_kw=0.0, vulnerability=1.0):
        self.db.execute("INSERT OR REPLACE INTO feeders(site_id,feeder_key,subscribers,ampere_tier,critical_kw,vulnerability) VALUES(?,?,?,?,?,?)",
                        (site_id, key, subscribers, tier, critical_kw, vulnerability))
        self.db.commit()
    @_locked
    def feeders(self, site_id):
        return [dict(r) for r in self.db.execute("SELECT * FROM feeders WHERE site_id=?", (site_id,))]
    @_locked
    def sites(self):
        return [dict(r) for r in self.db.execute("SELECT * FROM sites")]
    @_locked
    def ingest_telemetry(self, site_id, rows):
        n = 0
        for r in rows:
            cur = self.db.execute("INSERT OR IGNORE INTO telemetry(site_id,ts,ghi,temp,grid_kw,soc,diesel_kw) VALUES(?,?,?,?,?,?,?)",
                (site_id, r["ts"], r.get("ghi"), r.get("temp"), r.get("grid_kw"), r.get("soc"), r.get("diesel_kw")))
            n += cur.rowcount
        self.db.commit(); return n
    @_locked
    def telemetry(self, site_id, limit=8760):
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
