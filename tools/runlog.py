"""tools/runlog.py - read the run history that run_logger.py writes (run_logs/index.jsonl). Cheapest level first.

    python tools/runlog.py list [--days N]       one line per run (default 14 days), problems marked with '!'
    python tools/runlog.py show <id|last>        the summary page of a run (id may be a unique part); the raw log path is printed last
    python tools/runlog.py errors [--days N]     the problems grouped across runs (first error text, statuses)
Read the raw log only with grep: run_logs/<run>.log (older than 3 days: .log.gz).
"""
import collections
import datetime
import os
import re
import sys

import common


def out(s=""):
    try:
        print(s)
    except UnicodeEncodeError:
        sys.stdout.buffer.write((s + "\n").encode("utf-8", "replace"))


def load():
    runs = {r["run"]: r for r in common.read_index_rows(common.S.log_dir()) if r.get("run")}
    return sorted(runs.values(), key=lambda r: r.get("started", ""))


def since(runs, days):
    cut = (datetime.datetime.now() - datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
    return [r for r in runs if r.get("started", "") >= cut]


def days_arg(args, default=14):
    if "--days" in args:
        try:
            return float(args[args.index("--days") + 1])
        except (IndexError, ValueError):
            raise SystemExit("--days needs a number")
    return default


def cmd_list(args):
    runs = since(load(), days_arg(args))
    if not runs:
        return out("no runs in the index for that period")
    bad = 0
    for r in runs:
        flag = " " if r.get("status") == "ok" else "!"
        bad += flag == "!"
        nums = f"made {r.get('produced', '?')}/{r.get('requested', '?')}" if r.get("requested") is not None else ""
        out(f"{flag} {r['run']}  {r.get('started', '')[5:16]}  {r.get('status', '?'):<11} exit {r.get('exit', '?'):<4} {r.get('duration_s', '?'):>6}s  "
            f"{nums:<14} {r.get('target') or '':<10} {' '.join(r.get('argv', []))[:50]}")
        if flag == "!" and r.get("first_error"):
            out(f"      {r['first_error'][:150]}")
    out(f"{len(runs)} run(s), {bad} not ok")


def cmd_show(args):
    runs = load()
    if not args or not runs:
        raise SystemExit("usage: runlog.py show <id|last>   (and there must be runs in the index)")
    hit = [runs[-1]] if args[0] == "last" else [x for x in runs if args[0] in x["run"]]
    if len(hit) != 1:
        raise SystemExit(f"'{args[0]}' matches {len(hit)} runs")
    r = hit[0]
    sp = os.path.join(common.S.log_dir(), r["run"] + ".summary.md")
    out(open(sp, encoding="utf-8", errors="replace").read().rstrip() if os.path.exists(sp) else str(r))
    log = os.path.join(common.S.log_dir(), r["run"] + ".log")
    out(f"\nraw log: {log if os.path.exists(log) else log + '.gz (or dropped by retention)'}   (use grep, do not read it whole)")


def cmd_errors(args):
    runs = since(load(), days_arg(args))
    bad = [r for r in runs if r.get("status") != "ok"]
    groups = collections.defaultdict(list)
    for r in bad:
        groups[(r.get("status"), re.sub(r"\d+", "#", r.get("first_error") or "(no error text)")[:110])].append(r)
    out(f"{len(runs)} run(s) in the period, {len(bad)} not ok")
    for (status, text), rs in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        out(f"- {status} x{len(rs)}: {text}\n    runs: {', '.join(r['run'] for r in rs[-4:])}")


COMMANDS = {"list": cmd_list, "show": cmd_show, "errors": cmd_errors}

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        out(__doc__)
        raise SystemExit(0 if len(sys.argv) < 2 else 2)
    COMMANDS[sys.argv[1]](sys.argv[2:])
