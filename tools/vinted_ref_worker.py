"""tools/vinted_ref_worker.py - the read-only bridge to the Vinted valuation (PLAN.md 5.4). Run as a SUBPROCESS with cwd = vinted-deals root.

    python -B tools/vinted_ref_worker.py --vinted-root V --db <ebay-deals>/state/vinted_ref.sqlite     (stdin: JSON, stdout: JSON)

stdin  : [{"key", "niche", "title", "brand_hint"}]   (title = the eBay title with the English words of config/title_terms.json appended)
stdout : [{"key", "model_key", "brand", "ref", "p25", "p40", "p50", "p75", "n", "sellers", "level", "low", "ambiguous", "fallback_from", "max_fake", "fake_word", "error"}]

WHY a subprocess: both projects have a package named `core`; the model keys must be EXACTLY the ones in the Vinted database, so the code is the
Vinted project's own `core.market` (model_key, reference, max_fake), never a copy. Here sys.path[0] is the Vinted root and nothing of ebay-deals
is imported.
NEVER writes: the database is opened mode=ro (and it is a copy made with the backup API), no renormalise / upsert is called, no bytecode is
written into the Vinted folder (sys.dont_write_bytecode; the caller also passes -B and PYTHONDONTWRITEBYTECODE=1).
"""
import argparse
import json
import re
import sqlite3
import sys
import time

sys.dont_write_bytecode = True


def brand_candidates(cfg):
    """[(regex that finds the brand in a title, brand string handed to market.brand_of)] in priority order. The Vinted niche config has no brand
    list: the brands are the keys of brand_alias (regexes), max_fake_risk_by_brand, and the first word of each search query."""
    out = []
    for pat in (cfg.get("brand_alias") or {}):
        out.append((pat, None))                                  # the regex itself; brand_of maps the matched text to the alias name
    for b in (cfg.get("max_fake_risk_by_brand") or {}):
        out.append((r"\b" + re.escape(b.lower()) + r"\b", b))
    for q in cfg.get("queries") or []:
        w = (q.get("search_text") or "").strip().lower()
        if w and re.fullmatch(r"[a-z0-9' -]+", w):
            out.append((r"\b" + re.escape(w) + r"\b", w))
    return out


def find_brand(market, cfg, title, hint):
    t = (title or "").lower()
    for pat, brand in brand_candidates(cfg):
        m = re.search(pat, t)
        if m:
            return market.brand_of(cfg, brand or m.group(0).strip())
    return market.brand_of(cfg, hint) if hint else None


AMBIGUOUS_RATIO = 1.5      # two models in one title whose references differ more than this: the title is keyword-stuffed, never elite


CODE_GAP = re.compile(r"\b([A-Z]{1,4})[\s-]+(?=\d)")
SPACES = re.compile(r"[\s-]+")


def _norm_model(text):
    """market.model_of's normalisation of a matched model text: DW-5600 = DW5600, hyphens and runs of spaces become one space."""
    return SPACES.sub(" ", CODE_GAP.sub(lambda m: m.group(1), text)).strip()


def all_models(market, title, patterns):
    """Every model a title names, in the order of the patterns (market.model_of returns only the first). Same normalisation as model_of."""
    up, out = market._plain(title), []
    for pat in patterns:
        pat, key = (pat, None) if isinstance(pat, str) else pat
        for m in re.finditer(pat, up):
            k = key or _norm_model(m.group(1))
            if k not in out:
                out.append(k)
    return out


def guard_stuffed(market, conn, cfg, niche, brand, title, mk, ref, now, cache):
    """R2 (review 19-11): 'TISSOT PR50 Damenuhr PRX' was keyed PRX (189 EUR) although PR50 has its own reference (115 EUR). When the title names
    other models with a model-level reference, the LOWEST one is used; when the references disagree by more than AMBIGUOUS_RATIO the result
    is low-confidence (never elite). Returns (model_key, reference)."""
    if (ref or {}).get("level") != "model" or not ref.get("ref"):
        return mk, ref
    head = mk.rpartition("|")[0]
    best_mk, best, top = mk, ref, ref["ref"]
    for model in all_models(market, title, cfg.get("model_patterns", [])):
        k = f"{head}|{model}"
        if k == mk:
            continue
        if k not in cache:
            cache[k] = market.reference(conn, {"id": -1, "model_key": k}, now, cfg)
        r = cache[k]
        if r.get("level") != "model" or r.get("low") or not r.get("ref"):
            continue
        top = max(top, r["ref"])
        if r["ref"] < best["ref"]:
            best_mk, best = k, r
    if top > AMBIGUOUS_RATIO * best["ref"]:
        best = dict(best, low=True, ambiguous=True)
    return best_mk, best


def named_fallback(market, conn, cfg, title, mk, ref, now, cache):
    """E5 (23-11): an eBay title carries a reference code Vinted sellers rarely write ('Citizen Promaster BN0150-10E', 'Citizen AT2560-84X
    Chronograph'). model_of returns the FIRST pattern that matches, the code, whose key has too few Vinted sellers, so the candidate fell to
    the brand level (60 of 110 live candidates) and could never carry an alert. Such a candidate takes what the TITLE ITSELF names; nothing is
    guessed from the code:
    - another model with a solid model-level reference (the lowest one; low-confidence when they differ by more than AMBIGUOUS_RATIO, or when
      the code's own few Vinted listings are cheaper than that reference by more than AMBIGUOUS_RATIO);
    - else its type key when that is solid, and only when Vinted has NO listing of the code at all (thin evidence of its own is not replaced
      by a type median).
    Returns (model_key, reference)."""
    head, _, model = mk.rpartition("|")
    if (ref or {}).get("level") in ("model", "type") or model in ("", "*") or model.startswith("~") or cfg.get("lot_pattern") or cfg.get("brand_is_title"):
        return mk, ref
    if ("own", mk) not in cache:
        cache[("own", mk)] = sorted(r[0] for r in conn.execute("SELECT price FROM listings WHERE model_key = ?", (mk,)))
    own = cache[("own", mk)]

    def solid(k, level):
        if k not in cache:
            cache[k] = market.reference(conn, {"id": -1, "model_key": k}, now, cfg)
        r = cache[k]
        return r if r.get("level") == level and not r.get("low") and r.get("ref") else None

    found = [(f"{head}|{m}", solid(f"{head}|{m}", "model")) for m in all_models(market, title, cfg.get("model_patterns", [])) if f"{head}|{m}" != mk]
    found = [(k, r) for k, r in found if r]
    if not found and not own:
        kind = market.model_of(title, cfg.get("type_patterns", []))
        r = solid(f"{head}|~{kind}", "type") if kind else None
        found = [(f"{head}|~{kind}", r)] if r else []
    if not found:
        return mk, ref
    best_mk, best = min(found, key=lambda x: x[1]["ref"])
    if max(r["ref"] for _k, r in found) > AMBIGUOUS_RATIO * best["ref"] or (own and own[len(own) // 2] * AMBIGUOUS_RATIO < best["ref"]):
        best = dict(best, low=True, ambiguous=True)
    return best_mk, dict(best, fallback_from=model)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--vinted-root", required=True)
    ap.add_argument("--db", required=True)
    a = ap.parse_args(argv)
    sys.path.insert(0, a.vinted_root)                            # `core` must be vinted-deals' core
    from core import market                                      # noqa: E402
    reqs = json.loads(sys.stdin.buffer.read().decode("utf-8") or "[]")
    cfgs = market.load_niches()                                  # V/config/niches.json
    conn = sqlite3.connect("file:" + a.db.replace("\\", "/") + "?mode=ro", uri=True, timeout=30)
    now, cache, out = time.time(), {}, []
    try:
        for r in reqs:
            res = {"key": r.get("key")}
            cfg = cfgs.get(r.get("niche"))
            if cfg is None:
                out.append(dict(res, error=f"unknown niche {r.get('niche')!r}"))
                continue
            try:
                brand = find_brand(market, cfg, r.get("title"), r.get("brand_hint"))
                mk = market.model_key(r["niche"], brand, r.get("title") or "", cfg)
                if mk not in cache:
                    cache[mk] = market.reference(conn, {"id": -1, "model_key": mk}, now, cfg)
                ref = cache[mk]
                mk, ref = guard_stuffed(market, conn, cfg, r["niche"], brand, r.get("title") or "", mk, ref, now, cache)
                mk, ref = named_fallback(market, conn, cfg, r.get("title") or "", mk, ref, now, cache)
                fake_word = any(re.search(p, r.get("title") or "", re.IGNORECASE) for p in cfg.get("fake_title", []))
                out.append(dict(res, model_key=mk, brand=brand, max_fake=market.max_fake(cfg, brand), fake_word=fake_word,
                                **{k: ref.get(k) for k in ("ref", "p25", "p40", "p50", "p75", "n", "sellers", "level", "low", "ambiguous", "fallback_from")}))
            except Exception as e:                               # one bad title never costs the batch
                out.append(dict(res, error=f"{type(e).__name__}: {str(e)[:120]}"))
    finally:
        conn.close()
    sys.stdout.write(json.dumps(out))                            # ASCII JSON: safe on any console code page
    return 0


if __name__ == "__main__":
    sys.exit(main())
