"""adapters/ebay_source.py - the ONLY code that talks to eBay (Browse API, read-only). PLAN.md 5.1.

* OAuth client_credentials, scope api_scope; the token lives in MEMORY only (never on disk, never logged).
* Headers always: X-EBAY-C-MARKETPLACE-ID: EBAY_DE and X-EBAY-C-ENDUSERCTX: contextualLocation=country%3DGR%2Czip%3D10431, so that
  shippingCost is the cost to Greece.
* EVERY call (also a failed one, also the token request) is written to the `requests` table BEFORE it is made. Before each Browse call the
  gatekeeper is asked (DAILY_CALL_CAP, 24 h pause after a 429, .env allowlist) and this object's own per-run counter is checked (second,
  independent check). A 429 (or errorId 2001) raises Blocked; the pause then holds for 24 h (the gatekeeper finds the 429 in the table).
* A search answer carrying `warnings` is rejected whole (HARD RULE 6): PageRejected.
* Seller data: the `seller` block (and every top-level key starting with "seller") is removed from every answer. Only the reputation number
  needed for the A6 filter is kept, in the non-persisted `_transient` field of each item. Nothing here logs headers, tokens or keys.
* There is no method that writes anything to eBay (HARD RULE 9).
"""
import base64
import json
import time
import urllib.error
import urllib.parse
import urllib.request

from adapters.ports import Blocked, SourcePort
from core import gatekeeper, rules, settings, state

API = "https://api.ebay.com"
TOKEN_URL = API + "/identity/v1/oauth2/token"
SEARCH_URL = API + "/buy/browse/v1/item_summary/search"
ITEM_URL = API + "/buy/browse/v1/item/"
SCOPE = "https://api.ebay.com/oauth/api_scope"
ENDUSERCTX = f"contextualLocation=country%3DGR%2Czip%3D{rules.ZIP}"


class PageRejected(Exception):
    """The answer was not usable (warnings, bad schema, an HTTP error). The page is dropped whole; the run goes on with other pairs."""

    def __init__(self, msg, status=None):
        super().__init__(msg)
        self.status = status


def urllib_http(method, url, headers, data=None, timeout=30):
    """(status, body text). The default transport; tests inject the fake (adapters/fake_ebay.py). HTTP errors are answers, not exceptions."""
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def strip_seller(obj):
    """(clean copy of an item dict WITHOUT any seller field, transient {"feedback", "account_type"} for in-memory use only)."""
    seller = obj.get("seller") if isinstance(obj.get("seller"), dict) else {}
    transient = {"feedback": seller.get("feedbackScore"), "account_type": seller.get("sellerAccountType")}
    clean = {k: v for k, v in obj.items() if not str(k).lower().startswith("seller")}
    clean["_transient"] = transient
    return clean


class EbaySource(SourcePort):
    def __init__(self, conn, http=None, now=time.time, max_calls=None, guard=None, sleep=time.sleep, pause_s=0.15):
        self.conn, self.http, self.now, self.sleep, self.pause_s = conn, http or urllib_http, now, sleep, pause_s
        self.max_calls = rules.SLOT_CALL_CAP if max_calls is None else max_calls
        self.guard = guard or gatekeeper.collect_refusal      # the independent check before every request
        self.made = 0                                         # Browse calls of THIS run (the adapter's own counter)
        self.last_row = None                                  # ledger row of the last call (the sweep adds its item counts)
        self._token, self._token_exp = None, 0.0

    # ---- token (memory only)
    def token(self):
        if self._token and self.now() < self._token_exp:
            return self._token
        env = settings.env_file()
        cid, secret = env.get("EBAY_CLIENT_ID"), env.get("EBAY_CLIENT_SECRET")
        if not cid or not secret:
            raise Blocked("EBAY_CLIENT_ID / EBAY_CLIENT_SECRET are missing from the .env")
        auth = base64.b64encode(f"{cid}:{secret}".encode()).decode()
        row = state.record_request(self.conn, "token", "", "oauth", now=self.now())          # logged BEFORE the call
        status, body = self.http("POST", TOKEN_URL, {"Authorization": f"Basic {auth}", "Content-Type": "application/x-www-form-urlencoded"},
                                 urllib.parse.urlencode({"grant_type": "client_credentials", "scope": SCOPE}).encode(), 30)
        state.finish_request(self.conn, row, status)
        try:
            data = json.loads(body)
            tok, ttl = data["access_token"], int(data.get("expires_in", 7200))
        except (ValueError, KeyError, TypeError):
            raise Blocked(f"eBay token request failed (HTTP {status})") from None
        self._token, self._token_exp = tok, self.now() + max(60, ttl - 300)
        return tok

    # ---- one logged call
    def _call(self, url, kind, country, query):
        why = self.guard(kind)
        if why:
            raise Blocked(why)
        if self.made >= self.max_calls:
            raise Blocked(f"this run's call limit is reached ({self.made} of {self.max_calls})")
        tok = self.token()
        row = state.record_request(self.conn, kind, country, query, now=self.now())           # logged BEFORE the call
        self.made += 1
        self.last_row = row
        headers = {"Authorization": f"Bearer {tok}", "X-EBAY-C-MARKETPLACE-ID": rules.MARKETPLACE, "X-EBAY-C-ENDUSERCTX": ENDUSERCTX,
                   "Accept": "application/json"}
        try:
            status, body = self.http("GET", url, headers, None, 30)
        except Exception as e:
            state.finish_request(self.conn, row, -1, type(e).__name__)
            raise RuntimeError(f"eBay request failed ({type(e).__name__})") from None
        data = None
        try:
            data = json.loads(body) if body else {}
        except ValueError:
            pass
        rate = isinstance(data, dict) and any(isinstance(e, dict) and e.get("errorId") == 2001 for e in data.get("errors") or [])
        state.finish_request(self.conn, row, 429 if (status == 429 or rate) else status)
        if status == 429 or rate:
            raise Blocked("eBay rate limit (429 / errorId 2001): 24 h pause")
        if self.pause_s:
            self.sleep(self.pause_s)
        if status != 200 or not isinstance(data, dict):
            raise PageRejected(f"HTTP {status}", status)
        return data

    # ---- the two public calls
    def search(self, params, country="", kind="search"):
        """One page: {"items": [clean item dicts with _transient], "total": n, "has_next": bool}. Raises Blocked, PageRejected (warnings, bad answer)."""
        qs = urllib.parse.urlencode({k: v for k, v in params.items() if v not in (None, "") and not k.startswith("_")}, safe=":,[]{}.|", quote_via=urllib.parse.quote)
        data = self._call(SEARCH_URL + "?" + qs, kind, country, f"{params.get('q', '')}|{params.get('_mode', '')}")
        bad = rules.check_warnings(data)
        if bad:
            raise PageRejected(bad)
        items = data.get("itemSummaries") or []
        if not isinstance(items, list):
            raise PageRejected("itemSummaries is not a list")
        return {"items": [strip_seller(i) for i in items if isinstance(i, dict)], "total": data.get("total"), "has_next": bool(data.get("next")),
                "refinement": data.get("refinement")}

    def get_item(self, item_id, kind="item"):
        """The full listing, WITHOUT seller fields (+ `_transient`); None when the listing is gone (404 / 410)."""
        try:
            data = self._call(ITEM_URL + urllib.parse.quote(str(item_id), safe=""), kind, "", "getItem")
        except PageRejected as e:
            if e.status in (404, 410):
                return None
            raise
        return strip_seller(data)
