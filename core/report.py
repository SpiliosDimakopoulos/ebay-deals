"""core/report.py - what the owner sees: the Telegram text (outbox/ebay_YYYYMMDD_HHMMSS_n.txt, sent through the kit's publish path, only when
config/mode.json says telegram: true) and state/deals.html with every stage. Presentation only: no decision is made here (PLAN.md 8.6).

Every row carries the age of its data (ALA 8.1.3: what is shown was read from eBay at most 6 h ago, otherwise its age is stated). No seller data.
Photos for the judge are the listing thumbnails from eBay's image CDN, at most rules.JUDGE_TOP_N a day (not API calls; a failed download only
means the judge sees no photo); they are deleted after one day (state.purge).
"""
import html
import os
import time
import urllib.request

from core import rules, settings

STAGE_ORDER = {"sent": 0, "elite": 1, "judged": 2, "queued": 3, "valued": 4, "dropped": 5}


def download_photos(cands, photo_dir, get=None):
    """Thumbnails of the candidates the judge will see. `get(url) -> bytes` is injectable (tests never touch the network)."""
    os.makedirs(photo_dir, exist_ok=True)

    def default_get(url):
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=20) as r:
            return r.read()
    get = get or default_get
    n = 0
    for c in cands[:rules.JUDGE_TOP_N]:
        dst = os.path.join(photo_dir, f"{c['key']}.jpg")
        if os.path.exists(dst) or not c.get("image_url"):
            continue
        try:
            data = get(c["image_url"])
            if data:
                with open(dst, "wb") as f:
                    f.write(data)
                n += 1
        except Exception:
            pass
    return n


def hhmm(ts):
    return time.strftime("%H:%M", time.localtime(ts)) if ts else "-"


def _age(ts, now):
    if not ts:
        return "-"
    m = max(0, int((now - ts) / 60))
    return f"{m // 60} ω {m % 60:02d} λ"


def _block(r):
    """One alert, Greek. An auction says what the bid is now and the highest bid that still pays."""
    fresh = r.get("_fresh") or {}
    imp = f" + εισαγωγικά {r['import_charges']:.2f} €" if r.get("import_charges") else ""
    ret = {True: "ναι", False: "όχι"}.get(fresh.get("returns"), "άγνωστο")
    days = fresh.get("days")
    by = time.strftime("%d/%m", time.localtime(time.time() + days * 86400)) if days is not None else "χωρίς εκτίμηση"
    head = f"🟢 {r['title'][:70]}\n{r['country']} · "
    if r["buying"] == "AUCTION":
        y = rules.max_bid(rules.resale_of(r["ref"], r.get("ref_p40")), r["shipping"], r.get("import_charges") or 0)
        head += (f"τρέχουσα {r['bid']:.2f} € + μεταφορικά {r['shipping']:.2f} €{imp} · λήγει {hhmm(r.get('end_ts'))}, "
                 f"μέγιστη προσφορά που συμφέρει {y:.0f} €")
    else:
        head += f"τιμή {r['price']:.2f} € + μεταφορικά {r['shipping']:.2f} €{imp} = {r['landed']:.2f} €"
    return (f"{head}\nVinted {r['model_key']} ≈ {r['ref']:.0f} € (n={r['ref_sellers']}) → κέρδος ~{r['profit']:.0f} € ({r['margin']:.0%})\n"
            f"παράδοση έως {by} · επιστροφές: {ret} · ελέγχθηκε {hhmm(r.get('checked_ts'))}\n{r['url']}")


def messages(rows, day, stamp=None):
    """The Telegram texts: ONLY elite rows (biggest profit first), at most rules.MAX_PER_MESSAGE per message and rules.MAX_BYTES per text.
    [] when there is nothing to say (a message without deals is never sent)."""
    elite = sorted((r for r in rows if r.get("stage") in ("elite", "sent")), key=lambda r: -(r.get("profit") or 0))
    if not elite:
        return []
    pages, cur = [], []
    for r in elite:
        b = _block(r)
        if cur and (len(cur) >= rules.MAX_PER_MESSAGE or len("\n\n".join(["eBay elite 99/99 (9/9)"] + cur + [b]).encode("utf-8")) > rules.MAX_BYTES):
            pages.append(cur)
            cur = []
        cur.append(b)
    pages.append(cur)
    head = f"eBay elite {day[6:]}/{day[4:6]}"
    return ["\n\n".join([head + (f" ({i}/{len(pages)})" if len(pages) > 1 else "")] + p) for i, p in enumerate(pages, 1)]


def heartbeat(day, scanned, days=rules.HEARTBEAT_DAYS):
    """The one line a silent week gets (Sunday): the system works, nothing reached the elite bar. The date keeps two quiet weeks apart."""
    return f"eBay {day[6:]}/{day[4:6]} · 0 ευκαιρίες την τελευταία εβδομάδα ({days} ημέρες) · {scanned} αγγελίες σαρώθηκαν"


def merge(cands, verdicts):
    """Candidates with the judge's verdict attached; order: stage, then profit (None last)."""
    out = [dict(c, judge=(verdicts or {}).get(c["key"])) for c in cands]
    return sorted(out, key=lambda c: (STAGE_ORDER.get(c.get("stage"), 9), -(c.get("profit") if c.get("profit") is not None else -1e9)))


def write_html(rows, summary, path=None, now=None, limit=400):
    path = path or settings.html_path()
    now = now if now is not None else time.time()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    e = html.escape
    trs = []
    for r in rows[:limit]:
        j = r.get("judge") or {}
        fresh = r.get("_fresh") or {}
        low = r.get("ref_level") not in rules.ELITE_LEVELS or r.get("ref_low") or (r.get("ref_sellers") or 0) < rules.ELITE_MIN_REF_SELLERS
        ref = ("-" if not r.get("ref") else f"{r['ref']:.0f}<br><small>{e(str(r.get('model_key')))} · n={r.get('ref_sellers')} πωλητές · {e(str(r.get('ref_level')))}"
               + (" · <b>χαμηλή βεβαιότητα</b>" if low else "") + "</small>")
        if r["buying"] == "AUCTION" and r.get("ref"):
            y = rules.max_bid(rules.resale_of(r["ref"], r.get("ref_p40")), r["shipping"], r.get("import_charges") or 0)
            price = f"δημοπρασία {r['bid']:.2f}<br><small>λήγει {hhmm(r.get('end_ts'))} · μέγ. προσφορά {y:.0f}</small>"
        else:
            price = f"{r['price']:.2f}" + (f"<br><small>δημοπρασία · λήγει {hhmm(r.get('end_ts'))}</small>" if r["buying"] == "AUCTION" else "")
        checked = f"ελέγχθηκε {hhmm(r['checked_ts'])}" if r.get("checked_ts") else f"διαβάστηκε {hhmm(r.get('fetched_ts'))}"
        profit = "-" if r.get("profit") is None else f"{r['profit']:.0f} ({r['margin']:.0%})"
        trs.append(f"<tr class='{e(r.get('stage') or '')}'><td><img src='{e(r.get('image_url') or '')}' loading=lazy referrerpolicy=no-referrer></td>"
                   f"<td><a href='{e(r.get('url') or '')}'>{e(r['title'])}</a><br><small>{e(r.get('niche') or '')} · {e(r.get('country') or '')} · {e(r.get('query') or '')}</small></td>"
                   f"<td>{price}</td><td>{r['shipping']:.2f}{'<br><small>+ εισαγ. %.2f</small>' % r['import_charges'] if r.get('import_charges') else ''}</td>"
                   f"<td>{r['landed']:.2f}</td><td>{ref}</td><td>{profit}</td>"
                   f"<td>{e(r.get('stage') or '')}<br><small>{e(j.get('verdict') or '-')} · {e(j.get('kind') or '')} · fake {e(str(j.get('fake_risk', '-')))}</small></td>"
                   f"<td>{_age(r.get('fetched_ts'), now)}<br><small>{checked}</small></td></tr>")
    page = f"""<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>eBay ευκαιρίες (shadow)</title>
<style>body{{font:14px system-ui;margin:16px;background:#fafafa;color:#222}}table{{border-collapse:collapse;width:100%}}td,th{{border-bottom:1px solid #ddd;padding:6px;vertical-align:top;text-align:left}}
img{{width:80px}}tr.elite,tr.sent{{background:#e8f6e8}}tr.dropped{{opacity:.5}}small{{color:#666}}@media(prefers-color-scheme:dark){{body{{background:#161616;color:#ddd}}tr.elite,tr.sent{{background:#1f3a1f}}td,th{{border-color:#333}}small{{color:#999}}}}</style>
<h1>eBay ευκαιρίες</h1><p>{e(summary)}</p><p><small>Τα στοιχεία των αγγελιών διαγράφονται μέσα σε 24 ώρες. Κάθε γραμμή δείχνει πόσο παλιά είναι τα δεδομένα της.</small></p>
<table><tr><th></th><th>Αγγελία</th><th>Τιμή €</th><th>Μεταφορικά €</th><th>Landed €</th><th>Αναφορά Vinted €</th><th>Κέρδος € (margin)</th><th>Στάδιο / κρίση</th><th>Ηλικία δεδομένων</th></tr>{''.join(trs) or '<tr><td colspan=9>Καμία υποψήφια.</td></tr>'}</table>"""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(page)
    os.replace(tmp, path)
    return path
