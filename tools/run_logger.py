"""tools/run_logger.py - every production run leaves a complete log, a short summary and one index line, and holds a liveness lock.

cli.py calls `relaunch()` first thing when a PRODUCTION command starts (project.PRODUCTION_COMMANDS). It starts the same command again as
a CHILD (stdout + stderr in one pipe), copies every line to the console and to run_logs/<run>.log (prefixed with the elapsed seconds),
and when the child ends writes run_logs/<run>.summary.md, appends one line to run_logs/index.jsonl and trims old logs.
The child inherits <PREFIX>_RUN_ID, so it never relaunches. Three levels of detail, read cheapest first (blueprint B2):
    index.jsonl (one line per run)  ->  <run>.summary.md (one page)  ->  <run>.log (everything; grep it, do not read it whole)

FAIL OPEN, deliberately: the logger is bookkeeping. If anything goes wrong BEFORE the child exists (unwritable folder, spawn error)
relaunch() returns and the program runs in this process as before. After the child started nothing in here can fail the run: the
child's exit code is always propagated and bookkeeping errors are swallowed. (The one thing that does stop a run is a POSITIVELY held
install lock: a run must not start in the middle of an install - see locks.enter_run.)
Off switch: environment <PREFIX>_RUNLOG=0 (then there is no liveness lock either - such a run is invisible to deploy and the controller).

Status in the index: ok / short ([summary] produced < requested) / interrupted / crashed (traceback) / refused (non-zero exit, no traceback).
Liveness lock: while the child runs the LAUNCHER holds run_logs/live/<run>.lock (tools/locks.py); the OS drops it on any death of the
launcher. Known gap: if only the launcher is killed (not its tree) the child runs on without a lock.
"""
import gzip
import json
import os
import re
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time

import common
import locks

S = common.S
GZIP_AFTER_DAYS, DROP_AFTER_DAYS, MAX_TOTAL_MB = 3, 60, 300
_INTERRUPT_CODES = (130, -2, 0xC000013A, 3221225786, -1073741510)
_URL_USERINFO = re.compile(r"([A-Za-z][A-Za-z0-9+.\-]*://)([^/\s:@]+):([^@\s/]+)@")
_SUMMARY = re.compile(r"^(?:\[\+\s*\d+s\]\s?)?\[summary\]\s+(.*)$", re.M)      # the log lines carry the elapsed-seconds prefix
_ERRORISH = re.compile(r"Traceback \(most recent call last\)|\[error\]|\bERROR\b|\[gatekeeper\] REFUSED|\bWARNING\b", re.I)


def new_run_id():
    return time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)


def load_secrets(root):
    """Values of the secret files (project.SECRET_FILES) whose KEY looks like a secret, longest first."""
    pat = re.compile(common.project().SECRET_KEY_PATTERN, re.I)
    vals = set()
    for name in common.project().SECRET_FILES:
        try:
            with open(os.path.join(root, name), encoding="utf-8-sig", errors="replace") as f:
                for line in f:
                    k, sep, v = line.strip().partition("=")
                    v = v.strip().strip('"').strip("'")
                    if sep and not k.startswith("#") and len(v) >= 4 and pat.search(k):
                        vals.add(v)
        except OSError:
            pass
    return sorted(vals, key=len, reverse=True)


def redact(line, secret_values=()):
    """Masks scheme://user:pass@ and every known secret value. Logs are read by assistants and pasted into chats."""
    line = _URL_USERINFO.sub(lambda m: m.group(1) + "***:***@", line)
    for v in secret_values:
        line = line.replace(v, "***")
    return line


def _clip(s, n):
    s = (s or "").strip()
    return s if len(s) <= n else s[:n - 3] + "..."


def digest(text):
    """A small, generic digest of a log: [summary] key=value numbers, error-ish lines. A project adds its own line shapes here."""
    d = {"requested": None, "produced": None, "problems": [], "tracebacks": text.count("Traceback (most recent call last)")}
    for m in _SUMMARY.finditer(text):
        for k, v in re.findall(r"(\w+)=(\d+)", m.group(1)):
            d[k] = int(v)
    seen = set()
    for line in text.splitlines():
        if _ERRORISH.search(line):
            key = re.sub(r"\d+", "#", line)[:80]
            if key not in seen:
                seen.add(key)
                d["problems"].append(_clip(re.sub(r"^\[\+\s*\d+s\]\s?", "", line), 200))
    d["first_error"] = d["problems"][0] if d["problems"] else None
    d["interrupted"] = "KeyboardInterrupt" in text
    d["is_short"] = d["requested"] is not None and d["produced"] is not None and d["produced"] < d["requested"]
    return d


def classify(exit_code, dg):
    if exit_code in _INTERRUPT_CODES or (exit_code != 0 and dg.get("interrupted")):
        return "interrupted"
    if exit_code != 0:
        return "crashed" if dg.get("tracebacks") else "refused"
    return "short" if dg.get("is_short") else ("interrupted" if dg.get("interrupted") else "ok")


def retention(log_dir, keep_run=None, now=None):
    """gzip raw logs older than 3 days; drop raw logs older than 60 days or beyond 300 MB in total. Index and summaries stay."""
    now = now or time.time()
    try:
        names = os.listdir(log_dir)
    except OSError:
        return
    for name in names:
        p = os.path.join(log_dir, name)
        if name.endswith(".log") and (keep_run is None or keep_run not in name):
            try:
                mtime = os.path.getmtime(p)
                if now - mtime > GZIP_AFTER_DAYS * 86400:
                    with open(p, "rb") as src, gzip.open(p + ".gz", "wb") as dst:
                        dst.writelines(src)
                    os.utime(p + ".gz", (mtime, mtime))          # keep the age: otherwise the drop-after-60-days rule never sees a gzipped log as old
                    os.remove(p)
            except OSError:
                pass
    raw = sorted((os.path.getmtime(os.path.join(log_dir, n)), os.path.getsize(os.path.join(log_dir, n)), n)
                 for n in os.listdir(log_dir) if n.endswith((".log", ".log.gz")))
    total = sum(r[1] for r in raw)
    for mtime, size, name in raw:
        if ((now - mtime > DROP_AFTER_DAYS * 86400) or total > MAX_TOTAL_MB * 1048576) and not (keep_run and keep_run in name):
            try:
                os.remove(os.path.join(log_dir, name))
                total -= size
            except OSError:
                pass


def finalize(info, exit_code):
    """After the child ended: exit line, summary.md, index line, retention. Never raises."""
    try:
        dur = round(time.time() - info["t0"], 1)
        try:
            with open(info["log_path"], encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            text = ""
        dg = digest(text)
        status = classify(exit_code, dg)
        first_error = dg["first_error"] or (text.splitlines()[-1] if text.strip() and status in ("refused", "crashed", "interrupted") else None)
        try:
            with open(info["log_path"], "a", encoding="utf-8", newline="\n") as f:
                f.write(f"# exit: code={exit_code} status={status} duration={dur}s\n")
        except OSError:
            pass
        summary = os.path.join(info["log_dir"], info["run"] + ".summary.md")
        with open(summary, "w", encoding="utf-8", newline="\n") as f:
            f.write(f"# run {info['run']} - {status} (exit {exit_code}, {dur}s)\n\n```\n{info['cmd_line']}\n```\n\n")
            f.write(f"- requested {dg['requested']}, produced {dg['produced']}; tracebacks {dg['tracebacks']}\n")
            f.writelines(f"- {_clip(p, 160)}\n" for p in dg["problems"][:8])
            if status in ("crashed", "refused"):
                f.write("\n## last log lines\n```\n" + "\n".join(_clip(l, 300) for l in text.splitlines()[-25:]) + "\n```\n")
        line = {"run": info["run"], "status": status, "exit": exit_code, "started": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(info["t0"])),
                "duration_s": dur, "argv": info["argv"], "host": info["host"], "target": info.get("target"),
                "requested": dg["requested"], "produced": dg["produced"], "tracebacks": dg["tracebacks"],
                "first_error": _clip(first_error, 240) if first_error else None, "log": info["log_path"], "summary": summary}
        with open(os.path.join(info["log_dir"], "index.jsonl"), "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps({k: v for k, v in line.items() if v is not None}, ensure_ascii=False) + "\n")
        retention(info["log_dir"], keep_run=info["run"])
        return status
    except Exception:
        return None


def _keep_awake(on):
    """Windows: no automatic sleep while a run lives (the display may still turn off). Fail open."""
    try:
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000001 if on else 0x80000000)
    except Exception:
        pass


def _pump(proc, logf, t0, secret_values):
    console_ok = log_ok = True
    while True:
        try:
            raw = proc.stdout.readline()
        except KeyboardInterrupt:
            continue
        except Exception:
            break
        if not raw:
            break
        line = redact(raw.decode("utf-8", errors="replace").rstrip("\r\n"), secret_values)
        if console_ok:
            try:
                sys.stdout.write(line + "\n")
                sys.stdout.flush()
            except Exception:
                console_ok = False                 # console closed: keep logging
        if log_ok:
            try:
                logf.write(f"[+{int(time.time() - t0):>5d}s] {line}\n")
                logf.flush()
            except Exception:
                log_ok = False


def relaunch(argv=None):
    """Runs the current command as a logged child and exits with the child's exit code. Returns (so the caller runs the program
    in-process) ONLY when the child could not be started."""
    prefix_run, off = S.env_name("RUN_ID"), S.env_name("RUNLOG")
    try:
        if os.environ.get(prefix_run) or os.environ.get(off) == "0":
            return
        argv = list(sys.argv if argv is None else argv)
        root = S.root()
        run_lock, problem = locks.enter_run(root)          # a run's byte FIRST, then the install lock (ordering: locks.py)
        if problem:
            print(f"[run-log] {problem}")
            raise SystemExit(75)
        log_dir = S.log_dir()
        os.makedirs(log_dir, exist_ok=True)
        run, t0 = new_run_id(), time.time()
        secret_values = load_secrets(root)
        log_path = os.path.join(log_dir, run + ".log")
        target = next((argv[i + 1] for i, a in enumerate(argv[:-1]) if a == "--target"), None)
        info = {"run": run, "log_dir": log_dir, "log_path": log_path, "t0": t0, "argv": [redact(a, secret_values) for a in argv[1:]],
                "host": socket.gethostname(), "target": target,
                "cmd_line": redact(" ".join([os.path.basename(argv[0])] + argv[1:]), secret_values)}
        logf = open(log_path, "w", encoding="utf-8", newline="\n")
        logf.write("\n".join([f"# run: {run}", f"# started: {time.strftime('%Y-%m-%d %H:%M:%S')}", f"# argv: {info['cmd_line']}",
                              f"# python: {sys.version.split()[0]}"]) + "\n")
        logf.flush()
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        env[prefix_run] = run
        proc = subprocess.Popen([sys.executable] + argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=os.getcwd(), env=env)
    except SystemExit:
        raise
    except Exception:
        return                                              # fail open: nothing started, the program runs in this process

    # ---- from here on the child exists: never raise, never return, always exit with the child's code
    try:
        signal.signal(signal.SIGINT, lambda *_: None)       # a handler, not SIG_IGN: an ignored SIGINT is inherited by the child on POSIX
    except Exception:
        pass
    pump = threading.Thread(target=_pump, args=(proc, logf, t0, secret_values), daemon=True)
    pump.start()
    live = None
    try:
        live = locks.acquire(os.path.join(locks.live_dir(root), run + ".lock"),
                             {"run": run, "child_pid": proc.pid, "started_ts": t0, "argv": info["argv"], "target": target})
    except Exception:
        pass                                                # no lock = invisible run, but the run goes on exactly as before
    _keep_awake(True)
    while True:
        try:
            code = proc.wait()
            break
        except KeyboardInterrupt:
            continue
        except Exception:
            code = 1
            break
    _keep_awake(False)
    pump.join(timeout=8)                                    # an orphaned worker holding the pipe must not hang us
    if live:
        live.release()
    if run_lock:
        run_lock.release(remove=False)
    try:
        logf.close()
    except Exception:
        pass
    status = finalize(info, code)
    if status and status != "ok":
        print(f"[run-log] {status} - summary: run_logs/{run}.summary.md")
    raise SystemExit(128 - code if code is not None and code < 0 else (code if code is not None else 1))
