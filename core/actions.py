"""core/actions.py - the irreversible action ("publish a file to a destination") behind a narrow port.

The order inside publish_one() is the whole point (blueprint B3, B5, B9):
    1. gatekeeper.refusal()        the last check, from the files and the store themselves
    2. state.record_intent()       the INTENT is written BEFORE anything leaves
    3. gatekeeper.require_approved() + adapter.send(idempotency key)
    4. adapter.exists(key)         the OUTSIDE WORLD must show the entry - "sent" is not "arrived"
    5. state.confirm()             only now the publication is a fact; then the outbox file is removed (finished work leaves no leftovers)
Outcomes: 'ok' | 'refused' | 'failed' (definitively not sent; the file may be tried again later) | 'uncertain' (intent stays open -
nothing repeats it by itself, a person resolves it: cli.py resolve / the dashboard card).
The adapter is passed in: this module never imports a concrete adapter (dependency inversion).
"""
import os

from adapters.ports import NotSent
from core import gatekeeper, rules, settings, state


def plan_publish(conn, destination, account, limit):
    """The outbox files worth trying, in numeric order: not yet published anywhere on this destination, at most the remaining
    allowance of the week and `limit`. A GOOD PLAN, not the guarantee - the gatekeeper decides again for every single file."""
    cap = rules.weekly_cap(destination, account)
    room = cap - state.used_since(conn, destination, account, rules.week_start())
    have = state.digests_on(conn, destination)
    out = []
    try:
        names = sorted(n for n in os.listdir(settings.outbox_dir()) if rules.check_name(n) is None)
    except OSError:
        return out
    for n in names:
        if len(out) >= min(limit, max(room, 0)):
            break
        p = os.path.join(settings.outbox_dir(), n)
        with open(p, "rb") as f:
            if rules.digest_of(f.read()) in have:
                continue
        out.append(p)
    return out


def publish_one(conn, path, destination, account, adapter):
    name = os.path.basename(path)
    reason = gatekeeper.refusal(path, destination, account)
    if reason:
        state.log_event(conn, "refused", {"name": name, "target": rules.target_id(destination, account), "reason": reason})
        return {"name": name, "status": "refused", "reason": reason}
    with open(path, "rb") as f:
        data = f.read()
    key = rules.idempotency_key(destination, account, rules.digest_of(data))
    try:
        state.record_intent(conn, key, name, rules.digest_of(data), destination, account)
    except state.Duplicate as e:
        return {"name": name, "status": "refused", "reason": str(e)}
    try:
        gatekeeper.require_approved(path, destination)
        remote_id = adapter.send(name, data, key)
        if not adapter.exists(key):                             # accepted but not visible: do NOT call it a success
            raise RuntimeError("the destination accepted the file but shows no entry for it")
    except NotSent as e:
        state.fail(conn, key, str(e))
        return {"name": name, "status": "failed", "reason": str(e)}
    except Exception as e:                                      # unknown outcome: the intent stays open for a person
        state.log_event(conn, "uncertain", {"key": key, "name": name, "error": f"{type(e).__name__}: {e}"[:200]})
        return {"name": name, "status": "uncertain", "reason": f"{type(e).__name__}: {e}"[:200], "key": key}
    state.confirm(conn, key, remote_id)
    try:
        os.remove(path)
    except OSError:
        pass                                                    # housekeeping removes a leftover later; the fact is already recorded
    return {"name": name, "status": "ok", "key": key, "remote_id": remote_id}


def run_publish(conn, destination, account, limit, adapter, dry_run=False):
    """Plans and publishes. Stops at the first session-wide problem or uncertain outcome (never piles more on top)."""
    plan = plan_publish(conn, destination, account, limit)
    results = []
    for path in plan:
        if dry_run:
            results.append({"name": os.path.basename(path), "status": "would_publish"})
            continue
        r = publish_one(conn, path, destination, account, adapter)
        results.append(r)
        if r["status"] == "uncertain" or gatekeeper.stopped(destination, account):
            break
    return results
