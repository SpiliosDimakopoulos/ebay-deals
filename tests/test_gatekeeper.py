"""core/gatekeeper.py: collect_refusal (PLAN 8.3: .env allowlist, daily cap, 24 h pause, STOP) and the kit's publish checks (seal, name, weekly cap, duplicates)."""
import os
import time
import unittest

import helpers


class CollectTests(helpers.EbaySandboxCase):
    ENV = "EBAY_CLIENT_ID=fake-client-id\nEBAY_CLIENT_SECRET=fake-client-secret\n"

    def setUp(self):
        self.conn = self.fresh_db()
        self.write_env(self.ENV)

    def tearDown(self):
        self.write_env(self.ENV)
        for n in ("STOP",):
            p = self.sb.path("control", n)
            if os.path.exists(p):
                os.remove(p)

    def write_env(self, text):
        with open(self.sb.path(".env"), "w", encoding="utf-8", newline="\n") as f:
            f.write(text)

    def test_a_clean_state_is_allowed(self):
        self.assertIsNone(self.gatekeeper.collect_refusal())

    def test_env_allowlist(self):
        self.write_env(self.ENV + "TELEGRAM_TOKEN=x\nTELEGRAM_CHAT_ID=1\nVINTED_DEALS_ROOT=D:/x\n")
        self.assertIsNone(self.gatekeeper.collect_refusal())
        for bad in ("EBAY_USER_TOKEN=abc", "EBAY_REFRESH_TOKEN=abc", "VINTED_PASSWORD=1", "EBAY_OAUTH_CODE=1", "OPENAI_API_KEY=1"):
            self.write_env(self.ENV + bad + "\n")
            why = self.gatekeeper.collect_refusal()
            self.assertIn("not allowed", why or "", bad)
            self.assertNotIn("abc", why)                                 # the value is never printed

    def test_missing_keyset_is_refused(self):
        self.write_env("EBAY_CLIENT_ID=only-the-id\n")
        self.assertIn("missing", self.gatekeeper.collect_refusal())
        os.remove(self.sb.path(".env"))
        self.assertIn("missing", self.gatekeeper.collect_refusal())

    def test_stop_switch(self):
        open(self.sb.path("control", "STOP"), "w").close()
        self.assertIn("STOP", self.gatekeeper.collect_refusal())

    def test_daily_cap_counts_todays_requests_but_not_tokens(self):
        for _ in range(5):
            self.state.record_request(self.conn, "token", "", "oauth")
        old = self.rules.DAILY_CALL_CAP
        self.rules.DAILY_CALL_CAP = 4
        try:
            for i in range(4):
                self.assertIsNone(self.gatekeeper.collect_refusal(), i)
                self.state.record_request(self.conn, "search", "DE", "q")
            self.assertIn("cap of the day", self.gatekeeper.collect_refusal())
            self.assertIsNone(self.gatekeeper.collect_refusal(now=time.time() + 86400 + 60))       # tomorrow it counts again from zero
        finally:
            self.rules.DAILY_CALL_CAP = old
        self.assertEqual(self.rules.DAILY_CALL_CAP, 2000)                                           # H4: the hard cap in the data

    def test_24h_pause_after_a_429(self):
        self.state.record_request(self.conn, "search", "DE", "q", status=429, now=time.time() - 3600)
        self.assertIn("pausing", self.gatekeeper.collect_refusal())
        self.assertIsNone(self.gatekeeper.collect_refusal(now=time.time() + 24 * 3600))
        self.assertEqual(self.rules.BLOCK_PAUSE_H, 24)

    def test_a_missing_store_fails_closed(self):
        self.conn.close()
        for n in os.listdir(self.sb.path("state")):
            if n.startswith("ebay.sqlite"):
                os.remove(self.sb.path("state", n))
        self.assertIn("does not exist", self.gatekeeper.collect_refusal())


class PublishTests(helpers.EbaySandboxCase):
    def msg(self, name, text="x" * 50):
        os.makedirs(self.sb.path("outbox"), exist_ok=True)
        return self.sb.write("outbox/" + name, text)

    def test_the_name_pattern_and_the_outbox(self):
        p = self.msg("ebay_20261119_120000_1.txt")
        self.assertIsNone(self.gatekeeper.refusal(p, "telegram", "owner"))
        bad = self.msg("deals_20261119.txt")
        self.assertIn("does not match", self.gatekeeper.refusal(bad, "telegram", "owner"))
        elsewhere = self.sb.write("state/ebay_20261119_120000_2.txt", "x" * 50)
        self.assertIn("not a file of the outbox", self.gatekeeper.refusal(elsewhere, "telegram", "owner"))

    def test_unknown_target_closes_the_session(self):
        p = self.msg("ebay_20261119_120000_3.txt")
        self.assertIn("not known", self.gatekeeper.refusal(p, "telegram", "someone-else"))

    def test_too_big_is_refused_and_no_approval_means_no_send(self):
        big = self.msg("ebay_20261119_120000_4.txt", "x" * 4000)
        self.assertIn("limit", self.gatekeeper.refusal(big, "telegram", "owner"))
        with self.assertRaises(self.gatekeeper.NotApproved):
            self.gatekeeper.require_approved(big, "telegram")

    def test_weekly_cap_is_ten(self):
        self.assertEqual(self.rules.weekly_cap("telegram", "owner"), 10)
        self.assertEqual(self.rules.WEEKLY_CAP, 10)


if __name__ == "__main__":
    helpers.main()
