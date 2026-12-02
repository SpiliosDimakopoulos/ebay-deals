"""core/rules.py - the hard limits of ebay-deals, written down ONCE as data, plus one small function per rule (PLAN.md 8.4).

Every check returns None when the rule holds, or a sentence a person can act on. The planner asks these functions to make a good plan; the
gatekeeper asks them AGAIN directly before the irreversible action (a Telegram message) and before every eBay request.
To change a limit: edit the data below. It is core (sealed): a change goes through tools/deploy.py and the owner's yes.
"""
import hashlib
import re
import time

# ---- eBay access (HARD RULES 4, 5, 6). WHY is written next to each value - a limit without its reason gets "optimised" away later.
MARKETPLACE = "EBAY_DE"                  # one marketplace + itemLocationCountry per call: the sites return the same listings, the seller's country is what differs (PLAN 3.3)
ZIP = "10431"                            # Athens: with deliveryCountry:GR it makes shippingCost the cost to Greece
DAILY_CALL_CAP = 2000                    # hard: eBay allows 5000 Browse calls a day; a runaway loop must not burn the keyset. Only the owner raises it (H4)
SLOT_CALL_CAP = 400                      # one slot (a sweep) never makes more than this many calls
MAX_PAGES_FIRST_RUN = 3                  # pages per (query, country) in a day, and only while every listing of the page was new
BLOCK_PAUSE_H = 24                       # after a 429 (or errorId 2001) nothing is requested for this long: a retry escalates
GET_ITEM_MAX_PER_DAY = 40                # the fresh getItem before an alert is the only per-listing call
PROBE_BUDGET = 40                        # calls of tools/probe_categories.py in one run
COUNTRIES_ALLOWED = ("DE", "IT", "FR", "ES", "AT", "NL", "BE", "GR", "CY")     # H5: EU + GR + CY sellers only (UK/US: +20-50 EUR import and shipping, 3-6 weeks)
ENV_ALLOWED_PATTERN = r"^(EBAY_CLIENT_ID|EBAY_CLIENT_SECRET|TELEGRAM_[A-Z_]+|VINTED_DEALS_ROOT)$"   # anything else (a user token!) = refusal: never an account

# ---- valuation limits (PLAN 1, 7)
MAX_SHIPPING_EUR = 15.0                  # above this it is usually bulky, and on Vinted it would cost the buyer too
MAX_LANDED_EUR = 250.0
MAX_DELIVERY_DAYS = 21
RISK_BUFFER_EUR = 3.0                    # returns / disputes reserve; eBay private sellers in the EU often accept no returns
SALE_HAIRCUT = 0.90                      # Vinted medians are ASKING prices; a resale closes below them
PRE_MIN_PROFIT = 15.0                    # a candidate below this does not reach the judge
PRE_MIN_MARGIN = 0.30
ELITE_MIN_PROFIT = 20.0                  # same elite bars as vinted-deals (D13)
ELITE_MIN_MARGIN = 0.50
ELITE_MIN_REF_SELLERS = 8                # sellers behind the Vinted median; fewer = one trader's price list (H7)
ELITE_LEVELS = ("model", "type")         # H7: a brand-level reference is never enough for Telegram (AUDIT_20261027: the main cause of 17 % accuracy)
FAKE_RISK_MAX = 0.15
FAKE_RISK_DEEP_DISCOUNT = 0.05           # price < 25 % of the reference needs fake_risk <= 0.05
DEEP_DISCOUNT = 0.25
MIN_LANDED_RATIO = 0.20                  # landed < 20 % of the reference = a part/accessory keyed to the whole item (live run 19-11: 51/60 judged were parts); never queued (E2)
UNKNOWN_SHIPPING_EUR = MAX_SHIPPING_EUR  # no shippingOptions in search (~1/3 of new items): valued at the worst allowed cost; the fresh getItem must find a real one (E2)
MIN_FEEDBACK = 5                         # reputation score of the listing's owner, read in MEMORY only, never written anywhere (A6)
AUCTION_UPLIFT = 1.30                    # an auction price rises before it closes
AUCTION_WINDOW_H = 4
AUCTION_TARGET_MARGIN = 1.5              # max bid Y = (resale - buffer) / 1.5 - shipping - import, i.e. a 50 % margin on landed (E2)

# ---- judge (H8)
JUDGE_BATCH = 30
JUDGE_MAX_CALLS = 6                      # headless Claude calls a day (common.claude_allowed, bucket "ebay_judge")
JUDGE_TOP_N = JUDGE_BATCH * JUDGE_MAX_CALLS
JUDGE_CALLS_PER_SLOT = 1                 # O6 (review 19-11): 6 slots x 1 = the day's 6 calls; day 1 spent all 6 by the second slot
JUDGE_MAX_FAKE_NICHE_DEFAULT = FAKE_RISK_MAX

# ---- notifications
WEEKLY_CAP = 10                          # eBay alerts a week (separate from vinted-deals' 21, A8)
MAX_PER_MESSAGE = 5
MAX_BYTES = 3500                         # Telegram refuses > 4096 characters; Greek is 2 bytes a char
HEARTBEAT_DAYS = 7
NAME_PATTERN = r"^ebay_\d{8}_\d{6}_\d{1,2}\.txt$"

# ---- data lifetime (H2). eBay listing fields are not kept: ALA 8.1.2, 8.1.3, 3.1.2
FRESH_MAX_AGE_S = 6 * 3600               # what is shown or sent was read from eBay at most this long ago
LISTING_TTL_S = 24 * 3600                # candidates table
SEEN_TTL_DAYS = 30                       # hashed ids only (stop-at-seen)
REQUESTS_TTL_DAYS = 30
JUDGEMENTS_TTL_DAYS = 90                 # our own judgement, not eBay content
PHOTO_TTL_DAYS = 1
VINTED_REF_MAX_AGE_H = 20                # refresh the read-only copy of the Vinted database when older than this
VINTED_REF_MAX_STALE_DAYS = 7            # a failed refresh may use an older copy only up to this
WORKER_TIMEOUT_S = 600                   # E4b: 4374 titles took 84 s idle and > 180 s on a busy PC

# (destination, account) -> limits. WHY a cap: alerts for everything train the owner to stop reading them.
TARGETS = {("telegram", "owner"): {"weekly_cap": WEEKLY_CAP}}
DENIED_TARGETS = set()


# ---- checks
def check_env_keys(env_keys):
    """H: the .env may hold only the app keyset, Telegram and the path of vinted-deals. A user token would mean access to an eBay account."""
    bad = sorted(k for k in env_keys if not re.match(ENV_ALLOWED_PATTERN, k))
    return None if not bad else f"the .env holds keys that are not allowed ({', '.join(bad)}) - only EBAY_CLIENT_ID, EBAY_CLIENT_SECRET, TELEGRAM_*, VINTED_DEALS_ROOT; no user token, ever"


def check_not_blocked(last_block_ts, now=None):
    if last_block_ts is None:
        return None
    left = last_block_ts + BLOCK_PAUSE_H * 3600 - (now if now is not None else time.time())
    return None if left <= 0 else f"eBay refused us (429) recently - pausing another {left / 3600:.1f} h, never retrying into a ban"


def check_daily_cap(used_today, cap=None):
    cap = DAILY_CALL_CAP if cap is None else cap          # read at call time: a test lowers the cap, the code never does
    return None if used_today < cap else f"the eBay call cap of the day is spent ({used_today} of {cap})"


def check_country(country):
    return None if country in COUNTRIES_ALLOWED else f"seller country {country!r} is not allowed (PLAN 7 H5: only {', '.join(COUNTRIES_ALLOWED)})"


def check_currency(currency):
    return None if currency == "EUR" else f"currency {currency!r} is not EUR (H5)"


def check_warnings(data):
    """H6: a search answer with `warnings` is rejected whole - an unsupported filter does not fail, it silently returns the wrong market."""
    w = data.get("warnings") if isinstance(data, dict) else None
    if not w:
        return None
    ids = ",".join(str(x.get("errorId")) for x in w if isinstance(x, dict))
    return f"the answer carries warnings (errorId {ids or '?'}) - rejected whole (H6)"


def landed(price, shipping, import_charges=0.0):
    """price + shipping to Greece + import charges (the total the buyer really pays)."""
    return round(price + shipping + (import_charges or 0.0), 2)


def resale_of(ref, p40=None):
    """What a resale is expected to close at: the Vinted median x SALE_HAIRCUT, but never above the 40th percentile of the asking prices
    (O4, review 19-11: no sold data exists, ~2 % of watches leave a Vinted panel as 'probably sold' in 3 weeks; the median is optimistic)."""
    r = ref * SALE_HAIRCUT
    return round(min(r, p40) if p40 else r, 2)


def profit_of(resale, landed_eur):
    return round(resale - landed_eur - RISK_BUFFER_EUR, 2)


def margin_of(profit, landed_eur):
    return round(profit / landed_eur, 4) if landed_eur > 0 else 0.0


def auction_cost(bid, shipping, import_charges=0.0):
    """What an auction is expected to cost: the current bid grows by AUCTION_UPLIFT before it ends."""
    return landed(bid * AUCTION_UPLIFT, shipping, import_charges)


def max_bid(resale, shipping, import_charges=0.0):
    """The highest winning bid that still leaves a 50 % margin ON LANDED: profit/landed >= 0.5 <=> landed <= (resale - buffer) / 1.5, so
    Y = (resale - RISK_BUFFER) / 1.5 - shipping - import (E2: corrects PLAN 5.2, whose formula gave ~46 %)."""
    return max(0.0, round((resale - RISK_BUFFER_EUR) / AUCTION_TARGET_MARGIN - shipping - (import_charges or 0.0), 2))


def pre_gate(profit, margin):
    return profit >= PRE_MIN_PROFIT and margin >= PRE_MIN_MARGIN


def check_schedule(slots):
    """None when config/schedule.json is valid: {"slots": {"<hour>": ["new", "auction"]}}."""
    if not isinstance(slots, dict) or not slots:
        return "schedule: no slots"
    for h, modes in slots.items():
        if not str(h).isdigit() or not 0 <= int(h) <= 23:
            return f"schedule: hour {h!r} must be 0-23"
        if not isinstance(modes, list) or not modes or any(m not in ("new", "auction") for m in modes):
            return f"schedule: modes of {h!r} must be a non-empty list of 'new' / 'auction'"
    return None


def elite_gate(c, j, niche_cfg_max_fake, fresh, now=None):
    """The whole elite gate of PLAN 7 on one candidate dict `c` (landed/profit already recomputed from the fresh getItem), the judge's answer `j`
    (rekeyed candidate fields are in `c`), the niche/brand fake-risk ceiling and the fresh facts {"available", "days", "feedback"}.
    Returns (ok, [reasons it failed]). Pure: no I/O."""
    why = []
    if c.get("ref_level") not in ELITE_LEVELS:
        why.append("reference is not model/type level")
    if c.get("ref_low"):
        why.append("reference is low-confidence")
    if (c.get("ref_sellers") or 0) < ELITE_MIN_REF_SELLERS:
        why.append(f"only {c.get('ref_sellers') or 0} ref_sellers behind the reference")
    if (c.get("profit") or 0) < ELITE_MIN_PROFIT or (c.get("margin") or 0) < ELITE_MIN_MARGIN:
        why.append("profit/margin below the elite bar")
    if c.get("shipping") is None or c["shipping"] > MAX_SHIPPING_EUR:
        why.append("shipping above the limit")
    if (c.get("landed") or 1e9) > MAX_LANDED_EUR:
        why.append("landed above the limit")
    checked = c.get("checked_ts")
    if checked and (now if now is not None else time.time()) - checked > FRESH_MAX_AGE_S:
        why.append("the fresh check is older than 6 h")                    # Y2: H2 written as a check, not only as a habit of the run order
    if not fresh or not fresh.get("available"):
        why.append("no fresh getItem confirmation" + (f" ({fresh['why']})" if fresh and fresh.get("why") else ""))
    elif fresh.get("days") is not None and fresh["days"] > MAX_DELIVERY_DAYS:
        why.append("delivery estimate too long")
    if not j or j.get("verdict") != "deal" or j.get("kind") != "item":
        why.append("judge: not a deal / not a whole item")
    else:
        fake = j.get("fake_risk")
        ceiling = niche_cfg_max_fake if niche_cfg_max_fake is not None else FAKE_RISK_MAX
        if fake is None or fake > ceiling:
            why.append("fake risk above the ceiling")
        ref = c.get("ref") or 0
        if ref and c.get("price", 1e9) < DEEP_DISCOUNT * ref and (fake is None or fake > FAKE_RISK_DEEP_DISCOUNT):
            why.append("price under 25 % of the reference with fake risk > 0.05")
    fb = (fresh or {}).get("feedback")
    if fb is None or fb < MIN_FEEDBACK:
        why.append("low-reputation filter (memory only)")
    return (not why), why


# ---- publication checks (kit: the Telegram text leaves through the gatekeeper)
def target_id(destination, account):
    return f"{destination}/{account}"


def check_target(destination, account):
    if (destination, account) in DENIED_TARGETS or (destination, None) in DENIED_TARGETS:
        return f"the target {target_id(destination, account)} is on the never-use list"
    if (destination, account) not in TARGETS:
        return f"the target {target_id(destination, account)} is not known (rules.TARGETS) - limits that are not written down are not guessed"
    return None


def weekly_cap(destination, account):
    return TARGETS[(destination, account)]["weekly_cap"]


def check_name(name):
    return None if re.match(NAME_PATTERN, name) else f"the file name {name!r} does not match {NAME_PATTERN}"


def check_size(n_bytes):
    if n_bytes <= 0:
        return "the file is empty"
    return None if n_bytes <= MAX_BYTES else f"the file has {n_bytes} bytes, the limit is {MAX_BYTES}"


def check_duplicate(same_content_elsewhere):
    return "the same content is already published (or may have been) on this destination - a duplicate" if same_content_elsewhere else None


def check_week(used, cap):
    return None if used < cap else f"weekly cap reached ({used} of {cap})"


def digest_of(data):
    return hashlib.sha256(data).hexdigest()


def idempotency_key(destination, account, digest):
    return hashlib.sha256(f"{destination}|{account}|{digest}".encode("utf-8")).hexdigest()[:16]


def week_start(now=None):
    """Monday 00:00 local time of the week `now` is in (epoch seconds)."""
    import datetime
    d = datetime.date.fromtimestamp(now if now is not None else time.time())
    return time.mktime((d - datetime.timedelta(days=d.weekday())).timetuple())


class WeeklyCap:
    """Weekly-cap guard (kit): used = |ids the store shows| + |own approvals not shown yet|; an unreadable count keeps the last known one."""

    def __init__(self, cap, count_fn, refresh_s=30.0, refresh_n=25):
        self.cap, self.count_fn, self.refresh_s, self.refresh_n = cap, count_fn, refresh_s, refresh_n
        self.ids, self.start, self.own = frozenset(), 0.0, {}
        self.read_at, self.since, self.known, self.error = None, 0, False, None

    def _read(self):
        self.read_at, self.since = time.monotonic(), 0
        try:
            start, ids = self.count_fn()
            self.start, self.ids, self.known, self.error = float(start), frozenset(ids), True, None
            self.own = {i: t for i, t in self.own.items() if i not in self.ids and t >= self.start}
        except Exception as e:
            self.error = f"{type(e).__name__}: {str(e)[:100]}"

    def used(self, item_id, again=False):
        now = time.monotonic()
        if self.read_at is None or now - self.read_at >= self.refresh_s or self.since >= self.refresh_n \
                or (again and (self.since or now - self.read_at >= 1.0)):
            self._read()
        return len(self.ids) + len(self.own) - (1 if item_id in self.ids or item_id in self.own else 0)

    def allow(self, item_id):
        used = self.used(item_id)
        if not self.known:
            return f"the weekly count could not be read yet [{self.error}] - refused (fail closed)"
        if used >= self.cap:
            used = self.used(item_id, again=True)
            if used >= self.cap:
                return check_week(used, self.cap) + (f" [count last read with error: {self.error}]" if self.error else "")
        if item_id not in self.ids:
            self.own.setdefault(item_id, time.time())
        self.since += 1
        return None
