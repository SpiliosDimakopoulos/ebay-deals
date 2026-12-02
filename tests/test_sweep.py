"""core/sweep.py: the plan, the filter string (H6), stop-at-seen, pagination, code-side filters, rejected pages, Blocked."""
import copy
import json
import unittest

import helpers


class SweepTests(helpers.EbaySandboxCase):
    Q = {"q": "seiko 5", "niche": "watches", "max_price": 250, "auctions": True, "exclude_title": ["strap", "armband", "ersatzteil"], "slots": "all"}
    NOW = 1_800_000_000.0

    def src(self, fake, conn, **kw):
        return self.ebay_source.EbaySource(conn, http=fake, sleep=lambda s: None, guard=lambda kind: None, now=lambda: self.NOW, **kw)

    def pages(self):
        return {("seiko 5", "DE", "new"): [helpers.fixture("search_de_seiko5.json")]}

    def test_plan_has_126_new_and_126_auction_pairs(self):
        qs, cs = self.value.load_queries(), self.value.load_countries()
        self.assertEqual(len(qs), 14)
        self.assertEqual(len(self.sweep.plan_slot(qs, cs, ["new"])), 14 * 9)
        self.assertEqual(len(self.sweep.plan_slot(qs, cs, ["auction"])), 14 * 9)           # only the watch queries have auctions: true
        both = len(self.sweep.plan_slot(qs, cs, ["new", "auction"]))
        self.assertEqual(both, 126 + 126)
        self.assertLess(both, self.rules.SLOT_CALL_CAP)                                    # E5: a slot with both modes fits its cap ...
        self.assertLess(6 * both, self.rules.DAILY_CALL_CAP)                               # ... and six of them fit the day

    def test_query_slots_restrict_hours(self):
        q = dict(self.Q, slots=[20])
        self.assertEqual(self.sweep.plan_slot([q], ["DE"], ["new"], hour=8), [])
        self.assertEqual(len(self.sweep.plan_slot([q], ["DE"], ["new"], hour=20)), 1)

    def test_filter_is_one_country_and_never_a_region(self):
        for mode in ("new", "auction"):
            p = self.sweep.search_params(self.Q, "IT", mode, self.NOW)
            self.assertIn("deliveryCountry:GR", p["filter"])
            self.assertIn("itemLocationCountry:IT", p["filter"])
            self.assertNotIn("Region", json.dumps(p))
            self.assertNotIn("itemLocationCountry:IT,itemLocationCountry", p["filter"])
        a = self.sweep.search_params(self.Q, "IT", "auction", self.NOW)
        self.assertIn("buyingOptions:{AUCTION}", a["filter"])
        self.assertIn("itemEndDate:[..2027-01-15T12:", a["filter"])       # now + 4 h
        self.assertEqual((a["sort"], self.sweep.search_params(self.Q, "IT", "new", self.NOW)["sort"]), ("endingSoonest", "newlyListed"))

    def test_sweep_applies_the_code_side_filters(self):
        fake = self.fake_ebay.FakeEbay(self.pages())
        conn = self.fresh_db()
        fresh, stats = self.sweep.run_sweep(conn, self.src(fake, conn), [(self.Q, "DE", "new")], self.NOW)
        titles = [c["title"] for c in fresh]
        self.assertEqual(titles, ["Seiko 5 SNK809 Automatik Herren Uhr Edelstahl", "Seiko 5 SNKE01 Automatik Uhr"])       # fixed price + the auction
        self.assertEqual(stats["dropped"], {"exclude_title": 1, "shipping": 1, "currency": 1, "no shipping cost": 1, "country": 1})
        self.assertEqual((stats["calls"], stats["pages"], stats["items"], stats["accepted"]), (1, 1, 7, 2))
        self.assertTrue(all(c["niche"] == "watches" and c["query"] == "seiko 5" for c in fresh))

    def test_console_query_drops_game_only_titles(self):
        q = {"q": "nintendo 3ds", "niche": "gaming", "exclude_unless": {"pattern": ["spiel", "jeu", "juego"], "unless": [r"\w*konsole", "console", "consola", "bundle"]}}
        c = {"shipping": 5.0, "landed": 40.0, "price": 35.0}
        self.assertEqual(self.sweep.accept(dict(c, title="JUEGO SUPER MARIO 3D LAND NINTENDO 3DS"), q), (False, "exclude_unless"))
        self.assertEqual(self.sweep.accept(dict(c, title="Nintendo 3DS Konsole + 2 Spiele"), q), (True, None))
        self.assertEqual(self.sweep.accept(dict(c, title="Nintendo 3DS XL blau"), q), (True, None))

    def test_stop_at_seen_second_sweep_finds_nothing_new(self):
        pages = {("seiko 5", "DE", "new"): [helpers.fixture("search_de_seiko5.json")] * 2}
        fake = self.fake_ebay.FakeEbay(pages)
        conn = self.fresh_db()
        self.sweep.run_sweep(conn, self.src(fake, conn), [(self.Q, "DE", "new")], self.NOW)
        fresh, stats = self.sweep.run_sweep(conn, self.src(fake, conn), [(self.Q, "DE", "new")], self.NOW + 3600)
        self.assertEqual((fresh, stats["new"]), ([], 0))
        self.assertEqual(len(fake.calls), 2)                              # one page each, no extra pages

    def synthetic(self, n, start):
        base = helpers.fixture("search_de_seiko5.json")["itemSummaries"][0]
        items = []
        for i in range(n):
            it = copy.deepcopy(base)
            it["itemId"] = f"v1|{start + i}|0"
            items.append(it)
        return {"total": 600, "itemSummaries": items, "next": "https://x"}

    def test_pagination_only_while_every_listing_was_new_and_capped(self):
        pages = {("seiko 5", "DE", "new"): [self.synthetic(200, 1000), self.synthetic(200, 2000), self.synthetic(200, 3000), self.synthetic(200, 4000)]}
        fake = self.fake_ebay.FakeEbay(pages)
        conn = self.fresh_db()
        fresh, stats = self.sweep.run_sweep(conn, self.src(fake, conn), [(self.Q, "DE", "new")], self.NOW)
        self.assertEqual(len(fake.calls), 3)                              # MAX_PAGES_FIRST_RUN = 3
        self.assertEqual([c["offset"] for c in fake.calls], ["0", "200", "400"])
        self.assertEqual(len(fresh), 600)

    def test_pagination_stops_at_the_first_known_listing(self):
        conn = self.fresh_db()
        p1 = self.synthetic(200, 1000)
        self.state.mark_pair_seen(conn, "seiko 5|DE|new", self.state.hash_id("v1|1100|0"), self.NOW - 100)   # the 101st listing is known to this pair
        fake = self.fake_ebay.FakeEbay({("seiko 5", "DE", "new"): [p1, self.synthetic(200, 2000)]})
        fresh, stats = self.sweep.run_sweep(conn, self.src(fake, conn), [(self.Q, "DE", "new")], self.NOW)
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(len(fresh), 100)

    def test_overlapping_queries_do_not_stop_each_other(self):
        """O1 (review 19-11): 'tissot' must not stop at a listing 'tissot prx' saw first in the same sweep, and must still value the rest once."""
        conn = self.fresh_db()
        q2 = dict(self.Q, q="seiko automatic")
        shared = self.synthetic(5, 1000)
        own = self.synthetic(5, 5000)
        p2 = {"total": 10, "itemSummaries": shared["itemSummaries"][:2] + own["itemSummaries"], "next": None}
        fake = self.fake_ebay.FakeEbay({("seiko 5", "DE", "new"): [shared], ("seiko automatic", "DE", "new"): [p2]})
        fresh, stats = self.sweep.run_sweep(conn, self.src(fake, conn), [(self.Q, "DE", "new"), (q2, "DE", "new")], self.NOW)
        self.assertEqual(len(fresh), 10)                                  # 5 shared (valued once) + 5 only under the second query
        self.assertEqual(sorted({c["query"] for c in fresh}), ["seiko 5", "seiko automatic"])
        fresh2, _ = self.sweep.run_sweep(conn, self.src(fake, conn), [(self.Q, "DE", "new"), (q2, "DE", "new")], self.NOW + 3600)
        self.assertEqual(fresh2, [])                                       # next sweep: both pairs stop at their own first known listing
        rows = conn.execute("SELECT detail FROM requests WHERE kind = 'search' ORDER BY rowid").fetchall()
        self.assertEqual(json.loads(rows[0][0]), {"items": 5, "new": 5})   # Y5: the ledger row says what the page brought

    def test_candidates_are_stored_during_the_sweep_and_a_network_error_skips_only_that_pair(self):
        """O2: an item is stored before it is marked seen; a RuntimeError (timeout) is not the end of the run."""
        conn = self.fresh_db()
        fake = self.fake_ebay.FakeEbay(self.pages())
        src = self.src(fake, conn)
        real = src.search

        def flaky(params, country="", kind="search"):
            if country == "IT":
                raise RuntimeError("eBay request failed (URLError)")
            return real(params, country, kind)
        src.search = flaky
        fresh, stats = self.sweep.run_sweep(conn, src, [(self.Q, "IT", "new"), (self.Q, "DE", "new")], self.NOW)
        self.assertEqual((stats["rejected_pages"], len(fresh)), (1, 2))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM candidates").fetchone()[0], 2)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM events WHERE type = 'page_failed'").fetchone()[0], 1)

    def test_max_pages_one_means_one_page(self):
        fake = self.fake_ebay.FakeEbay({("seiko 5", "DE", "new"): [self.synthetic(200, 1000), self.synthetic(200, 2000)]})
        conn = self.fresh_db()
        self.sweep.run_sweep(conn, self.src(fake, conn), [(self.Q, "DE", "new")], self.NOW, max_pages=1)
        self.assertEqual(len(fake.calls), 1)

    def test_a_page_with_warnings_is_rejected_and_the_sweep_goes_on(self):
        fake = self.fake_ebay.FakeEbay(self.pages(), warn={("seiko 5", "IT")})
        conn = self.fresh_db()
        plan = [(self.Q, "IT", "new"), (self.Q, "DE", "new")]
        fresh, stats = self.sweep.run_sweep(conn, self.src(fake, conn), plan, self.NOW)
        self.assertEqual(stats["rejected_pages"], 1)
        self.assertEqual(len(fresh), 2)                                    # DE still worked
        ev = conn.execute("SELECT type, detail FROM events WHERE type = 'page_rejected'").fetchall()
        self.assertEqual(len(ev), 1)
        self.assertIn("12519", ev[0][1])

    def test_blocked_ends_the_whole_sweep(self):
        fake = self.fake_ebay.FakeEbay(self.pages(), status={"search": 429})
        conn = self.fresh_db()
        fresh, stats = self.sweep.run_sweep(conn, self.src(fake, conn), [(self.Q, "DE", "new"), (self.Q, "IT", "new")], self.NOW)
        self.assertEqual(fresh, [])
        self.assertIn("429", stats["stopped"])
        self.assertEqual(len(fake.calls), 1)

    def test_auction_mode_looks_again_at_a_known_auction(self):
        pages = {("seiko 5", "DE", "auction"): [helpers.fixture("search_de_seiko5.json")] * 2}
        fake = self.fake_ebay.FakeEbay(pages)
        conn = self.fresh_db()
        f1, _ = self.sweep.run_sweep(conn, self.src(fake, conn), [(self.Q, "DE", "auction")], self.NOW)
        f2, _ = self.sweep.run_sweep(conn, self.src(fake, conn), [(self.Q, "DE", "auction")], self.NOW + 3600)
        self.assertEqual(len(f1), len(f2))
        self.assertTrue(len(f2) > 0)


if __name__ == "__main__":
    helpers.main()
