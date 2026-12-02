"""core/sweep.py - which (query, country, mode) pairs a slot runs, and the paginated search with stop-at-seen (PLAN.md 5.2, 4).

mode "new"    : sort=newlyListed, limit 200, page 1; page 2.. only when EVERY listing of the page was unknown and fewer than MAX_PAGES pages were
                made for this pair today. Stop-at-seen: the first known listing ends the pagination of that pair.
mode "auction": only for queries with "auctions": true; buyingOptions:{AUCTION}, itemEndDate:[..now+4h], sort=endingSoonest, 1 page. An auction seen
                earlier is still looked at (its price moved), so this mode does not stop at seen.
Filter per call: deliveryCountry:GR,itemLocationCountry:<ONE country> (+ price range). NEVER itemLocationRegion (HARD RULE 6).
The code-side filters (shipping <= 15, landed <= 250, exclude_title, max_price) run after normalise.
"""
import re
import time

from adapters.ports import Blocked
from adapters.ebay_source import PageRejected
from core import normalise, rules, state

LIMIT = 200


def plan_slot(queries, countries, modes, hour=None):
    """[(query_cfg, country, mode)] for the slot. A query may restrict itself to certain hours with "slots": [hours] ("all" = every slot)."""
    out = []
    for q in queries:
        slots = q.get("slots", "all")
        if slots != "all" and hour is not None and hour not in slots:
            continue
        for mode in modes:
            if mode == "auction" and not q.get("auctions"):
                continue
            for c in countries:
                out.append((q, c, mode))
    return out


def search_params(q, country, mode, now=None, page=0):
    now = now if now is not None else time.time()
    flt = f"deliveryCountry:GR,itemLocationCountry:{country}"
    if q.get("max_price"):
        flt += f",price:[1..{int(q['max_price'])}],priceCurrency:EUR"
    p = {"q": q["q"], "limit": LIMIT, "offset": page * LIMIT, "auto_correct": "KEYWORD", "_mode": mode}
    if q.get("category_id"):
        p["category_ids"] = q["category_id"]
    if mode == "auction":
        end = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(now + rules.AUCTION_WINDOW_H * 3600))
        p["filter"], p["sort"], p["offset"] = flt + f",buyingOptions:{{AUCTION}},itemEndDate:[..{end}]", "endingSoonest", 0
    else:
        p["filter"], p["sort"] = flt, "newlyListed"
    return p


def pages_today(conn, q, country, mode, now=None):
    return conn.execute("SELECT COUNT(*) FROM requests WHERE ts >= ? AND kind = 'search' AND country = ? AND query = ?",
                        (state.day_start(now), country, f"{q['q']}|{mode}")).fetchone()[0]


def accept(c, q):
    """The code-side filters. (True, None) or (False, reason)."""
    if c["shipping"] > rules.MAX_SHIPPING_EUR:
        return False, "shipping"
    if c["landed"] > rules.MAX_LANDED_EUR:
        return False, "landed"
    if q.get("max_price") and c["price"] > q["max_price"]:
        return False, "max_price"
    pat = q.get("exclude_title") or []
    # whole words only: a bare "band" would exclude every "Armbanduhr" (German for wristwatch). Deviation from PLAN 8.2, which lists the words unbounded.
    if pat and re.search(r"(?<!\w)(?:" + "|".join(f"(?:{p})" for p in pat) + r")(?!\w)", c["title"], re.IGNORECASE):
        return False, "exclude_title"
    eu = q.get("exclude_unless")                                    # E2: {"pattern": [...], "unless": [...]}: a console query drops game-only titles
    if eu and _words(eu.get("pattern"), c["title"]) and not _words(eu.get("unless"), c["title"]):
        return False, "exclude_unless"
    return True, None


def _words(pat, title):
    return bool(pat) and bool(re.search(r"(?<!\w)(?:" + "|".join(f"(?:{p})" for p in pat) + r")(?!\w)", title, re.IGNORECASE))


def pair_of(q, country, mode):
    """The stop-at-seen unit: one query in one country in one mode (O1, review 19-11: a seen table shared by overlapping queries made 'tissot'
    stop at the first PRX listing 'tissot prx' had just seen, and lose every other Tissot behind it)."""
    return f"{q['q']}|{country}|{mode}"


def run_sweep(conn, source, plan, now=None, max_pages=rules.MAX_PAGES_FIRST_RUN, log=None):
    """Runs the plan. Returns (fresh candidates [dicts incl. `_transient`], stats). A Blocked ends the whole sweep (stats["stopped"]); a rejected or
    failed page (warnings, HTTP error, network error) is logged as an event and only skips that pair.
    Every accepted candidate is stored BEFORE its listing is marked seen (O2): a run that dies half way loses nothing, the next run sees the rest."""
    now = now if now is not None else time.time()
    stats = {"pairs": 0, "calls": 0, "pages": 0, "items": 0, "new": 0, "rejected_pages": 0, "dropped": {}, "accepted": 0, "stopped": None}
    fresh, seen_keys = [], set()
    for q, country, mode in plan:
        stats["pairs"] += 1
        pair = pair_of(q, country, mode)
        page = 0
        while True:
            if mode == "new" and page >= 1 and pages_today(conn, q, country, mode, now) >= max_pages:
                break
            try:
                res = source.search(search_params(q, country, mode, now, page), country)
            except Blocked as e:
                stats["stopped"] = str(e)
                return fresh, stats
            except PageRejected as e:
                stats["rejected_pages"] += 1
                state.log_event(conn, "page_rejected", {"query": q["q"], "country": country, "mode": mode, "why": str(e)[:200]})
                break
            except RuntimeError as e:                               # network error / timeout: skip this pair, the run goes on
                stats["rejected_pages"] += 1
                state.log_event(conn, "page_failed", {"query": q["q"], "country": country, "mode": mode, "why": str(e)[:200]})
                break
            stats["pages"] += 1
            items, all_new, page_new = res["items"], True, 0
            stats["items"] += len(items)
            conn.execute("BEGIN")                                   # one transaction per page: ~600 commits a page were ~25 min a run on Windows
            try:
                for it in items:
                    key = state.hash_id(it.get("itemId", ""))
                    if mode == "new" and state.is_pair_seen(conn, pair, key):
                        all_new = False
                        break                                           # stop-at-seen: everything after it is older, for THIS pair
                    page_new += 1
                    known = state.is_seen(conn, key)
                    if key in seen_keys or (known and mode == "new"):
                        state.mark_pair_seen(conn, pair, key, now)      # already valued under another query: valued once
                        continue
                    seen_keys.add(key)
                    stats["new"] += 0 if known else 1
                    c, why = normalise.normalise_why(it, q, country, now)
                    if c is not None:
                        ok, why = accept(c, q)
                        c = c if ok else None
                    if c is None:
                        stats["dropped"][why] = stats["dropped"].get(why, 0) + 1
                    else:
                        stats["accepted"] += 1
                        state.upsert_candidate(conn, c, now)            # stored first ...
                        fresh.append(c)
                    state.mark_seen(conn, key, now)                     # ... then marked seen
                    state.mark_pair_seen(conn, pair, key, now)
                state.note_request(conn, getattr(source, "last_row", None), {"items": len(items), "new": page_new})
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")                        # the page is not seen: the next run reads it again
                raise
            if mode != "new" or not all_new or len(items) < LIMIT or not res["has_next"]:
                break
            page += 1
    stats["calls"] = getattr(source, "made", 0)
    return fresh, stats
