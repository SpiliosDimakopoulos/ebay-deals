import base64, json, os, urllib.parse, urllib.request
from collections import Counter

env = {}
for line in open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"), encoding="utf-8"):
    if "=" in line and not line.startswith("#"):
        k, v = line.strip().split("=", 1)
        env[k] = v

auth = base64.b64encode(f"{env['EBAY_CLIENT_ID']}:{env['EBAY_CLIENT_SECRET']}".encode()).decode()
req = urllib.request.Request(
    "https://api.ebay.com/identity/v1/oauth2/token",
    data=urllib.parse.urlencode({"grant_type": "client_credentials",
                                 "scope": "https://api.ebay.com/oauth/api_scope"}).encode(),
    headers={"Authorization": f"Basic {auth}", "Content-Type": "application/x-www-form-urlencoded"})
try:
    token = json.load(urllib.request.urlopen(req))["access_token"]
except urllib.error.HTTPError as e:
    print("TOKEN FAIL", e.code, e.read()[:300]); raise SystemExit

print("token OK")
queries = ["usb cable", "phone case", "lego", "book"]
for q in queries:
    url = ("https://api.ebay.com/buy/browse/v1/item_summary/search?" +
           urllib.parse.urlencode({"q": q, "filter": "deliveryCountry:GR", "limit": 200}))
    r = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {token}",
        "X-EBAY-C-MARKETPLACE-ID": "EBAY_DE",
        "X-EBAY-C-ENDUSERCTX": "contextualLocation=country%3DGR%2Czip%3D10431"})
    try:
        d = json.load(urllib.request.urlopen(r))
    except urllib.error.HTTPError as e:
        print(q, "SEARCH FAIL", e.code, e.read()[:300]); continue
    items = d.get("itemSummaries", [])
    c = Counter(); under5 = 0; costs = []
    for it in items:
        so = it.get("shippingOptions") or []
        if not so:
            c["none"] += 1; continue
        o = so[0]
        t = o.get("shippingCostType", "?")
        cost = o.get("shippingCost")
        if cost and cost.get("value") is not None:
            c[f"{t}+value"] += 1
            v = float(cost["value"]); costs.append((v, cost.get("currency")))
            if v < 5: under5 += 1
        else:
            c[f"{t}-novalue"] += 1
    costs.sort()
    print(f"\n[{q}] total={d.get('total')} returned={len(items)} types={dict(c)} under5EUR={under5}")
    print("  sample costs:", costs[:5], "...", costs[-3:])
