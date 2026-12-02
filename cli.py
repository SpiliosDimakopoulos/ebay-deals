"""cli.py - the thin entry point. It parses arguments, sets up the shell (logging, locks) and calls core/. No decisions live here beyond the order of the steps.

    python cli.py init                                   create the store and folders, check the .env and the Vinted worker (1 title)
    python cli.py run [--force] [--dry] [--modes new,auction] [--max-pages N] [--max-calls N] [--judge-calls N]
                                                         one slot: sweep -> value -> judge -> elite (fresh getItem) -> publish -> HTML -> purge
    python cli.py status                                 calls today / cap, candidates per stage, age of vinted_ref, the last problem
    python cli.py resolve KEY --bought EUR | --skipped | --sold EUR      the owner's own numbers for an alert that was sent (Phase 3)
    python cli.py resolve-publication KEY --arrived|--not-arrived        close an uncertain Telegram publication after looking at the chat
    python cli.py probe categories [--apply]             one call per query: the EBAY_DE category id; written to queries.json only with --apply

Shadow mode (Phase 1): config/mode.json {"telegram": false} - HTML only, nothing leaves, elite rows stay in stage 'elite'. --dry never sends either.
"""
import argparse
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "tools")]          # core/, adapters/ and the tools the shell uses

import common                                               # noqa: E402
import locks                                                # noqa: E402
import project                                              # noqa: E402
import run_logger                                           # noqa: E402
from adapters import ebay_source                            # noqa: E402
from core import actions, gatekeeper, judge, report, rules, schedule, settings, state, sweep, value   # noqa: E402


def cmd_init(a):
    for d in (settings.state_dir(), settings.outbox_dir(), settings.control_dir()):
        os.makedirs(d, exist_ok=True)
    state.connect().close()
    bad = rules.check_env_keys(gatekeeper._env_keys())
    keys = gatekeeper._env_keys()
    print(f"[init] store {settings.db_path()}")
    print(f"[init] .env: {'EBAY keyset present' if {'EBAY_CLIENT_ID', 'EBAY_CLIENT_SECRET'} <= keys else 'EBAY keyset MISSING'}" + (f" - {bad}" if bad else ""))
    ok, note = value.refresh_vinted_ref()
    print(f"[init] {note}")
    if not ok:
        return 1
    try:
        terms = value.load_title_terms()
        res = value.run_worker([{"key": "t", "niche": "watches", "title": value.translate("Seiko 5 Automatik Herren Uhr SNK809", terms), "brand_hint": None}])
        r = res.get("t") or {}
        print(f"[init] worker: model_key={r.get('model_key')} level={r.get('level')} sellers={r.get('sellers')} error={r.get('error')}")
        return 0 if r.get("model_key") and not r.get("error") and not bad else 1
    except Exception as e:
        print(f"[init] worker FAILED: {type(e).__name__}: {str(e)[:200]}")
        return 1


def _coverage(conn):
    rows = state.candidates(conn)
    n = len(rows)
    good = sum(1 for r in rows if r.get("ref_level") in rules.ELITE_LEVELS and (r.get("ref_sellers") or 0) >= rules.ELITE_MIN_REF_SELLERS)
    return n, good


def cmd_run(a):
    lock, why = locks.account_lock("ebay/collect", {"cmd": "run"})
    if lock is None:
        print(f"[error] {why}")
        return 3
    conn = state.connect()
    try:
        return _run(a, conn)
    finally:
        conn.close()                                        # a held handle blocks every later rename / restore of the store on Windows


def _run(a, conn):
    try:
        slots = schedule.load()["slots"]
    except ValueError as e:
        print(f"[error] {e}")
        return 2
    now = time.time()
    slot = None if a.force else schedule.slot_for(conn, slots, now)
    if not a.force and slot is None:
        print("[run] nothing due")
        return 0
    hour, modes = (slot if slot else (None, [m for m in a.modes.split(",") if m]))
    mode_cfg = value.load_mode()
    send = mode_cfg["telegram"] and not a.dry
    run_stats = {"mode": modes, "telegram": send}
    state.purge(conn)                                                       # at the start and at the end (HARD RULE 2)
    stopped = None
    terms = value.load_title_terms()
    usable, note = value.refresh_vinted_ref(now)
    print(f"[vinted_ref] {note}")
    if not usable:
        state.log_event(conn, "vinted_ref_unusable", {"note": note})
        stopped = note

    # ---- 1. sweep
    fresh, transient = [], {}
    sweep_stats = {}
    why = gatekeeper.collect_refusal()
    if why:
        print(f"[sweep] not started: {why}")
        state.log_event(conn, "sweep_refused", {"why": why})
        stopped = stopped or why
    elif not stopped:
        source = ebay_source.EbaySource(conn, max_calls=min(rules.SLOT_CALL_CAP, a.max_calls or rules.SLOT_CALL_CAP))
        plan = sweep.plan_slot(value.load_queries(), value.load_countries(), modes, hour)
        fresh, sweep_stats = sweep.run_sweep(conn, source, plan, now, max_pages=a.max_pages or rules.MAX_PAGES_FIRST_RUN)
        stopped = sweep_stats.get("stopped")
        for c in fresh:                                                     # the sweep stored them already (O2)
            transient[c["key"]] = c.get("_transient") or {}
        print(f"[sweep] pairs={sweep_stats['pairs']} calls={source.made} pages={sweep_stats['pages']} items={sweep_stats['items']} new={sweep_stats['new']} "
              f"accepted={sweep_stats['accepted']} dropped={sweep_stats['dropped']} rejected_pages={sweep_stats['rejected_pages']}"
              + (f" STOPPED: {stopped}" if stopped else ""))
    calls_run = sweep_stats.get("calls", 0)

    # ---- 2. value (every candidate that has not been judged yet is valued again: the Vinted copy changes daily)
    todo = value.to_value(state.candidates(conn), set(transient), {q["niche"] for q in value.load_queries()}, refreshed=(note == "vinted_ref refreshed"))
    for c in todo:
        c["_transient"] = transient.get(c["key"], {})
    verdicts, stats, worker_failed = {}, {}, None
    if usable and todo:
        try:
            res = value.run_worker([value.worker_request(c, terms) for c in todo])
            for c in todo:
                value.apply_ref(c, res.get(c["key"]))
                c["stage"] = "queued" if value.passes_pre_gate(c) else "valued"
                state.upsert_candidate(conn, c, now)
        except Exception as e:
            worker_failed = f"{type(e).__name__}: {str(e)[:200]}"
            print(f"[value] FAILED: {worker_failed} - nothing is valued, no alert can leave")
            state.log_event(conn, "worker_failed", {"why": worker_failed})
    elif not usable:
        worker_failed = "vinted_ref unusable"
    print(f"[value] candidates={len(todo)} stages={state.stage_counts(conn)}")

    # ---- 3. judge (Haiku, batches of 30, bucket ebay_judge)
    queue = sorted((c for c in todo if c["stage"] == "queued"), key=value.queue_order) if not worker_failed else []
    judged_rows = []
    if queue:
        left = common.claude_calls_left(rules.JUDGE_MAX_CALLS, bucket=judge.BUCKET)
        if left <= 0:
            print(f"[judge] the day's {rules.JUDGE_MAX_CALLS} Claude calls are used: {len(queue)} candidate(s) wait in the queue")
        else:
            per_slot = a.judge_calls or rules.JUDGE_CALLS_PER_SLOT
            queue = queue[:per_slot * rules.JUDGE_BATCH]
            report.download_photos(queue, settings.photo_dir(time.strftime("%Y%m%d")))
            verdicts = judge.judge(queue, settings.photo_dir(time.strftime("%Y%m%d")), lambda: common.claude_allowed(rules.JUDGE_MAX_CALLS, bucket=judge.BUCKET),
                                   common.claude_env(), refund=lambda: common.claude_refund(bucket=judge.BUCKET), stats=stats, max_calls=per_slot) or {}
            by_key = {c["key"]: c for c in queue}
            for key, j in verdicts.items():
                c = by_key[key]
                state.record_judgement(conn, key, j, judge.prompt_hash())
                if value.rekey(c, j, terms):                                  # the judge named the model: re-value (D22)
                    c["_rekeyed"] = True
                c["_judge"] = j
                state.upsert_candidate(conn, dict(c, stage="judged"), now)
                c["stage"] = "judged"
                judged_rows.append(c)
        print(f"[judge] queued={len(queue)} judged={len(verdicts)} {stats}")

    # ---- 4. elite: the whole gate, after a fresh getItem (<= 40 a day) - HARD RULE 2
    elite, source2 = [], None
    why_not = {}                                    # E5: WHY each judged candidate did not become elite - counts only, no listing data

    def not_elite(reasons):
        for r in reasons:
            why_not[r] = why_not.get(r, 0) + 1

    for c in judged_rows:
        j = c["_judge"]
        early = [r for r, hit in (("judge: not a deal / not a whole item", j.get("verdict") != "deal" or j.get("kind") != "item"),
                                  ("fake word in the title", bool(c.get("_fake_word"))),
                                  ("below the pre-gate after the rekey", not value.passes_pre_gate(c))) if hit]
        if early:
            not_elite(early)
            continue
        ceiling = c.get("_max_fake")
        ok, why = rules.elite_gate(c, j, ceiling, {"available": True, "days": None, "feedback": 10 ** 9})     # everything the fresh check cannot change
        if not ok:
            not_elite(why)
            continue
        if state.calls_today(conn, kind="item") >= rules.GET_ITEM_MAX_PER_DAY or gatekeeper.collect_refusal("item"):
            print("[elite] fresh getItem not possible (cap or refusal): the candidate stays 'judged'")
            not_elite(["fresh getItem not possible (cap or refusal)"])
            continue
        try:
            source2 = source2 or ebay_source.EbaySource(conn, max_calls=rules.GET_ITEM_MAX_PER_DAY + 5)
            item = source2.get_item(c["item_id"])
            calls_run += 1
        except Exception as e:
            print(f"[elite] getItem failed ({type(e).__name__}); the candidate stays 'judged'")
            not_elite(["fresh getItem failed"])
            continue
        c["_fresh"] = value.apply_fresh(c, item)
        ok, why = rules.elite_gate(c, j, ceiling, c["_fresh"])
        c["stage"] = "elite" if ok else "dropped"
        state.upsert_candidate(conn, c, now)
        if ok:
            elite.append(c)
        else:
            print(f"[elite] dropped after the fresh check: {'; '.join(why)}")
            not_elite(why)
            state.log_event(conn, "fresh_drop", {"key": c["key"], "why": c["_fresh"].get("why"), "shipping_type": c.get("shipping_type"),
                                                 "reasons": why})
    print(f"[elite] {len(elite)} elite" + (f"; not elite: {why_not}" if why_not else ""))

    # ---- 5. publish (Telegram only when mode.json says so; shadow = HTML only)
    sent = 0
    day = time.strftime("%Y%m%d")
    if send and elite:
        import adapters
        room = max(0, rules.WEEKLY_CAP - state.notified_since(conn, rules.week_start()))
        fresh_elite = [dict(c, stage="elite") for c in elite if not state.is_notified(conn, c["key"])][:room]
        texts = report.messages(fresh_elite, day)
        outbox = settings.outbox_dir()
        os.makedirs(outbox, exist_ok=True)
        stamp = time.strftime("%H%M%S")
        for i, t in enumerate(texts, 1):
            common.atomic_write(os.path.join(outbox, f"ebay_{day}_{stamp}_{i}.txt"), t)
        for r in actions.run_publish(conn, "telegram", "owner", len(texts), adapters.get("telegram")):
            print(f"[telegram] {r['name']}: {r['status']}" + (f" - {r['reason']}" if r.get("reason") else ""))
            sent += r["status"] == "ok"
        if sent:
            for c in fresh_elite:
                state.mark_notified(conn, c["key"])
                state.record_outcome_sent(conn, c)
                state.set_stage(conn, c["key"], "sent")
    elif send and time.localtime(now).tm_wday == 6 and not state.notified_since(conn, now - rules.HEARTBEAT_DAYS * 86400)             and now - (state.last_event_ts(conn, "heartbeat") or 0) > (rules.HEARTBEAT_DAYS - 0.5) * 86400:
        import adapters                                     # Sunday: a silent week gets one line, so silence is not read as a breakdown
        os.makedirs(settings.outbox_dir(), exist_ok=True)
        common.atomic_write(os.path.join(settings.outbox_dir(), f"ebay_{day}_{time.strftime('%H%M%S')}_1.txt"), report.heartbeat(day, len(state.candidates(conn))))
        for r in actions.run_publish(conn, "telegram", "owner", 1, adapters.get("telegram")):
            print(f"[telegram] heartbeat {r['status']}")
            if r["status"] == "ok":
                state.log_event(conn, "heartbeat", {})
    elif elite:
        print(f"[publish] shadow mode ({'--dry' if a.dry else 'mode.json telegram:false'}): {len(elite)} elite shown in the HTML only")

    # ---- 6. HTML, purge, bookkeeping
    rows = report.merge(state.candidates(conn), state.latest_judgements(conn))
    for r in rows:
        r["_fresh"] = next((c["_fresh"] for c in elite if c["key"] == r["key"]), None)
    n_cand, n_good = _coverage(conn)
    summary = (f"{time.strftime('%d/%m/%Y %H:%M')} · slot {hour if hour is not None else 'χειροκίνητο'} {','.join(modes)} · κλήσεις {calls_run} · "
               f"υποψήφιες {n_cand} · στάδια {state.stage_counts(conn)} · κάλυψη model/type n≥{rules.ELITE_MIN_REF_SELLERS}: {n_good}/{n_cand}"
               + (f" · ΣΤΑΜΑΤΗΣΕ: {stopped}" if stopped else "") + (" · SHADOW" if not send else ""))
    print(f"[report] {report.write_html(rows, summary, now=time.time())}")
    state.log_event(conn, "run_done", {"modes": modes, "hour": hour, "calls": calls_run, "stages": state.stage_counts(conn), "elite": len(elite), "sent": sent,
                                         "judge": stats, "coverage": [n_good, n_cand], "stopped": stopped, "dry": a.dry, "not_elite": why_not})
    if slot and not stopped:
        state.mark_slot_done(conn, schedule.today_key(now), slot[0])
    purged = state.purge(conn)
    print(f"[coverage] {n_good}/{n_cand} candidates with a model/type reference and ref_sellers >= {rules.ELITE_MIN_REF_SELLERS}" + (f" ({n_good / n_cand:.0%})" if n_cand else ""))
    print(f"[summary] requested={len(todo)} produced={len(verdicts)} calls={calls_run} elite={len(elite)} notified={sent} purged={purged}")
    return 1 if (stopped or worker_failed) else 0


def nothing_to_do_today(argv=None):
    """The hourly task's early exit (before the run logger, so idle hours leave no log): no schedule slot is due."""
    argv = sys.argv[1:] if argv is None else argv
    if "--force" in argv:
        return False
    try:
        conn = state.connect()
        try:
            return schedule.slot_for(conn, schedule.load()["slots"]) is None
        finally:
            conn.close()
    except (state.StateError, ValueError):
        return False                                        # let the run start and report the broken store or schedule


def cmd_status(a):
    conn = state.connect()
    try:
        used = state.calls_today(conn)
        print(f"calls today: {used} of {rules.DAILY_CALL_CAP} (token requests not counted); getItem today: {state.calls_today(conn, kind='item')} of {rules.GET_ITEM_MAX_PER_DAY}")
        print(f"mode: {value.load_mode()}  paused: {rules.check_not_blocked(state.last_block_ts(conn)) or 'no'}")
        print(f"candidates by stage: {state.stage_counts(conn)}")
        age = value.ref_age_h()
        print(f"vinted_ref age: {'missing' if age is None else f'{age:.1f} h'}")
        row = conn.execute("SELECT ts, type, detail FROM events WHERE type IN ('page_rejected','worker_failed','sweep_refused','vinted_ref_unusable') ORDER BY ts DESC LIMIT 1").fetchone()
        print("last problem: " + (f"{time.strftime('%d/%m %H:%M', time.localtime(row[0]))} {row[1]} {row[2][:150]}" if row else "none"))
        for key, name, dest, acc, ts in state.uncertain(conn):
            print(f"UNCERTAIN {key} {name} {dest}/{acc} - check the chat, then: python cli.py resolve-publication {key} --arrived|--not-arrived")
        return 0
    finally:
        conn.close()


def cmd_resolve(a):
    conn = state.connect()
    try:
        if a.bought is not None:
            state.resolve_outcome(conn, a.key, "bought", bought=a.bought)
        elif a.sold is not None:
            state.resolve_outcome(conn, a.key, "sold", sold=a.sold)
        else:
            state.resolve_outcome(conn, a.key, "skipped")
        print(f"[resolve] {a.key} updated")
        return 0
    finally:
        conn.close()


def cmd_resolve_publication(a):
    conn = state.connect()
    try:
        state.resolve_uncertain(conn, a.key, bool(a.arrived), "owner via cli")
        print(f"[resolve-publication] {a.key} closed as {'arrived' if a.arrived else 'not arrived'}")
        return 0
    finally:
        conn.close()


def cmd_probe(a):
    import probe_categories
    return probe_categories.run(apply=a.apply)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="cli.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init").set_defaults(fn=cmd_init)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    p = sub.add_parser("run")
    p.add_argument("--force", action="store_true", help="run now whatever the schedule says (a manual run never uses up a slot)")
    p.add_argument("--dry", action="store_true", help="never send Telegram (the Phase 1 default comes from config/mode.json)")
    p.add_argument("--modes", default="new", help="with --force: new,auction")
    p.add_argument("--max-pages", type=int, default=None, help="pages per (query, country) and day (default rules.MAX_PAGES_FIRST_RUN)")
    p.add_argument("--max-calls", type=int, default=None, help="this run's own Browse call limit (default rules.SLOT_CALL_CAP)")
    p.add_argument("--judge-calls", type=int, default=None, help="judge calls of this run (default: whatever the day's cap leaves)")
    p.set_defaults(fn=cmd_run)
    p = sub.add_parser("resolve")
    p.add_argument("key")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--bought", type=float)
    g.add_argument("--sold", type=float)
    g.add_argument("--skipped", action="store_true")
    p.set_defaults(fn=cmd_resolve)
    p = sub.add_parser("resolve-publication")
    p.add_argument("key")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--arrived", action="store_true")
    g.add_argument("--not-arrived", action="store_true")
    p.set_defaults(fn=cmd_resolve_publication)
    p = sub.add_parser("probe")
    p.add_argument("what", choices=("categories",))
    p.add_argument("--apply", action="store_true", help="write the category ids into config/queries.json (only with the owner's yes)")
    p.set_defaults(fn=cmd_probe)
    a = ap.parse_args(sys.argv[1:] if argv is None else argv)
    return a.fn(a)


if __name__ == "__main__":
    if sys.argv[1:2] == ["run"] and nothing_to_do_today():
        sys.exit(0)
    if len(sys.argv) > 1 and sys.argv[1] in project.PRODUCTION_COMMANDS:
        run_logger.relaunch()                               # returns only if the logger could not start (fail open)
    sys.exit(main())
