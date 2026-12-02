"""tools/sanitize_fixture.py - turns a raw eBay answer into a fixture that may be stored (PLAN.md 11 Phase 0 step 2, HARD RULE 1).

    python tools/sanitize_fixture.py RAW.json OUT.json

Removes every seller / username / feedback field at any depth and replaces every item id (in itemId, legacyItemId and inside item URLs) with a
fake one (v1|9000000001|0, ...), the same real id always mapping to the same fake id. Run it on the file BEFORE it is copied into tests/fixtures/.
"""
import json
import re
import sys

BAD_KEY = re.compile(r"seller|username|feedback|userid", re.I)
ID_RX = re.compile(r"\d{9,14}")


def sanitize(obj, ids=None):
    ids = {} if ids is None else ids

    def fake(m):
        return ids.setdefault(m.group(0), str(9_000_000_000 + len(ids) + 1))

    def walk(x):
        if isinstance(x, dict):
            return {k: (ID_RX.sub(fake, v) if str(k).lower() in ("itemid", "legacyitemid") and isinstance(v, str) else walk(v))
                    for k, v in x.items() if not BAD_KEY.search(str(k))}
        if isinstance(x, list):
            return [walk(v) for v in x]
        if isinstance(x, str) and (x.startswith("v1|") or "/itm/" in x or "itemId" in x):
            return ID_RX.sub(fake, x)
        return x
    return walk(obj)


def main(argv=None):
    a = sys.argv[1:] if argv is None else argv
    if len(a) != 2:
        print(__doc__)
        return 2
    with open(a[0], encoding="utf-8") as f:
        data = json.load(f)
    with open(a[1], "w", encoding="utf-8", newline="\n") as f:
        json.dump(sanitize(data), f, ensure_ascii=False, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
