"""tests/build_fixtures.py - writes the sanitized fixtures of tests/fixtures/ (fake item ids 9000000001.., NO seller block, fake titles).
Run once: python tests/build_fixtures.py. The fixtures are stored files; tests read them, never the network."""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "fixtures")


def eur(v):
    return {"value": f"{v:.2f}", "currency": "EUR"}


def item(n, title, price, ship, country="DE", buying=("FIXED_PRICE",), cond="3000", bid=None, end=None, cur="EUR", ship_value=True):
    d = {"itemId": f"v1|{9000000000 + n}|0", "title": title, "price": {"value": f"{price:.2f}", "currency": cur},
         "itemLocation": {"country": country}, "conditionId": cond, "condition": "Used", "buyingOptions": list(buying),
         "image": {"imageUrl": f"https://i.example.invalid/img{n}.jpg"}, "categories": [{"categoryId": "31387"}],
         "itemWebUrl": f"https://www.ebay.de/itm/{9000000000 + n}",
         "shippingOptions": [{"shippingCostType": "FIXED" if ship_value else "CALCULATED", **({"shippingCost": eur(ship)} if ship_value else {})}]}
    if bid is not None:
        d.update(currentBidPrice=eur(bid), bidCount=3, itemEndDate=end)
    return d


search = {"total": 7, "limit": 200, "offset": 0, "itemSummaries": [
    item(1, "Seiko 5 SNK809 Automatik Herren Uhr Edelstahl", 49.90, 4.99),
    item(2, "Seiko 5 Armband Ersatz Strap 20mm", 8.00, 3.00),
    item(3, "Seiko 5 Automatik Herrenuhr", 60.00, 25.00),
    item(4, "Seiko 5 SNKE01 Automatik Uhr", 30.00, 5.00, buying=("AUCTION",), bid=30.00, end="2030-01-01T20:00:00.000Z"),
    item(5, "Seiko 5 Uhr aus England", 40.00, 4.00, cur="GBP"),
    item(6, "Seiko 5 Uhr Versand nach Vereinbarung", 40.00, 0, ship_value=False),
    item(7, "Seiko 5 Uhr aus UK", 40.00, 4.00, country="GB"),
]}
item_detail = {"itemId": "v1|9000000001|0", "title": "Seiko 5 SNK809 Automatik Herren Uhr Edelstahl", "price": eur(49.90),
               "itemLocation": {"country": "DE"}, "buyingOptions": ["FIXED_PRICE"],
               "shippingOptions": [{"shippingCostType": "FIXED", "shippingCost": eur(6.99), "importCharges": eur(0.0)},
                                   {"shippingCostType": "FIXED", "shippingCost": eur(4.99), "importCharges": eur(0.0),
                                    "minEstimatedDeliveryDate": "2030-01-05T00:00:00.000Z", "maxEstimatedDeliveryDate": "2030-01-10T00:00:00.000Z"}],
               "estimatedAvailabilities": [{"estimatedAvailabilityStatus": "IN_STOCK", "estimatedAvailableQuantity": 1}],
               "returnTerms": {"returnsAccepted": False}, "localizedAspects": [{"name": "Brand", "value": "Seiko"}]}
os.makedirs(OUT, exist_ok=True)
for name, obj in (("search_de_seiko5.json", search), ("item_9000000001.json", item_detail)):
    with open(os.path.join(OUT, name), "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
print("fixtures written")
