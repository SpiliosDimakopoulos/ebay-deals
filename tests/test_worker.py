"""tools/vinted_ref_worker.py: 5 known eBay titles -> the model keys of the Vinted project's own core.market, on a tiny temp database opened read-only.
Reads the real vinted-deals code and config/niches.json (never its state.sqlite) and proves nothing was written there."""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

import helpers

V = os.path.join(os.path.dirname(helpers.KIT), "vinted-deals")
WORKER = os.path.join(helpers.KIT, "tools", "vinted_ref_worker.py")


def tree(root):
    out = {}
    for sub in ("core", "adapters", "config"):
        for d, dirs, files in os.walk(os.path.join(root, sub)):
            for f in files:
                p = os.path.join(d, f)
                out[p] = (os.path.getmtime(p), os.path.getsize(p))
    return out


@unittest.skipUnless(os.path.isfile(os.path.join(V, "core", "market.py")), "vinted-deals is not next to this project")
class WorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="worker_")
        cls.db = os.path.join(cls.tmp, "vinted_ref.sqlite")
        c = sqlite3.connect(cls.db)
        c.execute("CREATE TABLE listings (id INTEGER PRIMARY KEY, price REAL, seller_id INTEGER, brand TEXT, title TEXT, model_key TEXT, first_seen REAL)")
        now = time.time()
        rows = [(i, 60.0 + i, 1000 + i, "casio", "Casio G-Shock GA-2100", "watches|casio|GA2100", now - 86400) for i in range(1, 11)]     # 10 sellers
        rows += [(100 + i, 50.0, 2000 + i, "seiko", "Seiko 5", "watches|seiko|SNK809", now - 86400) for i in range(3)]                        # 3: too few
        rows += [(200 + i, 30.0 + i, 3000 + i, "seiko", "Seiko x", "watches|seiko|*", now - 86400) for i in range(10)]
        rows += [(300 + i, 200.0 + i, 4000 + i, "tissot", "Tissot PRX", "watches|tissot|PRX", now - 86400) for i in range(10)]
        rows += [(400 + i, 115.0 + i, 5000 + i, "tissot", "Tissot PR50", "watches|tissot|PR50", now - 86400) for i in range(10)]
        rows += [(500 + i, 70.0 + i, 6000 + i, "casio", "Casio GA-2110", "watches|casio|GA2110", now - 86400) for i in range(10)]
        rows += [(600 + i, 150.0 + i, 7000 + i, "citizen", "Citizen Promaster", "watches|citizen|PROMASTER", now - 86400) for i in range(10)]
        rows += [(700 + i, 65.0 + i, 8000 + i, "citizen", "Citizen chronograph", "watches|citizen|~CHRONOGRAPH", now - 86400) for i in range(10)]
        rows += [(800 + i, 40.0, 9000 + i, "citizen", "Citizen Promaster BN0100-51E", "watches|citizen|BN0100 51E", now - 86400) for i in range(2)]   # thin and cheap
        rows += [(900 + i, 60.0, 9500 + i, "citizen", "Citizen AT0000-00A", "watches|citizen|AT0000 00A", now - 86400) for i in range(2)]             # thin
        c.executemany("INSERT INTO listings VALUES (?,?,?,?,?,?,?)", rows)
        c.commit()
        c.close()

    def run_worker(self, reqs, db=None):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
        r = subprocess.run([sys.executable, "-B", WORKER, "--vinted-root", V, "--db", db or self.db], input=json.dumps(reqs).encode(), capture_output=True, cwd=V, env=env, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace")[-400:])
        return {x["key"]: x for x in json.loads(r.stdout.decode("utf-8"))}

    def test_five_titles_give_the_known_keys_and_nothing_is_written_to_vinted_deals(self):
        before = tree(V)
        reqs = [
            {"key": "a", "niche": "watches", "title": "Seiko 5 Automatik Herren Uhr SNK809 automatic men watch"},
            {"key": "b", "niche": "watches", "title": "Casio G-Shock GA-2100-1AER Herrenuhr schwarz men watch black"},
            {"key": "c", "niche": "gaming", "title": "Nintendo Switch Konsole"},                # D24/E3: gaming is off in vinted-deals
            {"key": "d", "niche": "tops", "title": "Lacoste Poloshirt Herren Gr. M blau polo men"},
            {"key": "e", "niche": "lego", "title": "LEGO Minifiguren Sammlung minifigures lot"},
        ]
        res = self.run_worker(reqs)
        self.assertEqual(res["a"]["model_key"], "watches|seiko|SNK809")
        self.assertEqual(res["b"]["model_key"], "watches|casio|GA2100")             # G-Shock / casio alias -> casio, GA-2100 -> GA2100
        self.assertIn("unknown niche", res["c"]["error"])                          # D24/E3: no electronics
        self.assertEqual(res["d"]["model_key"], "tops|lacoste|~POLO")               # a TYPE key: no model in the title
        self.assertTrue(res["e"]["model_key"].startswith("lego|lego|"))
        # the tiny database decides the references
        self.assertEqual((res["b"]["level"], res["b"]["sellers"], res["b"]["low"]), ("model", 10, False))
        self.assertEqual(res["b"]["max_fake"], 0.4)
        self.assertEqual(res["a"]["level"], "brand")                                # 3 sellers of SNK809 < MIN_OBS_MODEL: falls back to the brand, low
        self.assertTrue(res["a"]["low"])
        self.assertEqual(tree(V), before, "the worker wrote into vinted-deals")

    def test_brand_hint_is_the_fallback_and_unknown_niche_is_an_error_not_a_crash(self):
        res = self.run_worker([{"key": "g", "niche": "watches", "title": "Automatik Herrenuhr SNK809 men watch", "brand_hint": "seiko"},
                               {"key": "x", "niche": "nosuchniche", "title": "whatever"},
                               {"key": "h", "niche": "watches", "title": "Automatik Herrenuhr SNK809 men watch"}])
        self.assertEqual(res["g"]["model_key"], "watches|seiko|SNK809")
        self.assertIn("unknown niche", res["x"]["error"])
        self.assertEqual(res["h"]["model_key"], "watches|?|SNK809")                  # no brand known: '?' - and reference() then values nothing at brand level

    def test_a_keyword_stuffed_title_takes_the_lowest_model_and_is_low_confidence(self):
        """R2 (review 19-11): 'TISSOT PR50 Damenuhr PRX' was valued at PRX. Close references (x1.5 or less) only take the lower one."""
        res = self.run_worker([{"key": "s", "niche": "watches", "title": "TISSOT PR50, Vintage Quarzuhr, Damenuhr PRX watch women"},
                               {"key": "p", "niche": "watches", "title": "Tissot PRX Powermatic Herren watch men"},
                               {"key": "g", "niche": "watches", "title": "Casio G-Shock GA-2100 GA-2110 watch"}])
        self.assertEqual(res["s"]["model_key"], "watches|tissot|PR50")
        self.assertTrue(res["s"]["low"])
        self.assertTrue(res["s"]["ambiguous"])
        self.assertLess(res["s"]["ref"], 130)
        self.assertEqual(res["p"]["model_key"], "watches|tissot|PRX")              # POWERMATIC has no model-level reference here: PRX stays
        self.assertFalse(res["p"]["low"])
        self.assertEqual(res["g"]["model_key"], "watches|casio|GA2100")            # 60 vs 70: close, the lower one, still confident
        self.assertFalse(res["g"]["low"])

    def test_a_code_vinted_does_not_value_takes_the_family_or_type_the_title_names(self):
        """E5 (23-11): 60 of 110 live candidates were keyed to a reference code (the first pattern that matches) and fell to the brand level."""
        res = self.run_worker([
            {"key": "f", "niche": "watches", "title": "Citizen Promaster BN0150-10E Eco-Drive Taucheruhr watch"},       # unknown code, family named
            {"key": "t", "niche": "watches", "title": "Citizen AT2560-84X Chronograph watch"},                          # unknown code, only a type named
            {"key": "o", "niche": "watches", "title": "Citizen Promaster BN0100-51E watch"},                            # the code's own listings are far cheaper
            {"key": "k", "niche": "watches", "title": "Citizen AT0000-00A Chronograph watch"},                          # known but thin code: no type median
            {"key": "n", "niche": "watches", "title": "Citizen BM7108-81E Herrenuhr men watch"},                        # nothing named: stays at the brand
            {"key": "m", "niche": "watches", "title": "Casio G-Shock GA-2100 watch"}])                                  # a solid model is never touched
        self.assertEqual((res["f"]["model_key"], res["f"]["level"], res["f"]["low"], res["f"]["fallback_from"]), ("watches|citizen|PROMASTER", "model", False, "BN0150 10E"))
        self.assertEqual((res["t"]["model_key"], res["t"]["level"], res["t"]["low"]), ("watches|citizen|~CHRONOGRAPH", "type", False))
        self.assertEqual(res["o"]["model_key"], "watches|citizen|PROMASTER")
        self.assertTrue(res["o"]["low"])                                            # 40 EUR of its own against 154: never elite
        self.assertEqual((res["k"]["model_key"], res["k"]["level"]), ("watches|citizen|AT0000 00A", "brand"))
        self.assertTrue(res["k"]["low"])
        self.assertEqual((res["n"]["model_key"], res["n"]["level"]), ("watches|citizen|BM7108 81E", "brand"))
        self.assertEqual((res["m"]["model_key"], res["m"].get("fallback_from")), ("watches|casio|GA2100", None))

    def test_the_database_is_opened_read_only(self):
        src = open(WORKER, encoding="utf-8").read()
        self.assertIn("?mode=ro", src)
        for banned in ("market.renormalise", "market.collect", "state.upsert", "INSERT", "UPDATE ", "DELETE", ".commit("):
            self.assertNotIn(banned, src, banned)
        ro = os.path.join(self.tmp, "ro.sqlite")
        sqlite3.connect(ro).close()
        r = self.run_worker([{"key": "a", "niche": "watches", "title": "Seiko 5 SNK809"}], db=ro)
        self.assertIn("error", r["a"])                                              # no listings table: reported per title, the batch survives
        self.assertEqual(os.path.getsize(ro), 0)                                    # and the empty file was not touched


if __name__ == "__main__":
    unittest.main(verbosity=1)
