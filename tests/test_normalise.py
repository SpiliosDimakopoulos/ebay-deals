"""normalise: no seller, currency != EUR -> None, no numeric shipping -> None, EU+GR+CY only, auction landed math; the fixture sanitizer."""
import copy
import json
import unittest

import helpers


class NormaliseTests(helpers.EbaySandboxCase):
    Q = {"q": "seiko 5", "niche": "watches", "max_price": 250}

    def n(self, item, country="DE"):
        return self.normalise.normalise_why(item, self.Q, country, now=1_800_000_000.0)

    def test_a_good_item_becomes_a_candidate_without_seller(self):
        raw = helpers.fixture("search_de_seiko5.json")["itemSummaries"][0]
        raw["seller"] = {"username": "bob", "feedbackScore": 321, "sellerAccountType": "PRIVATE"}      # even if one slipped through
        raw["_transient"] = {"feedback": 321}
        c, why = self.n(raw)
        self.assertIsNone(why)
        self.assertEqual(c["key"], self.state.hash_id("v1|9000000001|0"))
        self.assertEqual((c["price"], c["shipping"], c["landed"], c["buying"], c["country"]), (49.9, 4.99, 54.89, "FIXED", "DE"))
        self.assertEqual(c["niche"], "watches")
        self.assertEqual(c["_transient"], {"feedback": 321})
        stored = {k: v for k, v in c.items() if k != "_transient"}
        self.assertNotIn("bob", json.dumps(stored))
        self.assertNotIn("seller", json.dumps(stored).lower())

    def test_currency_not_eur_is_rejected(self):
        c, why = self.n(helpers.fixture("search_de_seiko5.json")["itemSummaries"][4])
        self.assertIsNone(c)
        self.assertEqual(why, "currency")

    def test_shipping_without_a_number_is_rejected(self):
        c, why = self.n(helpers.fixture("search_de_seiko5.json")["itemSummaries"][5])
        self.assertIsNone(c)
        self.assertEqual(why, "no shipping cost")

    def test_no_shipping_option_at_all_is_valued_at_the_worst_allowed_cost(self):
        raw = copy.deepcopy(helpers.fixture("search_de_seiko5.json")["itemSummaries"][0])
        raw.pop("shippingOptions", None)                                 # E2: ~1/3 of new items in the live run; the fresh getItem decides
        c, why = self.n(raw)
        self.assertIsNone(why)
        self.assertEqual((c["shipping"], c["shipping_type"]), (self.rules.UNKNOWN_SHIPPING_EUR, "UNKNOWN"))
        self.assertEqual(c["landed"], round(49.9 + self.rules.UNKNOWN_SHIPPING_EUR, 2))

    def test_country_outside_the_list_is_rejected(self):
        c, why = self.n(helpers.fixture("search_de_seiko5.json")["itemSummaries"][6], country="DE")
        self.assertIsNone(c)
        self.assertEqual(why, "country")
        for ok in ("DE", "IT", "FR", "ES", "AT", "NL", "BE", "GR", "CY"):
            self.assertIsNone(self.rules.check_country(ok))
        for bad in ("GB", "US", "CN", "JP", "PL"):
            self.assertIsNotNone(self.rules.check_country(bad))

    def test_auction_without_price_uses_the_current_bid(self):
        it = copy.deepcopy(helpers.fixture("search_de_seiko5.json")["itemSummaries"][0])
        it.pop("price", None)                                            # live 19-11: every auction summary was dropped as 'no price'
        it["buyingOptions"] = ["AUCTION"]
        it["currentBidPrice"] = {"value": "20.00", "currency": "EUR"}
        c, why = self.n(it)
        self.assertIsNone(why)
        self.assertEqual((c["buying"], c["bid"], c["price"]), ("AUCTION", 20.0, 20.0))
        it.pop("currentBidPrice")
        self.assertEqual(self.n(it), (None, "no price"))

    def test_free_shipping_is_a_number(self):
        it = copy.deepcopy(helpers.fixture("search_de_seiko5.json")["itemSummaries"][0])
        it["shippingOptions"][0]["shippingCost"] = {"value": "0.00", "currency": "EUR"}
        c, _ = self.n(it)
        self.assertEqual(c["shipping"], 0.0)
        self.assertEqual(c["landed"], 49.9)

    def test_auction_landed_uses_the_uplifted_bid(self):
        c, why = self.n(helpers.fixture("search_de_seiko5.json")["itemSummaries"][3])
        self.assertIsNone(why)
        self.assertEqual(c["buying"], "AUCTION")
        self.assertEqual(c["bid"], 30.0)
        self.assertEqual(c["landed"], round(30.0 * 1.30 + 5.0, 2))
        self.assertGreater(c["end_ts"], 1_800_000_000.0)

    def test_item_without_id_or_title_is_rejected(self):
        self.assertIsNone(self.normalise.normalise({"title": "x"}, self.Q, "DE"))
        self.assertIsNone(self.normalise.normalise({"itemId": "v1|1|0"}, self.Q, "DE"))


class SanitizeTests(unittest.TestCase):
    def test_sanitizer_removes_seller_and_fakes_ids(self):
        import importlib.util
        import os
        spec = importlib.util.spec_from_file_location("sanitize_fixture", os.path.join(helpers.KIT, "tools", "sanitize_fixture.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        raw = {"itemSummaries": [{"itemId": "v1|123456789012|0", "legacyItemId": "123456789012", "itemWebUrl": "https://www.ebay.de/itm/123456789012",
                                  "title": "x", "seller": {"username": "bob", "feedbackScore": 3, "feedbackPercentage": "99.0"},
                                  "sellerItemRevision": "1", "shippingOptions": [{"cost": 1}]}]}
        out = mod.sanitize(raw)
        text = json.dumps(out)
        self.assertNotIn("bob", text)
        self.assertNotIn("seller", text.lower())
        self.assertNotIn("feedback", text.lower())
        self.assertNotIn("123456789012", text)
        self.assertEqual(out["itemSummaries"][0]["itemId"], "v1|9000000001|0")
        self.assertTrue(out["itemSummaries"][0]["itemWebUrl"].endswith("9000000001"))


if __name__ == "__main__":
    helpers.main()
