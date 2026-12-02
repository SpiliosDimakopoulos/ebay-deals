"""tools/probe_categories.py (writes category ids ONLY with --apply) and tools/state_backup.py (a snapshot never carries listing data: H2)."""
import gzip
import importlib
import json
import os
import shutil
import sqlite3
import tempfile
import unittest

import helpers


class ProbeTests(helpers.EbaySandboxCase):
    def setUp(self):
        self.conn = self.fresh_db()
        self.path = self.sb.path("config", "queries.json")
        self.original = open(self.path, "rb").read()
        self.probe = importlib.import_module("probe_categories")

    def tearDown(self):
        with open(self.path, "wb") as f:
            f.write(self.original)

    def fake(self):
        qs = json.loads(self.original)["queries"]
        pages = {(q["q"], "DE", "new"): [{"total": 5, "itemSummaries": [],
                                          "refinement": {"categoryDistributions": [{"categoryId": "111", "categoryName": "small", "matchCount": 3},
                                                                                    {"categoryId": "31387", "categoryName": "Armbanduhren", "matchCount": 90}]}}] for q in qs}
        return self.fake_ebay.FakeEbay(pages)

    def source(self, fake):
        return self.ebay_source.EbaySource(self.conn, http=fake, sleep=lambda s: None, guard=lambda k: None, max_calls=self.rules.PROBE_BUDGET)

    def test_best_category(self):
        self.assertEqual(self.probe.best_category({"categoryDistributions": [{"categoryId": "1", "matchCount": 2}, {"categoryId": "2", "matchCount": 9}]}), ("2", None, 9))
        self.assertIsNone(self.probe.best_category(None))
        self.assertIsNone(self.probe.best_category({"categoryDistributions": []}))

    def test_without_apply_nothing_is_written_and_14_calls_are_made(self):
        fake = self.fake()
        self.assertEqual(self.probe.run(apply=False, source=self.source(fake), path=self.path), 0)
        self.assertEqual(open(self.path, "rb").read(), self.original)
        self.assertEqual(len(fake.calls), 14)
        self.assertTrue(all(c["kind"] == "search" and c["limit"] == "1" and "Region" not in c["filter"] for c in fake.calls))

    def test_with_apply_only_the_category_id_changes(self):
        self.assertEqual(self.probe.run(apply=True, source=self.source(self.fake()), path=self.path), 0)
        new, old = json.load(open(self.path, encoding="utf-8")), json.loads(self.original)
        self.assertTrue(all(q["category_id"] == "31387" for q in new["queries"]))
        for a, b in zip(new["queries"], old["queries"]):
            self.assertEqual({k: v for k, v in a.items() if k != "category_id"}, {k: v for k, v in b.items() if k != "category_id"})

    def test_probe_calls_are_logged_with_kind_probe(self):
        self.probe.run(apply=False, source=self.source(self.fake()), path=self.path)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM requests WHERE kind = 'probe'").fetchone()[0], 14)


class BackupTests(helpers.EbaySandboxCase):
    def test_snapshot_has_no_candidates_but_keeps_the_rest(self):
        conn = self.fresh_db()
        self.state.upsert_candidate(conn, {"key": "k", "item_id": "i", "niche": "n", "title": "LISTING TITLE", "price": 1.0, "shipping": 1.0, "landed": 2.0, "buying": "FIXED"})
        self.state.mark_seen(conn, "abc")
        self.state.record_outcome_sent(conn, {"key": "k", "niche": "n", "model_key": "m", "country": "DE", "landed": 2.0, "profit": 1.0, "margin": 0.5})
        self.state.record_intent(conn, "pk", "ebay_20261119_100000_1.txt", "d", "telegram", "owner")
        sb = importlib.import_module("state_backup")
        snap = sb.snapshot(force=True, quiet=True)
        self.assertTrue(snap and os.path.exists(snap))
        tmp = tempfile.mkdtemp(prefix="snap_")
        try:
            raw = os.path.join(tmp, "s.sqlite")
            with gzip.open(snap, "rb") as src, open(raw, "wb") as dst:
                shutil.copyfileobj(src, dst)
            self.assertNotIn(b"LISTING TITLE", open(raw, "rb").read())
            c = sqlite3.connect(raw)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM candidates").fetchone()[0], 0)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM seen").fetchone()[0], 1)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM outcomes").fetchone()[0], 1)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM publications").fetchone()[0], 1)
            c.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM candidates").fetchone()[0], 1)         # the live store keeps its candidates
        self.assertEqual(sb.verify(), 0)

    def test_there_is_no_off_disk_mirror_of_the_env(self):
        self.assertFalse(hasattr(importlib.import_module("state_backup"), "mirror"))


if __name__ == "__main__":
    helpers.main()
