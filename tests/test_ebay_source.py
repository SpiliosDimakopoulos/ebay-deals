"""adapters/ebay_source.py: headers, ledger BEFORE the call, seller stripping, warnings (H6), 429 pause, call caps (H4), token only in memory."""
import json
import unittest

import helpers

SELLER = {"username": "bob_the_seller", "feedbackScore": 120, "feedbackPercentage": "99.5", "sellerAccountType": "PRIVATE"}


class SourceTests(helpers.EbaySandboxCase):
    def source(self, fake, conn=None, **kw):
        conn = conn or self.fresh_db()
        return self.ebay_source.EbaySource(conn, http=fake, sleep=lambda s: None, **kw), conn

    def page(self):
        return {("seiko 5", "DE", "new"): [helpers.fixture("search_de_seiko5.json")]}

    PARAMS = {"q": "seiko 5", "filter": "deliveryCountry:GR,itemLocationCountry:DE", "sort": "newlyListed", "limit": 200, "_mode": "new"}

    def test_headers_and_one_token_per_source(self):
        fake = self.fake_ebay.FakeEbay(self.page())
        src, _ = self.source(fake)
        src.search(self.PARAMS, "DE")
        src.search(self.PARAMS, "DE")
        self.assertEqual(fake.token_requests, 1)
        self.assertTrue(all(c["headers_ok"] for c in fake.calls))
        self.assertNotIn("_mode", fake.calls[0]["params"])          # our own bookkeeping key is never sent

    def test_ledger_row_exists_before_the_http_call(self):
        seen = {}
        inner = self.fake_ebay.FakeEbay(self.page())

        def spy(method, url, headers, data=None, timeout=30):
            if "item_summary" in url:
                seen["rows"] = conn.execute("SELECT kind, country, query, status FROM requests WHERE kind = 'search'").fetchall()
            return inner(method, url, headers, data, timeout)
        src, conn = self.source(spy)
        src.search(self.PARAMS, "DE")
        self.assertEqual(seen["rows"], [("search", "DE", "seiko 5|new", 0)])      # status 0 = not answered yet
        self.assertEqual(conn.execute("SELECT status FROM requests WHERE kind = 'search'").fetchone()[0], 200)

    def test_the_seller_block_never_leaves_the_adapter(self):
        fake = self.fake_ebay.FakeEbay(self.page(), items={"v1|9000000001|0": helpers.fixture("item_9000000001.json")}, inject_seller=SELLER)
        src, conn = self.source(fake)
        res = src.search(self.PARAMS, "DE")
        text = json.dumps(res)
        self.assertNotIn("bob_the_seller", text)
        self.assertNotIn("sellerAccountType", text)
        self.assertNotIn('"seller"', text)
        self.assertEqual(res["items"][0]["_transient"], {"feedback": 120, "account_type": "PRIVATE"})
        item = src.get_item("v1|9000000001|0")
        self.assertNotIn("bob_the_seller", json.dumps(item))
        self.assertEqual(item["_transient"]["feedback"], 120)
        conn.close()
        self.assertEqual(helpers.scan_tree(self.sb.path("state")), [])

    def test_warnings_reject_the_whole_page(self):
        fake = self.fake_ebay.FakeEbay(self.page(), warn={("seiko 5", "DE")})
        src, conn = self.source(fake)
        with self.assertRaises(self.ebay_source.PageRejected) as cm:
            src.search(self.PARAMS, "DE")
        self.assertIn("12519", str(cm.exception))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM requests WHERE kind = 'search'").fetchone()[0], 1)    # the failed call is in the ledger

    def test_429_blocks_and_the_gatekeeper_then_pauses_24h(self):
        fake = self.fake_ebay.FakeEbay(self.page(), status={"search": 429})
        src, conn = self.source(fake)
        with self.assertRaises(self.ports.Blocked):
            src.search(self.PARAMS, "DE")
        why = self.gatekeeper.collect_refusal()
        self.assertIn("pausing", why)
        src2, _ = self.source(self.fake_ebay.FakeEbay(self.page()), conn=conn)
        with self.assertRaises(self.ports.Blocked):                    # a second source (a later run) is refused by the guard
            src2.search(self.PARAMS, "DE")
        self.assertIsNone(self.gatekeeper.collect_refusal(now=__import__("time").time() + 25 * 3600))

    def test_daily_cap_is_enforced(self):
        old = self.rules.DAILY_CALL_CAP
        self.rules.DAILY_CALL_CAP = 3
        try:
            fake = self.fake_ebay.FakeEbay(self.page())
            src, conn = self.source(fake)
            for _ in range(3):
                src.search(self.PARAMS, "DE")
            with self.assertRaises(self.ports.Blocked) as cm:
                src.search(self.PARAMS, "DE")
            self.assertIn("cap of the day", str(cm.exception))
            self.assertEqual(len(fake.calls), 3)
        finally:
            self.rules.DAILY_CALL_CAP = old

    def test_per_run_cap_is_enforced(self):
        fake = self.fake_ebay.FakeEbay(self.page())
        src, _ = self.source(fake, max_calls=2)
        src.search(self.PARAMS, "DE")
        src.search(self.PARAMS, "DE")
        with self.assertRaises(self.ports.Blocked):
            src.search(self.PARAMS, "DE")
        self.assertEqual(len(fake.calls), 2)

    def test_token_and_keys_are_never_written_anywhere(self):
        fake = self.fake_ebay.FakeEbay(self.page())
        src, conn = self.source(fake)
        src.search(self.PARAMS, "DE")
        self.assertIsNotNone(src._token)
        conn.close()
        for d, _dirs, files in __import__("os").walk(self.sb.path("state")):
            for f in files:
                data = open(__import__("os").path.join(d, f), "rb").read()
                self.assertNotIn(b"fake-token", data)
                self.assertNotIn(b"fake-client-secret", data)
                self.assertNotIn(b"fake-client-id", data)

    def test_get_item_404_is_none(self):
        src, _ = self.source(self.fake_ebay.FakeEbay(self.page()))
        self.assertIsNone(src.get_item("v1|1|0"))

    def test_the_adapter_has_no_write_method(self):
        names = [n for n in dir(self.ebay_source.EbaySource) if not n.startswith("_")]
        self.assertEqual(sorted(names), ["get_item", "search", "token"])


if __name__ == "__main__":
    helpers.main()
