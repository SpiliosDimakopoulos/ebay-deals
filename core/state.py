"""core/state.py - the ONE source of truth: state/ebay.sqlite, schema v1 (PLAN.md 6). Only this module writes the store in normal operation.

Principle: NO seller field anywhere. Listing fields (candidates) live at most 24 h; what stays longer is a hash (seen.key = sha256(itemId)[:16]),
our own judgement, or our own numbers (outcomes). `purge` runs at the start AND at the end of every run (HARD RULES 1, 2).

Publications (the Telegram texts) follow the kit lifecycle: (none) -> intent -> confirmed | failed; an 'intent' without confirmation is
UNCERTAIN and is never repeated by the system, a person resolves it (cli.py resolve-publication).
"""
import hashlib
import json
import os
import sqlite3
import time

from core import rules, settings

SCHEMA_VERSION = 1
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, ts REAL, type TEXT, run TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS requests(ts REAL, kind TEXT, country TEXT, query TEXT, status INTEGER, detail TEXT);
CREATE TABLE IF NOT EXISTS seen(key TEXT PRIMARY KEY, first_seen REAL, last_seen REAL);
CREATE TABLE IF NOT EXISTS pair_seen(pair TEXT, key TEXT, ts REAL, PRIMARY KEY (pair, key));
CREATE TABLE IF NOT EXISTS candidates(
  key TEXT PRIMARY KEY, item_id TEXT, fetched_ts REAL, niche TEXT, query TEXT, country TEXT,
  title TEXT, price REAL, shipping REAL, shipping_type TEXT, import_charges REAL, landed REAL,
  buying TEXT, bid REAL, bid_count INTEGER, end_ts REAL, condition_id TEXT, category_id TEXT,
  image_url TEXT, url TEXT, model_key TEXT, ref REAL, ref_p40 REAL, ref_n INTEGER, ref_sellers INTEGER,
  ref_level TEXT, ref_low INTEGER, profit REAL, margin REAL, stage TEXT, checked_ts REAL);
CREATE TABLE IF NOT EXISTS judgements(key TEXT, ts REAL, verdict TEXT, kind TEXT, fake_risk REAL, model_query TEXT,
  est_resale REAL, reason TEXT, prompt_hash TEXT);
CREATE TABLE IF NOT EXISTS outcomes(key TEXT PRIMARY KEY, ts REAL, niche TEXT, model_key TEXT, country TEXT,
  landed REAL, profit_est REAL, margin_est REAL, status TEXT, bought_eur REAL, sold_eur REAL, sold_ts REAL);
CREATE TABLE IF NOT EXISTS publications (
    key TEXT PRIMARY KEY, name TEXT NOT NULL, digest TEXT NOT NULL, destination TEXT NOT NULL, account TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('intent','confirmed','failed','retracted')),
    intent_ts REAL NOT NULL, confirmed_ts REAL, remote_id TEXT, detail TEXT);
CREATE INDEX IF NOT EXISTS pub_target ON publications (destination, account, status, intent_ts);
CREATE INDEX IF NOT EXISTS pub_digest ON publications (destination, digest, status);
CREATE TABLE IF NOT EXISTS notified(key TEXT PRIMARY KEY, ts REAL);
CREATE INDEX IF NOT EXISTS ix_req_ts ON requests(ts);
CREATE INDEX IF NOT EXISTS ix_cand_stage ON candidates(stage);
"""
CAND_COLS = ("key", "item_id", "fetched_ts", "niche", "query", "country", "title", "price", "shipping", "shipping_type", "import_charges", "landed",
             "buying", "bid", "bid_count", "end_ts", "condition_id", "category_id", "image_url", "url", "model_key", "ref", "ref_p40", "ref_n",
             "ref_sellers", "ref_level", "ref_low", "profit", "margin", "stage", "checked_ts")
STAGES = ("valued", "queued", "judged", "elite", "sent", "dropped")


class StateError(Exception):
    """The store cannot be used. Callers treat this as 'stop and report' (fail closed)."""


class Duplicate(StateError):
    """An intent for this key already exists and is not failed / retracted."""


def hash_id(item_id):
    """The only form in which an eBay item id is kept for more than 24 h."""
    return hashlib.sha256(str(item_id).encode("utf-8")).hexdigest()[:16]


def connect(path=None):
    path = path or settings.db_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = None
    try:
        conn = sqlite3.connect(path, timeout=30, isolation_level=None)
        row = None
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'meta'").fetchone():
            row = conn.execute("SELECT v FROM meta WHERE k = 'schema_version'").fetchone()
        if row is not None and int(row[0]) > SCHEMA_VERSION:
            raise StateError(f"the store has schema version {row[0]}, this code knows {SCHEMA_VERSION} - not touching it")
        conn.executescript(SCHEMA)
        if row is None:
            conn.execute("INSERT OR IGNORE INTO meta (k, v) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
        return conn
    except sqlite3.Error as e:
        if conn is not None:
            conn.close()
        raise StateError(f"the state store {path!r} cannot be opened ({type(e).__name__}: {e})") from e


def log_event(conn, type_, detail=None, run=None):
    conn.execute("INSERT INTO events (ts, type, run, detail) VALUES (?,?,?,?)",
                 (time.time(), type_, run or os.environ.get(settings.env_name("RUN_ID")), json.dumps(detail or {}, default=str)))


# ---- the call ledger (HARD RULE 4). The caller records BEFORE the request is made.
def record_request(conn, kind, country, query, status=0, detail=None, now=None):
    """Writes the ledger row and returns its rowid; `finish_request` fills in the HTTP status afterwards."""
    cur = conn.execute("INSERT INTO requests (ts, kind, country, query, status, detail) VALUES (?,?,?,?,?,?)",
                       (now if now is not None else time.time(), kind, country, (query or "")[:120], int(status), (detail or "")[:200]))
    return cur.lastrowid


def finish_request(conn, rowid, status, detail=None):
    conn.execute("UPDATE requests SET status = ?, detail = ? WHERE rowid = ?", (int(status), (detail or "")[:200], rowid))


def day_start(now=None):
    t = time.localtime(now if now is not None else time.time())
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))


def calls_today(conn, now=None, kind=None):
    """Browse calls of today (token requests are logged but are not Browse calls and do not count against the limit)."""
    sql, args = "SELECT COUNT(*) FROM requests WHERE ts >= ? AND kind != 'token'", [day_start(now)]
    if kind:
        sql, args = sql + " AND kind = ?", args + [kind]
    return conn.execute(sql, args).fetchone()[0]


def last_block_ts(conn):
    return conn.execute("SELECT MAX(ts) FROM requests WHERE status = 429").fetchone()[0]


# ---- seen / candidates
def is_seen(conn, key):
    return conn.execute("SELECT 1 FROM seen WHERE key = ?", (key,)).fetchone() is not None


def mark_seen(conn, key, now=None):
    now = now if now is not None else time.time()
    conn.execute("INSERT INTO seen (key, first_seen, last_seen) VALUES (?,?,?) ON CONFLICT(key) DO UPDATE SET last_seen = excluded.last_seen", (key, now, now))


def is_pair_seen(conn, pair, key):
    return conn.execute("SELECT 1 FROM pair_seen WHERE pair = ? AND key = ?", (pair, key)).fetchone() is not None


def mark_pair_seen(conn, pair, key, now=None):
    conn.execute("INSERT OR REPLACE INTO pair_seen (pair, key, ts) VALUES (?,?,?)", (pair, key, now if now is not None else time.time()))


def note_request(conn, rowid, detail):
    """Adds what a search page brought (items, new) to its ledger row: our own counts, no listing data (Y5)."""
    if rowid:
        conn.execute("UPDATE requests SET detail = ? WHERE rowid = ?", (json.dumps(detail)[:200], rowid))


def upsert_candidate(conn, c, now=None):
    """Stores the listing fields of a candidate dict (only CAND_COLS: `_transient` and anything else never reach the disk)."""
    now = now if now is not None else time.time()
    row = {k: c.get(k) for k in CAND_COLS}
    row["fetched_ts"] = row["fetched_ts"] or now
    row["stage"] = row["stage"] or "valued"
    conn.execute(f"INSERT OR REPLACE INTO candidates ({','.join(CAND_COLS)}) VALUES ({','.join('?' * len(CAND_COLS))})", [row[k] for k in CAND_COLS])


def set_stage(conn, key, stage, **fields):
    assert stage in STAGES, stage
    for k in fields:
        assert k in CAND_COLS, k
    sets = ["stage = ?"] + [f"{k} = ?" for k in fields]
    conn.execute(f"UPDATE candidates SET {', '.join(sets)} WHERE key = ?", [stage, *fields.values(), key])


def candidates(conn, stage=None):
    sql, args = "SELECT " + ",".join(CAND_COLS) + " FROM candidates", []
    if stage:
        sql, args = sql + " WHERE stage = ?", [stage]
    return [dict(zip(CAND_COLS, r)) for r in conn.execute(sql + " ORDER BY profit DESC", args)]


def stage_counts(conn):
    return dict(conn.execute("SELECT stage, COUNT(*) FROM candidates GROUP BY stage").fetchall())


def record_judgement(conn, key, j, prompt_hash, now=None):
    conn.execute("INSERT INTO judgements (key, ts, verdict, kind, fake_risk, model_query, est_resale, reason, prompt_hash) VALUES (?,?,?,?,?,?,?,?,?)",
                 (key, now if now is not None else time.time(), j.get("verdict"), j.get("kind"), j.get("fake_risk"), j.get("model_query"),
                  j.get("est_resale_eur"), (j.get("reason") or "")[:300], prompt_hash))


def latest_judgements(conn):
    """{candidate key: the newest judgement as a dict} for the HTML (our own judgement, not eBay content)."""
    out = {}
    for key, verdict, kind, fake, mq, est, reason in conn.execute(
            "SELECT key, verdict, kind, fake_risk, model_query, est_resale, reason FROM judgements ORDER BY ts"):
        out[key] = {"verdict": verdict, "kind": kind, "fake_risk": fake, "model_query": mq, "est_resale_eur": est, "reason": reason}
    return out


# ---- notified / outcomes
def is_notified(conn, key):
    return conn.execute("SELECT 1 FROM notified WHERE key = ?", (key,)).fetchone() is not None


def mark_notified(conn, key, now=None):
    conn.execute("INSERT OR IGNORE INTO notified (key, ts) VALUES (?,?)", (key, now if now is not None else time.time()))


def notified_since(conn, since):
    return conn.execute("SELECT COUNT(*) FROM notified WHERE ts >= ?", (since,)).fetchone()[0]


def record_outcome_sent(conn, c, now=None):
    """Our own numbers for one alert (Phase 3). No title, URL, item id or seller."""
    conn.execute("INSERT OR IGNORE INTO outcomes (key, ts, niche, model_key, country, landed, profit_est, margin_est, status) VALUES (?,?,?,?,?,?,?,?, 'sent')",
                 (c["key"], now if now is not None else time.time(), c.get("niche"), c.get("model_key"), c.get("country"), c.get("landed"), c.get("profit"), c.get("margin")))


def resolve_outcome(conn, key, status, bought=None, sold=None, now=None):
    now = now if now is not None else time.time()
    if not conn.execute("SELECT 1 FROM outcomes WHERE key = ?", (key,)).fetchone():
        raise StateError(f"no outcome row for key {key} (only alerts that were sent can be resolved)")
    conn.execute("UPDATE outcomes SET status = ?, bought_eur = COALESCE(?, bought_eur), sold_eur = COALESCE(?, sold_eur), "
                 "sold_ts = CASE WHEN ? IS NULL THEN sold_ts ELSE ? END WHERE key = ?", (status, bought, sold, sold, now, key))


# ---- the purge (HARD RULES 1, 2)
def purge(conn, now=None):
    """Deletes what may not live on: candidates older than 24 h or already ended, seen/requests > 30 days, judgements > 90 days, photos > 1 day.
    Returns the number of candidate rows removed."""
    now = now if now is not None else time.time()
    n = conn.execute("DELETE FROM candidates WHERE fetched_ts < ? OR (end_ts IS NOT NULL AND end_ts < ?)", (now - rules.LISTING_TTL_S, now)).rowcount
    conn.execute("DELETE FROM seen WHERE last_seen < ?", (now - rules.SEEN_TTL_DAYS * 86400,))
    conn.execute("DELETE FROM pair_seen WHERE ts < ?", (now - rules.SEEN_TTL_DAYS * 86400,))
    conn.execute("DELETE FROM requests WHERE ts < ?", (now - rules.REQUESTS_TTL_DAYS * 86400,))
    conn.execute("DELETE FROM judgements WHERE ts < ?", (now - rules.JUDGEMENTS_TTL_DAYS * 86400,))
    for stale in (settings.html_path(),):                  # the report holds listing fields too: it does not outlive its data
        if os.path.exists(stale) and os.path.getmtime(stale) < now - rules.LISTING_TTL_S:
            os.remove(stale)
    if os.path.isdir(settings.outbox_dir()):               # unsent alert texts of an earlier day are stale: never sent late, never kept
        for n in os.listdir(settings.outbox_dir()):
            p = os.path.join(settings.outbox_dir(), n)
            if os.path.isfile(p) and os.path.getmtime(p) < now - rules.LISTING_TTL_S:
                os.remove(p)
    base = os.path.join(settings.state_dir(), "photos")
    if os.path.isdir(base):
        import shutil
        cutoff = time.strftime("%Y%m%d", time.localtime(now - (rules.PHOTO_TTL_DAYS - 1) * 86400))   # Y1: today's folder only (yesterday's kept them ~48 h)
        for d in os.listdir(base):
            if d.isdigit() and d < cutoff:
                shutil.rmtree(os.path.join(base, d), ignore_errors=True)
    return n


# ---- publications (kit lifecycle)
def record_intent(conn, key, name, digest, destination, account):
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute("SELECT status FROM publications WHERE key = ?", (key,)).fetchone()
        if row and row[0] in ("intent", "confirmed"):
            raise Duplicate(f"key {key} ({name}) is already '{row[0]}'")
        if row:
            conn.execute("UPDATE publications SET status='intent', intent_ts=?, confirmed_ts=NULL, remote_id=NULL, detail=NULL, name=? WHERE key=?",
                         (time.time(), name, key))
        else:
            conn.execute("INSERT INTO publications (key, name, digest, destination, account, status, intent_ts) VALUES (?,?,?,?,?,'intent',?)",
                         (key, name, digest, destination, account, time.time()))
        log_event(conn, "intent", {"key": key, "name": name, "target": f"{destination}/{account}"})
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def _finish(conn, key, status, remote_id=None, detail=None, event="confirmed"):
    conn.execute("BEGIN IMMEDIATE")
    try:
        cur = conn.execute("UPDATE publications SET status=?, confirmed_ts=?, remote_id=?, detail=? WHERE key=? AND status='intent'",
                           (status, time.time() if status == "confirmed" else None, remote_id, detail, key))
        if cur.rowcount != 1:
            raise StateError(f"key {key} has no open intent - nothing to {event}")
        log_event(conn, event, {"key": key, "remote_id": remote_id, "detail": detail})
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def confirm(conn, key, remote_id):
    _finish(conn, key, "confirmed", remote_id=remote_id)


def fail(conn, key, reason):
    _finish(conn, key, "failed", detail=reason[:300], event="failed")


def resolve_uncertain(conn, key, arrived, who):
    _finish(conn, key, "confirmed" if arrived else "failed", remote_id="resolved-by-owner" if arrived else None,
            detail=f"resolved by {who}", event="resolved_arrived" if arrived else "resolved_not_arrived")


def uncertain(conn):
    return conn.execute("SELECT key, name, destination, account, intent_ts FROM publications WHERE status='intent' ORDER BY intent_ts").fetchall()


def used_since(conn, destination, account, since):
    return conn.execute("SELECT COUNT(*) FROM publications WHERE destination=? AND account=? AND status IN ('confirmed','intent') AND intent_ts>=?",
                        (destination, account, since)).fetchone()[0]


def digests_on(conn, destination):
    return {r[0] for r in conn.execute("SELECT digest FROM publications WHERE destination=? AND status IN ('confirmed','intent')", (destination,))}


# ---- schedule slots (one run per slot per day)
def slot_done(conn, day, hour):
    for (detail,) in conn.execute("SELECT detail FROM events WHERE type = 'slot_done'"):
        d = json.loads(detail or "{}")
        if d.get("day") == day and d.get("hour") == hour:
            return True
    return False


def mark_slot_done(conn, day, hour):
    log_event(conn, "slot_done", {"day": day, "hour": hour})


def last_event_ts(conn, type_):
    return conn.execute("SELECT MAX(ts) FROM events WHERE type = ?", (type_,)).fetchone()[0]
