"""The whole run, offline: fake eBay + fake worker + fake judge, in the sandbox copy. Shadow mode (HTML only), the elite gate end to end, Telegram on
(fake destination), caps, a 429 pause, worker / judge failures, the slot logic, and the data-hygiene scan of everything the run wrote (H1, H2, H12)."""
import contextlib
import copy
import io
import json
import os
import time
import unittest
from unittest import mock

import helpers

SELLER = {"username": "bob_the_seller", "feedbackScore": 120, "feedbackPercentage": "99.5", "sellerAccountType": "PRIVATE"}
GOOD = "Seiko 5 SNK809 Automatik Herren Uhr Edelstahl"


def worker_result(title):
    if "SNK809" in title:
        return {"model_key": "watches|seiko|SNK809", "brand": "seiko", "ref": 130.0, "p40": 120.0, "n": 30, "sellers": 12, "level": "model", "low": False, "max_fake": 0.25, "fake_word": False}
    return {"model_key": "watches|seiko|*", "brand": "seiko", "ref": 60.0, "p40": 55.0, "n": 700, "sellers": 500, "level": "brand", "low": True, "max_fake": 0.25, "fake_word": False}


class FakeDest:
    def __init__(self):
        self.sent, self._keys = [], set()

    def send(self, name, data, key):
        self.sent.append(data.decode("utf-8"))
        self._keys.add(key)
        return "m%d" % len(self.sent)

    def exists(self, key):
        return key in self._keys


class FlowTests(helpers.EbaySandboxCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        import importlib
        cls.cli = importlib.import_module("cli")
        cls.adapters = importlib.import_module("adapters")

    def setUp(self):
        self.conn = self.fresh_db()
        self.judge_calls, self.worker_calls = [], []
        for d in ("outbox", "state"):
            for n in os.listdir(self.sb.path(d)):
                p = self.sb.path(d, n)
                if os.path.isfile(p) and not n.startswith("ebay.sqlite"):
                    os.remove(p)
        self.set_mode(False)
        self.fake = None

    def set_mode(self, telegram):
        with open(self.sb.path("config", "mode.json"), "w", encoding="utf-8") as f:
            json.dump({"telegram": telegram}, f)

    def make_fake(self, feedback=120, **kw):
        item = copy.deepcopy(helpers.fixture("item_9000000001.json"))
        item["shippingOptions"][1]["maxEstimatedDeliveryDate"] = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() + 10 * 86400))
        pages = {("seiko 5", "DE", "new"): [helpers.fixture("search_de_seiko5.json")]}
        self.fake = self.fake_ebay.FakeEbay(pages, items={"v1|9000000001|0": item}, inject_seller=dict(SELLER, feedbackScore=feedback), **kw)
        return self.fake

    def fake_worker(self, reqs, **kw):
        self.worker_calls.append(len(reqs))
        return {r["key"]: dict(worker_result(r["title"]), key=r["key"]) for r in reqs}

    def fake_judge(self, cands, photo_dir, allowed, env, runner=None, refund=None, stats=None, max_calls=None):
        self.judge_calls.append([c["title"] for c in cands])
        stats["calls"] = stats.get("calls", 0) + 1
        return {c["key"]: ({"verdict": "deal", "kind": "item", "fake_risk": 0.05, "model_query": "Seiko 5 SNK809", "est_resale_eur": 999.0, "reason": "ok"}
                           if "SNK809" in c["title"] else {"verdict": "maybe", "kind": "item", "fake_risk": 0.2, "model_query": "", "est_resale_eur": 0, "reason": "?"})
                for c in cands}

    def run_cli(self, *args, worker=None, judge=None, dest=None):
        out = io.StringIO()
        fake = self.fake or self.make_fake()
        patches = [mock.patch.object(self.ebay_source, "urllib_http", fake), mock.patch.object(self.value, "run_worker", worker or self.fake_worker),
                   mock.patch.object(self.value, "refresh_vinted_ref", lambda *a, **k: (True, "fake copy")), mock.patch.object(self.judge, "judge", judge or self.fake_judge),
                   mock.patch.object(self.report, "download_photos", lambda *a, **k: 0), mock.patch.object(self.cli.locks, "account_lock", lambda *a, **k: (object(), None)),
                   mock.patch.object(self.ebay_source.EbaySource, "__init__", self._no_sleep(self.ebay_source.EbaySource.__init__)),
                   mock.patch.object(self.adapters, "get", lambda d: dest or FakeDest())]
        with contextlib.ExitStack() as st, contextlib.redirect_stdout(out):
            for p in patches:
                st.enter_context(p)
            rc = self.cli.main(["run", *args])
        return rc, out.getvalue()

    @staticmethod
    def _no_sleep(orig):
        def init(self_, conn, **kw):
            kw.setdefault("sleep", lambda s: None)
            orig(self_, conn, **kw)
        return init

    def stages(self):
        return {r[0]: r[1] for r in self.conn.execute("SELECT title, stage FROM candidates")}

    # ------------------------------------------------------------------------------------------------------------------------------ shadow
    def test_shadow_run_end_to_end(self):
        rc, out = self.run_cli("--force", "--dry")
        self.assertEqual(rc, 0, out)
        st = self.stages()
        self.assertEqual(st[GOOD], "elite")
        self.assertEqual(st["Seiko 5 SNKE01 Automatik Uhr"], "valued")                  # brand-level, profit under the pre-gate: never judged
        self.assertEqual(len(st), 2)
        done = json.loads(self.conn.execute("SELECT detail FROM events WHERE type = 'run_done' AND detail LIKE '%modes%'").fetchone()[0])
        self.assertEqual(done["not_elite"], {})                                         # E5: why a judged candidate was not elite, counts only
        # what the code asked eBay: 14 queries x 9 countries, one page each, then ONE getItem for the elite
        searches = [c for c in self.fake.calls if c["kind"] == "search"]
        self.assertEqual((len(searches), len([c for c in self.fake.calls if c["kind"] == "item"])), (126, 1))
        self.assertTrue(all(c["headers_ok"] for c in self.fake.calls))
        self.assertTrue(all("deliveryCountry:GR" in c["filter"] and "itemLocationCountry:" in c["filter"] and "Region" not in c["filter"] for c in searches))
        self.assertEqual({c["mode"] for c in searches}, {"new"})
        # the judge saw only the candidate that cleared the pre-gate
        self.assertEqual(self.judge_calls, [[GOOD]])
        # the numbers: landed 49.90 + 4.99 (the cheaper option of the fresh getItem), resale 130 x 0.9, buffer 3
        row = self.conn.execute("SELECT landed, profit, margin, checked_ts, ref_level, ref_sellers FROM candidates WHERE stage = 'elite'").fetchone()
        self.assertEqual((row[0], row[1], round(row[2], 3)), (54.89, 59.11, 1.077))
        self.assertIsNotNone(row[3])
        self.assertEqual((row[4], row[5]), ("model", 12))
        # the judge's resale guess was logged and used for nothing
        self.assertEqual(self.conn.execute("SELECT est_resale FROM judgements").fetchone()[0], 999.0)
        # shadow: nothing left the machine
        self.assertEqual(os.listdir(self.sb.path("outbox")), [])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM publications").fetchone()[0] + self.conn.execute("SELECT COUNT(*) FROM notified").fetchone()[0], 0)
        # the report
        html = open(self.sb.path("state", "deals.html"), encoding="utf-8").read()
        self.assertIn(GOOD, html)
        self.assertIn("ελέγχθηκε", html)
        self.assertIn("Ηλικία δεδομένων", html)
        self.assertIn("SHADOW", html)
        self.assertIn("coverage", out)

    def test_nothing_the_run_wrote_holds_seller_data_or_tokens(self):
        rc, out = self.run_cli("--force", "--dry")
        self.assertEqual(rc, 0, out)
        self.conn.close()
        self.assertEqual(helpers.scan_tree(self.sb.path("state")), [])
        self.assertEqual(helpers.scan_tree(self.sb.path("outbox")), [])
        self.assertNotRegex(out, helpers.FORBIDDEN)                                       # nor in what the run printed (= the run log)
        for d, _x, files in os.walk(self.sb.path("state")):
            for f in files:
                data = open(os.path.join(d, f), "rb").read()
                for secret in (b"fake-token", b"fake-client-secret", b"fake-client-id", b"bob_the_seller"):
                    self.assertNotIn(secret, data, f)

    def test_elite_needs_the_fresh_getitem_and_a_reputation(self):
        self.make_fake(feedback=3)                                                         # a seller with 3 ratings: HTML only, never elite
        rc, out = self.run_cli("--force", "--dry")
        self.assertEqual(self.stages()[GOOD], "dropped")
        self.assertIn("low-reputation", out)
        self.assertEqual(helpers.scan_tree(self.sb.path("state")), [])

    def test_getitem_cap_leaves_the_candidate_judged(self):
        with mock.patch.object(self.rules, "GET_ITEM_MAX_PER_DAY", 0):
            rc, out = self.run_cli("--force", "--dry")
        self.assertEqual(self.stages()[GOOD], "judged")
        self.assertEqual([c for c in self.fake.calls if c["kind"] == "item"], [])

    def test_a_gone_listing_is_dropped(self):
        self.make_fake()
        self.fake.items.clear()                                                           # getItem answers 404
        self.run_cli("--force", "--dry")
        self.assertEqual(self.stages()[GOOD], "dropped")

    def test_judge_failure_keeps_the_candidates_queued(self):
        rc, out = self.run_cli("--force", "--dry", judge=lambda *a, **k: None)
        self.assertEqual(self.stages()[GOOD], "queued")
        self.assertEqual([c for c in self.fake.calls if c["kind"] == "item"], [])

    def test_judged_but_not_a_deal_is_never_elite(self):
        bad = lambda cands, *a, **k: {c["key"]: {"verdict": "deal", "kind": "accessory", "fake_risk": 0.0, "model_query": "", "est_resale_eur": 1, "reason": ""} for c in cands}
        self.run_cli("--force", "--dry", judge=bad)
        self.assertEqual(self.stages()[GOOD], "judged")

    # ------------------------------------------------------------------------------------------------------------------------------ failures and caps
    def test_worker_failure_values_nothing_and_alerts_nothing(self):
        def boom(reqs, **kw):
            raise RuntimeError("vinted_ref_worker failed: boom")
        rc, out = self.run_cli("--force", "--dry", worker=boom)
        self.assertEqual(rc, 1)
        self.assertEqual(set(self.stages().values()), {"valued"})
        self.assertEqual(self.judge_calls, [])
        self.assertTrue(os.path.exists(self.sb.path("state", "deals.html")))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM events WHERE type = 'worker_failed'").fetchone()[0], 1)

    def test_daily_cap_stops_the_sweep(self):
        with mock.patch.object(self.rules, "DAILY_CALL_CAP", 5):
            rc, out = self.run_cli("--force", "--dry")
        self.assertEqual(rc, 1)
        self.assertEqual(len([c for c in self.fake.calls if c["kind"] == "search"]), 5)
        self.assertIn("cap of the day", out)
        self.assertTrue(os.path.exists(self.sb.path("state", "deals.html")))

    def test_max_calls_and_max_pages_options(self):
        rc, out = self.run_cli("--force", "--dry", "--max-calls", "20", "--max-pages", "1")
        self.assertEqual(len([c for c in self.fake.calls if c["kind"] == "search"]), 20)
        self.assertEqual(rc, 1)                                                            # the run's own limit counts as a stop

    def test_429_stops_and_the_next_run_is_paused(self):
        self.make_fake(status={"search": 429})
        rc, out = self.run_cli("--force", "--dry")
        self.assertEqual(rc, 1)
        self.assertEqual(len(self.fake.calls), 1)
        fake2 = self.make_fake()
        rc, out = self.run_cli("--force", "--dry")
        self.assertEqual(rc, 1)
        self.assertEqual(fake2.calls, [])                                                  # not one call into a ban
        self.assertIn("pausing", out)

    def test_auction_mode_uses_the_auction_filter(self):
        self.make_fake()
        self.fake.pages[("seiko 5", "DE", "auction")] = [helpers.fixture("search_de_seiko5.json")]
        rc, out = self.run_cli("--force", "--dry", "--modes", "auction")
        searches = [c for c in self.fake.calls if c["kind"] == "search"]
        self.assertEqual(len(searches), 126)
        self.assertTrue(all("buyingOptions:{AUCTION}" in c["filter"] and c["sort"] == "endingSoonest" for c in searches))

    # ------------------------------------------------------------------------------------------------------------------------------ Telegram
    def test_telegram_on_sends_one_message_once(self):
        self.set_mode(True)
        dest = FakeDest()
        rc, out = self.run_cli("--force", worker=None, dest=dest)
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(dest.sent), 1)
        text = dest.sent[0]
        for part in ("eBay elite", GOOD[:40], "τιμή 49.90 € + μεταφορικά 4.99 € = 54.89 €", "Vinted watches|seiko|SNK809 ≈ 130 € (n=12)", "κέρδος ~59 € (108%)", "επιστροφές: όχι", "ελέγχθηκε", "https://www.ebay.de/itm/9000000001"):
            self.assertIn(part, text)
        self.assertNotRegex(text, helpers.FORBIDDEN)
        self.assertEqual(self.stages()[GOOD], "sent")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM notified").fetchone()[0], 1)
        oc = self.conn.execute("SELECT status, niche, model_key, country, landed FROM outcomes").fetchall()
        self.assertEqual(oc, [("sent", "watches", "watches|seiko|SNK809", "DE", 54.89)])
        self.assertEqual(self.conn.execute("SELECT status FROM publications").fetchall(), [("confirmed",)])
        self.assertEqual(os.listdir(self.sb.path("outbox")), [])                            # the sent file is removed
        # a second run the same day: the listing is known (stop-at-seen) and notified: nothing more leaves
        self.make_fake()
        rc, out = self.run_cli("--force", dest=dest)
        self.assertEqual(len(dest.sent), 1)

    def test_dry_never_sends_even_when_telegram_is_on(self):
        self.set_mode(True)
        dest = FakeDest()
        self.run_cli("--force", "--dry", dest=dest)
        self.assertEqual(dest.sent, [])
        self.assertEqual(self.stages()[GOOD], "elite")

    def test_the_weekly_cap_of_ten_alerts(self):
        self.set_mode(True)
        for i in range(10):
            self.state.mark_notified(self.conn, f"old{i}")
        dest = FakeDest()
        self.run_cli("--force", dest=dest)
        self.assertEqual(dest.sent, [])
        self.assertEqual(self.stages()[GOOD], "elite")

    def test_an_unsent_text_is_never_kept_past_a_day(self):
        p = self.sb.write("outbox/ebay_20200101_000000_1.txt", "old")
        os.utime(p, (time.time() - 30 * 3600,) * 2)
        self.run_cli("--force", "--dry")
        self.assertFalse(os.path.exists(p))

    # ------------------------------------------------------------------------------------------------------------------------------ slots
    def test_slots_run_one_per_tick_in_order(self):
        slots = self.schedule.load()["slots"]
        t = time.mktime((2026, 11, 19, 14, 30, 0, 0, 0, -1))
        self.assertEqual(self.schedule.slot_for(self.conn, slots, t), (8, ["new", "auction"]))
        self.state.mark_slot_done(self.conn, "20261119", 8)
        self.assertEqual(self.schedule.slot_for(self.conn, slots, t), (11, ["new", "auction"]))
        self.state.mark_slot_done(self.conn, "20261119", 11)
        self.assertEqual(self.schedule.slot_for(self.conn, slots, t), (14, ["new", "auction"]))
        self.state.mark_slot_done(self.conn, "20261119", 14)
        self.assertIsNone(self.schedule.slot_for(self.conn, slots, t))
        self.assertEqual(self.schedule.slot_for(self.conn, slots, time.mktime((2026, 11, 20, 7, 0, 0, 0, 0, -1))), None)
        self.assertEqual(self.schedule.slot_for(self.conn, slots, time.mktime((2026, 11, 20, 8, 5, 0, 0, 0, -1))), (8, ["new", "auction"]))

    def test_a_bad_schedule_is_refused_with_the_reason(self):
        for bad in ({"slots": {}}, {"slots": {"25": ["new"]}}, {"slots": {"8": ["weekly"]}}, {"slots": {"8": []}}, {"slots": []}):
            p = self.sb.write("config/bad_schedule.json", json.dumps(bad))
            with self.assertRaises(ValueError):
                self.schedule.load(p)

    def test_nothing_due_means_no_call(self):
        now = time.time()
        for h in range(0, time.localtime(now).tm_hour + 1):
            if str(h) in self.schedule.load()["slots"]:
                self.state.mark_slot_done(self.conn, time.strftime("%Y%m%d", time.localtime(now)), h)
        fake = self.make_fake()
        rc, out = self.run_cli()
        self.assertEqual(rc, 0)
        self.assertEqual(fake.calls, [])

    def test_status_and_resolve(self):
        self.run_cli("--force", "--dry")
        self.conn.execute("INSERT INTO outcomes (key, ts, status) VALUES ('kk', 1, 'sent')")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.cli.main(["status"]), 0)
            self.assertEqual(self.cli.main(["resolve", "kk", "--bought", "50"]), 0)
            self.assertEqual(self.cli.main(["resolve", "kk", "--sold", "120"]), 0)
        text = out.getvalue()
        self.assertIn("calls today: 127 of 2000", text)                    # 14 queries x 9 countries + 1 getItem (E5)
        self.assertIn("candidates by stage", text)
        self.assertEqual(self.conn.execute("SELECT status, bought_eur, sold_eur FROM outcomes WHERE key = 'kk'").fetchone(), ("sold", 50.0, 120.0))


if __name__ == "__main__":
    helpers.main()
