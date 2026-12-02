"""config/ (PLAN 8.2) and the data-hygiene scans: no seller / username / feedback string in tests/fixtures/ and no such column in the real store."""
import json
import os
import re
import sqlite3
import unittest

import helpers

KIT = helpers.KIT
CFG = os.path.join(KIT, "config")


def load(name):
    with open(os.path.join(CFG, name), encoding="utf-8") as f:
        return json.load(f)


class ConfigTests(unittest.TestCase):
    def test_queries(self):
        qs = load("queries.json")["queries"]
        self.assertEqual(len(qs), 14)                                       # E3: no electronics; E4: watches only; E5: one query per solid Vinted key
        by_niche = {}
        for q in qs:
            by_niche.setdefault(q["niche"], []).append(q)
            self.assertEqual(set(q) - {"brand_hint", "exclude_unless"}, {"q", "niche", "category_id", "max_price", "auctions", "exclude_title", "slots"})
            for p in q["exclude_title"]:
                re.compile(p)
        self.assertEqual({k: len(v) for k, v in by_niche.items()}, {"watches": 14})                    # E4: tops / lego cannot pass the pre-gate
        self.assertTrue(all(q["auctions"] and q["max_price"] in (100, 160) for q in by_niche["watches"]))
        self.assertTrue(all(not q["auctions"] for q in qs if q["niche"] != "watches"))
        self.assertNotIn("gaming", by_niche)                                # E3
        self.assertEqual({q["category_id"] for q in by_niche["watches"]}, {"31387"})
        self.assertIn("seiko 5", {q["q"] for q in qs})
        self.assertFalse({"citizen eco-drive", "casio g-shock", "seiko presage", "orient bambino"} & {q["q"] for q in qs})    # E5: no key that can pay
        self.assertNotIn("lego minifiguren", {q["q"] for q in qs})

    def test_niche_names_are_exactly_vinted_deals_niches(self):
        p = os.path.join(os.path.dirname(KIT), "vinted-deals", "config", "niches.json")
        if not os.path.isfile(p):
            self.skipTest("vinted-deals is not next to this project")
        with open(p, encoding="utf-8") as f:
            niches = set(json.load(f)["niches"])
        self.assertLessEqual({q["niche"] for q in load("queries.json")["queries"]}, niches)

    def test_title_terms(self):
        terms = load("title_terms.json")["append"]
        self.assertGreaterEqual(len(terms), 25)
        joined = " ".join(w for _p, w in terms)
        for need in ("watch", "automatic", "men", "women", "game", "console", "polo", "lot", "for parts", "chronograph", "solar", "quartz"):
            self.assertIn(need, joined)
        for pat, words in terms:
            re.compile(pat, re.I)
            self.assertTrue(words)
        for lang_word in ("herren", "uhr", "orologio", "montre", "reloj", "horloge", "spiel", "gioco", "jeu", "juego", "defekt", "guasto", "cronografo", "solaire", "quarz"):
            self.assertTrue(any(re.search(p, lang_word, re.I) for p, _w in terms), lang_word)

    def test_countries_schedule_mode(self):
        self.assertEqual(load("countries.json")["sweep"], ["DE", "IT", "FR", "ES", "AT", "NL", "BE", "GR", "CY"])
        self.assertNotIn("GB", load("countries.json")["sweep"])
        slots = load("schedule.json")["slots"]
        self.assertEqual(slots, {"8": ["new", "auction"], "11": ["new", "auction"], "14": ["new", "auction"], "17": ["new", "auction"], "20": ["new", "auction"], "23": ["new", "auction"]})
        self.assertEqual(load("mode.json")["telegram"], False)                         # Phase 1 = shadow

    def test_no_seller_data_in_fixtures(self):
        hits = helpers.scan_tree(os.path.join(KIT, "tests", "fixtures"))
        self.assertEqual(hits, [])
        for n in os.listdir(os.path.join(KIT, "tests", "fixtures")):
            data = open(os.path.join(KIT, "tests", "fixtures", n), encoding="utf-8").read()
            self.assertNotRegex(data, r"v1\|(?!90000000\d\d\|)\d+\|")                  # only fake item ids

    def test_real_store_has_no_seller_column(self):
        p = os.path.join(KIT, "state", "ebay.sqlite")
        if not os.path.isfile(p):
            self.skipTest("no store yet")
        c = sqlite3.connect("file:" + p.replace("\\", "/") + "?mode=ro", uri=True)
        try:
            for (t,) in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
                for col in (r[1] for r in c.execute(f"PRAGMA table_info({t})")):
                    self.assertFalse(re.search(r"(?i)username|feedback|^seller", col), (t, col))
        finally:
            c.close()


if __name__ == "__main__":
    unittest.main(verbosity=1)
