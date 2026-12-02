"""core/value.py - landed cost, the Vinted reference, profit and the gates (PLAN.md 4, 5.4, 5.5, 7). No eBay call here.

The reference comes ONLY from Vinted data (HARD RULE 3): the title (+ English words from config/title_terms.json appended, never replaced) goes to
tools/vinted_ref_worker.py, a subprocess that runs the Vinted project's own core.market on a read-only copy of its database. The judge never
sees the price reference (only the model_key); the code computes resale, profit and the verdict.
"""
import json
import os
import re
import subprocess
import sys
import time

from core import rules, settings

NICHE_RANK = {"model": 0, "type": 1, "brand": 2, None: 3}


# ---- config
def load_json(name):
    with open(settings.config_file(name), encoding="utf-8") as f:
        return json.load(f)


def load_queries():
    return load_json("queries.json")["queries"]


def load_countries():
    return load_json("countries.json")["sweep"]


def load_mode():
    """config/mode.json {"telegram": false} in Phase 1 (shadow). A missing or unreadable file means shadow: never send by accident."""
    try:
        return {"telegram": bool(load_json("mode.json").get("telegram", False))}
    except (OSError, ValueError):
        return {"telegram": False}


def load_title_terms():
    return [(re.compile(p, re.IGNORECASE), words) for p, words in load_json("title_terms.json")["append"]]


def translate(title, terms):
    """The title with the English equivalents of its foreign words APPENDED (the original stays: model codes like SNK809 / GA-2100 must match too)."""
    extra = []
    for rx, words in terms:
        if rx.search(title) and words not in extra:
            extra.append(words)
    return (title + " " + " ".join(extra)).strip() if extra else title


# ---- the read-only copy of the Vinted database (PLAN 5.5)
def ref_age_h(now=None):
    p = settings.vinted_ref_path()
    return None if not os.path.exists(p) else ((now if now is not None else time.time()) - os.path.getmtime(p)) / 3600


def refresh_vinted_ref(now=None, force=False, copy=None):
    """Makes state/vinted_ref.sqlite fresh (< 20 h) with the backup API (read-only on the source), integrity_check, os.replace.
    Returns (usable: bool, note). A failed refresh keeps the old copy when it is < 7 days old, else the valuation must stop (usable False)."""
    now = now if now is not None else time.time()
    dst = settings.vinted_ref_path()
    age = ref_age_h(now)
    if age is not None and age < rules.VINTED_REF_MAX_AGE_H and not force:
        return True, f"vinted_ref fresh ({age:.1f} h)"
    src = os.path.join(settings.vinted_root(), "state", "state.sqlite")
    tmp = dst + ".tmp"
    try:
        sys.path.insert(0, os.path.join(settings.CODE, "tools"))
        import common
        copy = copy or common.copy_store
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.exists(tmp):
            os.remove(tmp)
        copy(src, tmp)
        import sqlite3
        c = sqlite3.connect(tmp)
        try:
            ok = c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        finally:
            c.close()
        if not ok:
            raise RuntimeError("integrity_check failed on the copy")
        os.replace(tmp, dst)
        return True, "vinted_ref refreshed"
    except Exception as e:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        if age is not None and age < rules.VINTED_REF_MAX_STALE_DAYS * 24:
            return True, f"refresh failed ({type(e).__name__}); using the {age:.0f} h old copy"
        return False, f"refresh failed ({type(e).__name__}: {str(e)[:100]}) and no copy younger than {rules.VINTED_REF_MAX_STALE_DAYS} days"


# ---- the worker
def worker_cmd(vinted_root=None, db=None):
    return [sys.executable, "-B", os.path.join(settings.CODE, "tools", "vinted_ref_worker.py"), "--vinted-root", vinted_root or settings.vinted_root(),
            "--db", db or settings.vinted_ref_path()]


def run_worker(reqs, vinted_root=None, db=None, timeout=rules.WORKER_TIMEOUT_S, runner=subprocess.run):
    """{key: result dict} for [{"key","niche","title","brand_hint"}]. cwd = the Vinted root, no bytecode written there. Raises RuntimeError on failure
    (then nothing is valued and no alert can leave: PLAN 10)."""
    if not reqs:
        return {}
    root = vinted_root or settings.vinted_root()
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
    flags = 0x08000000 if os.name == "nt" else 0
    r = runner(worker_cmd(root, db), input=json.dumps(reqs).encode("utf-8"), capture_output=True, cwd=root, env=env, timeout=timeout, creationflags=flags)
    if r.returncode != 0:
        raise RuntimeError("vinted_ref_worker failed: " + (r.stderr or b"").decode("utf-8", "replace")[-300:])
    try:
        return {x["key"]: x for x in json.loads(r.stdout.decode("utf-8"))}
    except (ValueError, KeyError):
        raise RuntimeError("vinted_ref_worker answered with something that is not JSON") from None


def worker_request(c, terms, hint=None, extra_words=""):
    title = translate(c["title"], terms)
    if extra_words:
        title = f"{title} {extra_words}"
    return {"key": c["key"], "niche": c["niche"], "title": title, "brand_hint": hint}


# ---- valuation
_LOW_IF = None


def low_if_rules():
    """[(niche, why, compiled regex)] from config/title_terms.json "low_if" (review 19-11: O3 ladies' watches, O7 stuffed model words, restore)."""
    global _LOW_IF
    if _LOW_IF is None:
        _LOW_IF = [(r["niche"], r["why"], re.compile(r["pattern"], re.IGNORECASE)) for r in load_json("title_terms.json").get("low_if", [])]
    return _LOW_IF


def low_reason(c):
    """Why this title's reference may not carry an alert, or None."""
    for niche, why, rx in low_if_rules():
        if niche == c.get("niche") and rx.search(c.get("title") or ""):
            return why
    return None


def to_value(rows, new_keys, niches, refreshed=False):
    """The candidates the worker values in this run (E4b: re-valuing every row of the last 24 h each run timed the worker out): the listings
    this sweep brought, the queued ones, those never valued, and all of them only when the Vinted copy was refreshed. Only niches still searched."""
    out = []
    for c in rows:
        if c["stage"] not in ("valued", "queued") or c.get("niche") not in niches:
            continue
        if refreshed or c["key"] in new_keys or c["stage"] == "queued" or c.get("model_key") is None:
            out.append(c)
    return out


def apply_ref(c, ref):
    """Writes the reference fields and profit/margin into the candidate dict (in place). resale = min(ref x 0.90, p40) (Vinted medians are asking prices)."""
    if not ref or ref.get("error") or not ref.get("ref"):
        c.update(model_key=(ref or {}).get("model_key"), ref=None, ref_p40=None, ref_n=(ref or {}).get("n"), ref_sellers=(ref or {}).get("sellers"),
                 ref_level=(ref or {}).get("level"), ref_low=1, profit=None, margin=None)
        c["_max_fake"] = (ref or {}).get("max_fake")
        c["_fake_word"] = bool((ref or {}).get("fake_word"))
        return c
    resale = rules.resale_of(ref["ref"], ref.get("p40"))
    profit = rules.profit_of(resale, c["landed"])
    c.update(model_key=ref["model_key"], ref=ref["ref"], ref_p40=ref.get("p40"), ref_n=ref.get("n"), ref_sellers=ref.get("sellers"),
             ref_level=ref.get("level"), ref_low=int(bool(ref.get("low")) or bool(low_reason(c))), profit=profit, margin=rules.margin_of(profit, c["landed"]))
    c["_max_fake"] = ref.get("max_fake")
    c["_fake_word"] = bool(ref.get("fake_word"))
    return c


def recompute(c):
    """Landed, profit and margin again after a price / shipping / import-charges change (the fresh getItem)."""
    c["landed"] = rules.auction_cost(c["bid"] or c["price"], c["shipping"], c.get("import_charges") or 0) if c["buying"] == "AUCTION" \
        else rules.landed(c["price"], c["shipping"], c.get("import_charges") or 0)
    if c.get("ref"):
        c["profit"] = rules.profit_of(rules.resale_of(c["ref"], c.get("ref_p40")), c["landed"])
        c["margin"] = rules.margin_of(c["profit"], c["landed"])
    return c


def passes_pre_gate(c):
    if c.get("profit") is None or not c.get("ref") or c["landed"] < rules.MIN_LANDED_RATIO * c["ref"]:
        return False
    return rules.pre_gate(c["profit"], c["margin"])


def can_be_elite(c):
    """The reference could carry an alert (H7): model/type level, enough sellers, not low-confidence."""
    return c.get("ref_level") in rules.ELITE_LEVELS and (c.get("ref_sellers") or 0) >= rules.ELITE_MIN_REF_SELLERS and not c.get("ref_low")


def queue_order(c):
    """The judge queue (O6, review 19-11): first what could become an alert, then the rest (brand level: only a rekey can save it); a listing whose
    search showed no shipping option comes after one that did (day 1: every fresh-check drop was such a listing); biggest profit first."""
    return (0 if can_be_elite(c) else 1, 1 if c.get("shipping_type") == "UNKNOWN" else 0, NICHE_RANK.get(c.get("ref_level"), 3), -(c.get("profit") or 0))


def rekey(c, j, terms, run=run_worker):
    """The candidate valued at the model the JUDGE named (D22 / market.rekey): only when its title named no model (key '*' or a type), and only when
    the new key is a real model-level reference (not low-confidence). The judge's words only point at a key; the money rests on that key's median.
    Returns True when the candidate changed."""
    words = (j or {}).get("model_query")
    old = (c.get("model_key") or "").rpartition("|")[2]
    if not words or (old not in ("", "*") and not old.startswith("~")):
        return False
    brand = (c.get("model_key") or "").split("|")[1] if c.get("model_key") else None
    res = run([worker_request(c, terms, hint=None if brand in (None, "?") else brand, extra_words=words)]).get(c["key"])
    if not res or res.get("error") or res.get("level") != "model" or res.get("low") or not res.get("ref"):
        return False
    if res["model_key"] == c.get("model_key"):
        return False
    apply_ref(c, res)
    c["rekeyed"] = res["model_key"].rpartition("|")[2]
    return True


# ---- fresh getItem (before anything is called elite / sent)
def _cheapest_option(item):
    best = None
    for o in item.get("shippingOptions") or []:
        try:
            cost, cur = float(o["shippingCost"]["value"]), o["shippingCost"].get("currency")
        except (KeyError, TypeError, ValueError):
            continue
        if cur != "EUR":
            continue
        if best is None or cost < best[0]:
            best = (cost, o)
    return best


def _money(block):
    try:
        return float(block["value"]) if block.get("currency", "EUR") == "EUR" else None
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def apply_fresh(c, item, now=None):
    """Updates the candidate from a fresh getItem (price, cheapest shipping option to Greece, import charges, delivery estimate), recomputes landed /
    profit and returns {"available", "days", "returns", "feedback"} for rules.elite_gate. `item` None (404) or ended = not available."""
    now = now if now is not None else time.time()
    c["checked_ts"] = now
    if not item:
        return {"available": False, "days": None, "returns": None, "feedback": None, "why": "no_item"}
    tr = item.get("_transient") or {}
    cheapest = _cheapest_option(item)
    price = _money(item.get("price"))
    status = ((item.get("estimatedAvailabilities") or [{}])[0]).get("estimatedAvailabilityStatus")
    ended = bool(item.get("itemEndDate")) and c.get("buying") == "AUCTION" and _end_ts(item["itemEndDate"]) < now
    available = cheapest is not None and price is not None and status in (None, "IN_STOCK", "LIMITED_STOCK") and not ended
    why = None                                     # R3 (review 19-11): WHICH condition failed, so a drop can be understood (no listing data)
    if cheapest is None:
        why = "no_eur_option" if item.get("shippingOptions") else "no_shipping_option"
    elif price is None:
        why = "no_price"
    elif status not in (None, "IN_STOCK", "LIMITED_STOCK"):
        why = f"status:{status}"
    elif ended:
        why = "ended"
    days = None
    if cheapest:
        opt = cheapest[1]
        imp = _money(opt.get("importCharges") or item.get("importCharges") or {}) or 0.0
        maxd = opt.get("maxEstimatedDeliveryDate") or item.get("maxEstimatedDeliveryDate")
        if maxd:
            ts = _end_ts(maxd)
            days = max(0.0, (ts - now) / 86400) if ts else None
        c["shipping"], c["import_charges"] = cheapest[0], imp
    if price is not None:
        if c.get("buying") == "AUCTION":
            c["bid"] = _money(item.get("currentBidPrice") or {}) or price
        c["price"] = price
    if cheapest and price is not None:
        recompute(c)
    returns = (item.get("returnTerms") or {}).get("returnsAccepted")
    return {"available": available, "days": days, "returns": returns, "feedback": tr.get("feedback"), "why": why}


def _end_ts(iso):
    from core.normalise import _ts
    return _ts(iso) or 0.0
