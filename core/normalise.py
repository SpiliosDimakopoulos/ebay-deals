"""core/normalise.py - an eBay itemSummary -> one candidate dict (PLAN.md 5.3). The dict never holds a seller field; the only reputation
number rides in `_transient`, which core/state.py never writes (it stores CAND_COLS only).

Rejections (None): currency not EUR (H5), item location outside the allowed countries (H5), no numeric shipping cost to Greece (H5: no number,
no landed cost), no price. `why()` says which one, for the sweep's counters.
"""
import re
import time

from core import rules, state


def _num(block):
    """(float, currency) of an eBay {"value": "12.34", "currency": "EUR"} block, or (None, None)."""
    try:
        return float(block["value"]), block.get("currency")
    except (KeyError, TypeError, ValueError):
        return None, None


def _ts(iso):
    """Epoch seconds of an eBay ISO time (2026-11-19T20:00:00.000Z), or None."""
    if not iso:
        return None
    try:
        import calendar
        return float(calendar.timegm(time.strptime(re.sub(r"\.\d+", "", iso).replace("Z", ""), "%Y-%m-%dT%H:%M:%S")))
    except ValueError:
        return None


def normalise_why(item, query_cfg, country, now=None):
    """(candidate or None, reason or None)."""
    now = now if now is not None else time.time()
    item_id = item.get("itemId")
    if not item_id or not item.get("title"):
        return None, "no id or title"
    loc = (item.get("itemLocation") or {}).get("country") or country
    bad = rules.check_country(loc)
    if bad:
        return None, "country"
    options = item.get("buyingOptions") or []
    auction = "AUCTION" in options and "FIXED_PRICE" not in options
    price, cur = _num(item.get("price"))
    if price is None and auction:
        price, cur = _num(item.get("currentBidPrice"))       # an auction summary may carry only the current bid (live run 19-11: 33 of 33 dropped)
    if price is None:
        return None, "no price"
    if rules.check_currency(cur):
        return None, "currency"
    opts = item.get("shippingOptions") or []
    opt = opts[0] if opts else {}
    ship, scur = _num(opt.get("shippingCost"))
    unknown = ship is None
    if unknown:
        if opts:
            return None, "no shipping cost"                  # an option without a number: CALCULATED we cannot price
        ship, scur = rules.UNKNOWN_SHIPPING_EUR, "EUR"       # no option in the summary at all: the fresh getItem decides (E2)
    if rules.check_currency(scur):
        return None, "currency"
    bid = None
    if auction:
        bid, bcur = _num(item.get("currentBidPrice"))
        bid = bid if bid is not None else price
        if bcur and rules.check_currency(bcur):
            return None, "currency"
    cat = (item.get("categories") or [{}])[0].get("categoryId") or None
    img = (item.get("image") or {}).get("imageUrl") or ((item.get("thumbnailImages") or [{}])[0]).get("imageUrl")
    landed = rules.auction_cost(bid, ship) if auction else rules.landed(price, ship)
    return {
        "key": state.hash_id(item_id), "item_id": item_id, "fetched_ts": now, "niche": query_cfg.get("niche"), "query": query_cfg.get("q"),
        "country": loc, "title": item["title"], "price": price, "shipping": ship, "shipping_type": "UNKNOWN" if unknown else opt.get("shippingCostType"),
        "import_charges": 0.0, "landed": landed, "buying": "AUCTION" if auction else "FIXED", "bid": bid,
        "bid_count": item.get("bidCount") if auction else None, "end_ts": _ts(item.get("itemEndDate")) if auction else None,
        "condition_id": str(item.get("conditionId")) if item.get("conditionId") is not None else None, "category_id": cat,
        "image_url": img, "url": item.get("itemWebUrl"), "epid": item.get("epid"), "model_key": None, "ref": None, "stage": "valued",
        "_transient": dict(item.get("_transient") or {}),
    }, None


def normalise(item, query_cfg, country, now=None):
    return normalise_why(item, query_cfg, country, now)[0]
