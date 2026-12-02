"""State schema (PLAN 6), purge TTLs (H2), no seller field anywhere (H1), the call ledger, publications, outcomes."""
import os
import re
import time
import unittest

import helpers


class StateTests(helpers.EbaySandboxCase):
    def test_schema_tables_and_candidate_columns_are_the_plan(self):
        conn = self.fresh_db()
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertEqual(tables, {"meta", "events", "requests", "seen", "pair_seen", "candidates", "judgements", "outcomes", "publications", "notified"})
        cols = [r[1] for r in conn.execute("PRAGMA table_info(candidates)")]
        self.assertEqual(cols, ["key", "item_id", "fetched_ts", "niche", "query", "country", "title", "price", "shipping", "shipping_type", "import_charges",
                                "landed", "buying", "bid", "bid_count", "end_ts", "condition_id", "category_id", "image_url", "url", "model_key", "ref",
                                "ref_p40", "ref_n", "ref_sellers", "ref_level", "ref_low", "profit", "margin", "stage", "checked_ts"])
        out_cols = [r[1] for r in conn.execute("PRAGMA table_info(outcomes)")]
        self.assertEqual(out_cols, ["key", "ts", "niche", "model_key", "country", "landed", "profit_est", "margin_est", "status", "bought_eur", "sold_eur", "sold_ts"])
        self.assertNotIn("title", out_cols)
        self.assertNotIn("url", out_cols)
        for t in tables:
            for c in (r[1] for r in conn.execute(f"PRAGMA table_info({t})")):
                self.assertFalse(re.search(r"(?i)username|feedback|^seller", c), (t, c))

    def test_hash_id_is_sha256_16(self):
        import hashlib
        self.assertEqual(self.state.hash_id("v1|9000000001|0"), hashlib.sha256(b"v1|9000000001|0").hexdigest()[:16])

    def test_upsert_stores_only_columns_never_transient_or_seller(self):
        conn = self.fresh_db()
        c = {"key": "k1", "item_id": "v1|1|0", "niche": "watches", "title": "T", "price": 1.0, "shipping": 1.0, "landed": 2.0, "buying": "FIXED",
             "_transient": {"feedback": 98765}, "seller": {"username": "bob"}, "feedbackScore": 5}
        self.state.upsert_candidate(conn, c)
        conn.close()
        self.assertEqual(helpers.scan_tree(self.sb.path("state")), [])
        self.assertNotIn(b"98765", open(self.sb.path("state", "ebay.sqlite"), "rb").read())

    def test_purge_ttls(self):
        conn = self.fresh_db()
        now = 1_800_000_000.0
        base = {"niche": "n", "title": "t", "price": 1.0, "shipping": 1.0, "landed": 2.0, "buying": "FIXED"}
        self.state.upsert_candidate(conn, dict(base, key="old", item_id="a", fetched_ts=now - 25 * 3600), now)
        self.state.upsert_candidate(conn, dict(base, key="young", item_id="b", fetched_ts=now - 23 * 3600), now)
        self.state.upsert_candidate(conn, dict(base, key="ended", item_id="c", fetched_ts=now - 3600, end_ts=now - 10, buying="AUCTION"), now)
        self.state.upsert_candidate(conn, dict(base, key="ending", item_id="d", fetched_ts=now - 3600, end_ts=now + 600, buying="AUCTION"), now)
        for k, age in (("s_old", 31), ("s_new", 29)):
            conn.execute("INSERT INTO seen VALUES (?,?,?)", (k, now - age * 86400, now - age * 86400))
        for age in (31, 29):
            conn.execute("INSERT INTO requests (ts, kind, status) VALUES (?, 'search', 200)", (now - age * 86400,))
        for age in (91, 89):
            conn.execute("INSERT INTO judgements (key, ts, verdict) VALUES ('k', ?, 'no')", (now - age * 86400,))
        photos = self.sb.path("state", "photos")
        old_day = time.strftime("%Y%m%d", time.localtime(now - 2 * 86400))
        yesterday = time.strftime("%Y%m%d", time.localtime(now - 86400))       # Y1: kept ~48 h before the review of 19-11
        new_day = time.strftime("%Y%m%d", time.localtime(now))
        for d in (old_day, yesterday, new_day):
            os.makedirs(os.path.join(photos, d), exist_ok=True)
        html = self.sb.path("state", "deals.html")
        with open(html, "w") as f:
            f.write("x")
        os.utime(html, (now - 30 * 3600, now - 30 * 3600))
        n = self.state.purge(conn, now)
        self.assertEqual(n, 2)
        self.assertEqual({r[0] for r in conn.execute("SELECT key FROM candidates")}, {"young", "ending"})
        self.assertEqual({r[0] for r in conn.execute("SELECT key FROM seen")}, {"s_new"})
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0], 1)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM judgements").fetchone()[0], 1)
        self.assertFalse(os.path.exists(os.path.join(photos, old_day)))
        self.assertFalse(os.path.exists(os.path.join(photos, yesterday)))
        self.assertTrue(os.path.exists(os.path.join(photos, new_day)))
        self.assertFalse(os.path.exists(html))

    def test_ledger_counts_browse_calls_not_tokens(self):
        conn = self.fresh_db()
        self.state.record_request(conn, "token", "", "oauth")
        r = self.state.record_request(conn, "search", "DE", "q")
        self.state.finish_request(conn, r, 200)
        self.assertEqual(self.state.calls_today(conn), 1)
        self.assertEqual(self.state.calls_today(conn, kind="item"), 0)

    def test_publication_lifecycle(self):
        conn = self.fresh_db()
        self.state.record_intent(conn, "k", "ebay_20261119_100000_1.txt", "d", "telegram", "owner")
        with self.assertRaises(self.state.Duplicate):
            self.state.record_intent(conn, "k", "n", "d", "telegram", "owner")
        self.assertEqual(len(self.state.uncertain(conn)), 1)
        self.state.confirm(conn, "k", "m1")
        self.assertEqual(self.state.used_since(conn, "telegram", "owner", 0), 1)
        self.assertEqual(self.state.digests_on(conn, "telegram"), {"d"})

    def test_outcomes_hold_our_numbers_only(self):
        conn = self.fresh_db()
        self.state.record_outcome_sent(conn, {"key": "k", "niche": "watches", "model_key": "watches|seiko|SNK809", "country": "DE", "landed": 54.89,
                                              "profit": 59.1, "margin": 1.07, "title": "SECRET TITLE", "url": "http://x"})
        self.state.resolve_outcome(conn, "k", "bought", bought=50.0)
        self.state.resolve_outcome(conn, "k", "sold", sold=120.0)
        row = conn.execute("SELECT status, bought_eur, sold_eur FROM outcomes").fetchone()
        self.assertEqual(row, ("sold", 50.0, 120.0))
        with self.assertRaises(self.state.StateError):
            self.state.resolve_outcome(conn, "nope", "skipped")
        conn.close()
        self.assertNotIn(b"SECRET TITLE", open(self.sb.path("state", "ebay.sqlite"), "rb").read())


if __name__ == "__main__":
    helpers.main()
