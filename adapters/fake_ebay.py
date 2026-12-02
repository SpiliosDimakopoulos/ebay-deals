"""adapters/fake_ebay.py - the fake outside world for the tests (HARD RULE 12: tests never touch the network).

A FakeEbay instance is an `http(method, url, headers, data, timeout) -> (status, text)` callable for EbaySource. It answers the token request,
search pages and getItem from sanitized fixtures (tests/fixtures: no seller block, fake item ids). It records every call (path + filter + whether
the two eBay headers were right) so a test can assert what the code asked. `inject_seller` adds a seller block to ITEMS AT SERVE TIME, in memory
only, so a test can prove the adapter strips it (the fixtures on disk never contain one).
"""
import copy
import json
import urllib.parse


class FakeEbay:
    def __init__(self, pages=None, items=None, inject_seller=None, status=None, warn=None):
        """pages: {(q, country, mode): [page dict, ...]} (page n = n-th request of that key); a missing key answers an empty page.
        items: {itemId: getItem dict}. status: {"search": 429} makes every search answer that status. warn: set of (q, country) answered with warnings."""
        self.pages, self.items, self.inject_seller = pages or {}, items or {}, inject_seller
        self.status, self.warn = status or {}, set(warn or ())
        self.calls, self.token_requests, self._n = [], 0, {}

    def __call__(self, method, url, headers, data=None, timeout=30):
        u = urllib.parse.urlparse(url)
        if u.path.endswith("/oauth2/token"):
            self.token_requests += 1
            return 200, json.dumps({"access_token": "fake-token", "expires_in": 7200, "token_type": "Application Access Token"})
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        right_headers = headers.get("X-EBAY-C-MARKETPLACE-ID") == "EBAY_DE" and headers.get("X-EBAY-C-ENDUSERCTX") == "contextualLocation=country%3DGR%2Czip%3D10431"
        if u.path.endswith("/item_summary/search"):
            flt = q.get("filter", "")
            country = (flt.split("itemLocationCountry:")[1].split(",")[0] if "itemLocationCountry:" in flt else "")
            mode = "auction" if "AUCTION" in flt else "new"
            self.calls.append({"kind": "search", "q": q.get("q"), "country": country, "mode": mode, "filter": flt, "sort": q.get("sort"), "limit": q.get("limit"),
                               "offset": q.get("offset"), "headers_ok": right_headers, "params": sorted(q)})
            if "search" in self.status:
                return self.status["search"], json.dumps({"errors": [{"errorId": 2001, "message": "rate limit"}]} if self.status["search"] == 429 else {})
            if (q.get("q"), country) in self.warn:
                return 200, json.dumps({"total": 200, "itemSummaries": [], "warnings": [{"errorId": 12519, "message": "filter not supported"}]})
            key = (q.get("q"), country, mode)
            n = self._n[key] = self._n.get(key, -1) + 1
            lst = self.pages.get(key) or []
            page = copy.deepcopy(lst[n]) if n < len(lst) else {"total": 0, "itemSummaries": []}
            if self.inject_seller:
                for it in page.get("itemSummaries", []):
                    it["seller"] = dict(self.inject_seller)
            return 200, json.dumps(page)
        item_id = urllib.parse.unquote(u.path.rsplit("/item/", 1)[-1])
        self.calls.append({"kind": "item", "item_id": item_id, "headers_ok": right_headers})
        if "item" in self.status:
            return self.status["item"], "{}"
        it = self.items.get(item_id)
        if it is None:
            return 404, json.dumps({"errors": [{"errorId": 11001, "message": "not found"}]})
        it = copy.deepcopy(it)
        if self.inject_seller:
            it["seller"] = dict(self.inject_seller)
        return 200, json.dumps(it)
