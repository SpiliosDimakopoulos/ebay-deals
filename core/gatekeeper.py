"""core/gatekeeper.py - the single last check before the irreversible action (blueprint B9: one small gatekeeper, no bypass).

    reason = refusal(path, destination, account)     # None = approved; text = refused (printed, counted, logged by the caller)
    require_approved(path, destination)              # directly before the wire call: raises NotApproved without an approval
    stopped(destination, account)                    # the reason the whole session is closed, or None

Design rules (each one cost the source project something):
  * NO SWITCH. No environment variable, no flag, no "test mode" parameter. A test builds its own sandbox project, seals it, and
    uses the real gatekeeper. A switch "for the tests" is the one that stays on one day (blueprint E).
  * FAIL CLOSED. Missing or unreadable data and every internal error is a refusal, never an approval.
  * NOT TRUSTING THE PLANNER. The planner (actions.plan_publish) decides what to send; this module re-derives everything from the
    files and the store: it reads the bytes itself, computes the digest itself, and counts with its OWN SQL against a READ-ONLY
    connection (it does not call state.py's counting functions - if those are wrong, this still holds). The limits themselves come
    from rules.py, the one place they are written.
  * SESSION-WIDE PROBLEMS (seal, STOP switch, unreadable store, weekly cap reached) close the session with ONE message; later files are
    'held', not refused one by one, and stay untouched in the outbox for a later run.
  * An approval is bound to the file's bytes: require_approved() hashes the file again, so a file changed between check and send is refused.
"""
import importlib.util
import os
import sqlite3
import threading

from core import rules, settings

PREFIX = "[gatekeeper] REFUSED"                # tools/runlog.py and the run summary recognise this text
_LOCK = threading.RLock()
_APPROVED = {}                                 # (destination, normalised path) -> digest approved by THIS process
_WEEK = {}                                     # (destination, account) -> rules.WeeklyCap: per process, so a later session still counts earlier approvals
_STOPPED = {}                                  # (destination, account) -> reason the session is closed
_TOTALS = {"approved": 0, "refused": 0, "held": 0}


class NotApproved(RuntimeError):
    """A transfer was about to start for a file the gatekeeper did not approve. Nothing was sent."""


def _norm(p):
    return os.path.normcase(os.path.abspath(p))


def run_report():
    with _LOCK:
        return dict(_TOTALS)


def stopped(destination, account):
    with _LOCK:
        return _STOPPED.get((destination, account))


def _seal_problem():
    """Loads tools/core_seal.py of THIS code folder by path and asks it. A missing seal tool is a problem, not a pass."""
    try:
        path = os.path.join(settings.CODE, "tools", "core_seal.py")
        spec = importlib.util.spec_from_file_location("kit_core_seal_for_gate", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        ok, why = mod.check(settings.CODE)
        return None if ok else why
    except Exception as e:
        return f"the core seal check could not run ({type(e).__name__}: {e})"


def _read_only_store():
    path = settings.db_path()
    if not os.path.isfile(path):
        raise _Stop(f"the state store {path!r} does not exist - without it nobody can tell what was already published")
    conn = None
    try:
        conn = sqlite3.connect("file:" + os.path.abspath(path).replace(os.sep, "/") + "?mode=ro", uri=True, timeout=30)
        conn.execute("SELECT COUNT(*) FROM publications").fetchone()
        return conn
    except sqlite3.Error as e:
        if conn is not None:
            conn.close()                                     # a handle left open on Windows blocks every later rename / restore of the store
        raise _Stop(f"the state store cannot be read ({type(e).__name__}: {e}) - without it nobody can tell what was already published")


class _Stop(Exception):
    """A problem of the whole session, not of one file."""


def refusal(path, destination, account):
    """None when `path` may be sent to (destination, account) now; otherwise the reason. Thread-safe; the same file always
    gets the same answer within a process (an approved file stays approved for the retries of its transfer)."""
    key = (destination, account)
    with _LOCK:
        if key in _STOPPED:
            _TOTALS["held"] += 1
            return _STOPPED[key]
        try:
            reason = _decide(path, destination, account)
        except _Stop as e:
            _STOPPED[key] = str(e)
            _TOTALS["held"] += 1
            print(f"{PREFIX} the session {destination}/{account} is closed: {e}\n    Nothing more is sent in this run; the files stay in the outbox untouched.")
            return str(e)
        except Exception as e:                                # an error of this module is never an approval
            reason = f"the gatekeeper could not check it ({type(e).__name__}: {e})"
        if reason is None:
            _TOTALS["approved"] += 1
        else:
            _TOTALS["refused"] += 1
            print(f"{PREFIX} {os.path.basename(str(path))}: {reason}")
        return reason


def _decide(path, destination, account):
    problem = _seal_problem()
    if problem:
        raise _Stop(f"the core seal does not match: {problem}")
    if os.path.exists(settings.stop_file()):
        raise _Stop("the STOP switch is on (control/STOP)")
    bad = rules.check_target(destination, account)
    if bad:
        raise _Stop(bad)
    name = os.path.basename(path)
    if _norm(os.path.dirname(path)) != _norm(settings.outbox_dir()):
        return f"it is not a file of the outbox ({settings.outbox_dir()})"
    bad = rules.check_name(name)
    if bad:
        return bad
    with open(path, "rb") as f:
        data = f.read()
    bad = rules.check_size(len(data))
    if bad:
        return bad
    digest = rules.digest_of(data)
    pkey = rules.idempotency_key(destination, account, digest)
    conn = _read_only_store()
    try:
        row = conn.execute("SELECT status FROM publications WHERE key = ?", (pkey,)).fetchone()
        if row and row[0] == "confirmed":
            return "it is already published to this target"
        if row and row[0] == "intent":
            return "an earlier attempt of this file is UNCERTAIN (intent without confirmation) - check the destination, then resolve it; it is never repeated blindly"
        same = conn.execute("SELECT 1 FROM publications WHERE destination = ? AND digest = ? AND status IN ('confirmed','intent') AND key != ? LIMIT 1",
                            (destination, digest, pkey)).fetchone()
        bad = rules.check_duplicate(bool(same))
        if bad:
            return bad
        week = _WEEK.get((destination, account))
        if week is None:
            def count():
                start = rules.week_start()
                c = _read_only_store()
                try:
                    return start, [r[0] for r in c.execute(
                        "SELECT key FROM publications WHERE destination = ? AND account = ? AND status IN ('confirmed','intent') AND intent_ts >= ?",
                        (destination, account, start))]
                finally:
                    c.close()
            week = _WEEK[(destination, account)] = rules.WeeklyCap(rules.weekly_cap(destination, account), count)
        bad = week.allow(pkey)                                # asked last: only a file that would otherwise leave is counted
        if bad:
            raise _Stop(bad)
    finally:
        conn.close()
    _APPROVED[(destination, _norm(path))] = digest
    return None


def require_approved(path, destination):
    """Directly before the wire call. Raises NotApproved unless refusal() approved exactly these bytes in this process."""
    with _LOCK:
        want = _APPROVED.get((destination, _norm(path)))
    try:
        with open(path, "rb") as f:
            have = rules.digest_of(f.read())
    except OSError as e:
        raise NotApproved(f"{PREFIX} {os.path.basename(str(path))}: cannot be read ({e}) - nothing was sent")
    if want is None or want != have:
        raise NotApproved(f"{PREFIX} {os.path.basename(str(path))}: no gatekeeper approval for these bytes on {destination} - nothing was sent")


# ---- the read-only collection side (eBay). Asked directly before EVERY HTTP request; the adapter keeps its own per-run counter as the
# second, independent check. Counts with its OWN SQL from the requests table (not state.py), fail closed like refusal().

def _env_keys():
    keys = set()
    for name in settings.project().SECRET_FILES:
        p = settings.path(name)
        if os.path.isfile(p):
            with open(p, encoding="utf-8") as f:
                keys |= {ln.split("=", 1)[0].strip() for ln in f if "=" in ln and not ln.lstrip().startswith("#")}
    return keys


def collect_refusal(kind="search", now=None):
    """None when one more request to eBay of `kind` (search / item / probe) is allowed now, else the reason (the caller stops that use).
    Refuses: STOP switch; a .env with any key besides the app keyset (+TELEGRAM_*, VINTED_DEALS_ROOT) - never access to an account (PLAN 8.3 (1));
    a missing keyset; today's requests >= DAILY_CALL_CAP; an active 24 h pause after a 429 (PLAN 8.3 (2))."""
    import datetime
    import time
    try:
        if os.path.exists(settings.stop_file()):
            return "the STOP switch is on (control/STOP)"
        keys = _env_keys()
        bad = rules.check_env_keys(keys)
        if bad:
            return bad
        if not {"EBAY_CLIENT_ID", "EBAY_CLIENT_SECRET"} <= keys:
            return "EBAY_CLIENT_ID / EBAY_CLIENT_SECRET are missing from the .env"
        now = now if now is not None else time.time()
        conn = _read_only_store()
        try:
            last = conn.execute("SELECT MAX(ts) FROM requests WHERE status = 429").fetchone()[0]
            bad = rules.check_not_blocked(last, now)
            if bad:
                return bad
            day = time.mktime(datetime.date.fromtimestamp(now).timetuple())    # today's local midnight
            used = conn.execute("SELECT COUNT(*) FROM requests WHERE ts >= ? AND kind != 'token'", (day,)).fetchone()[0]
        finally:
            conn.close()
        return rules.check_daily_cap(used)
    except _Stop as e:
        return str(e)
    except Exception as e:
        return f"the gatekeeper could not check the request ({type(e).__name__}: {e})"
