"""tools/probe_categories.py - Phase 0 probe (PLAN.md 8.7): the EBAY_DE category id of each query, 1 call per query (<= rules.PROBE_BUDGET).

Category ids differ per marketplace and are never typed from memory. One search per query (country DE, limit 1, fieldgroups=CATEGORY_REFINEMENTS)
reads the category distribution; the best-represented leaf is PROPOSED. Nothing is written unless `--apply` (the owner's yes): then only the
`category_id` field of config/queries.json changes.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(HERE), HERE]

from adapters import ebay_source               # noqa: E402
from core import gatekeeper, rules, settings, state, sweep   # noqa: E402


def best_category(refinement):
    """(categoryId, name, matchCount) with the highest matchCount in an eBay `refinement` block, or None."""
    dist = (refinement or {}).get("categoryDistributions") or []
    best = max((d for d in dist if isinstance(d, dict) and d.get("categoryId")), key=lambda d: int(d.get("matchCount") or 0), default=None)
    return None if best is None else (str(best["categoryId"]), best.get("categoryName"), int(best.get("matchCount") or 0))


def run(apply=False, source=None, path=None):
    path = path or settings.config_file("queries.json")
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    why = gatekeeper.collect_refusal("probe")
    if why and source is None:
        print(f"[probe] refused: {why}")
        return 1
    conn = None
    if source is None:
        conn = state.connect()
        source = ebay_source.EbaySource(conn, max_calls=rules.PROBE_BUDGET)
    try:
        return _probe(cfg, source, apply, path)
    finally:
        if conn is not None:
            conn.close()


def _probe(cfg, source, apply, path):
    found = {}
    for q in cfg["queries"]:
        params = sweep.search_params(dict(q, category_id=None), "DE", "new")
        params.update(limit=1, offset=0, fieldgroups="CATEGORY_REFINEMENTS")
        try:
            res = source.search(params, "DE", kind="probe")
        except Exception as e:
            print(f"[probe] {q['q']!r}: {type(e).__name__}: {str(e)[:100]}")
            continue
        best = best_category(res.get("refinement"))
        found[q["q"]] = best
        print(f"[probe] {q['q']!r:28} -> {best if best else 'no category distribution'}")
    if apply:
        for q in cfg["queries"]:
            if found.get(q["q"]):
                q["category_id"] = found[q["q"]][0]
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=1)
        print(f"[probe] category_id written to {path}")
    else:
        print("[probe] nothing written (use --apply with the owner's yes)")
    return 0


if __name__ == "__main__":
    sys.exit(run(apply="--apply" in sys.argv))
