"""tools/selfcheck.py - ONE command that runs the project's own checks and writes ONE result for the dashboard.

    python tools/selfcheck.py                  # every check: all tests/test_*.py + the import check. Result: state/selfcheck.json
    python tools/selfcheck.py --list           # the checks and their timeouts
    python tools/selfcheck.py --only test_gatekeeper,import_core
    python tools/selfcheck.py --quick          # only project.POST_INSTALL_TESTS (what deploy runs right after an install)
    python tools/selfcheck.py --no-write       # do not write state/selfcheck.json (deploy uses this)

Each check runs in a CHILD process (own timeout, killed with its children when it hangs), in a temp working folder, with every
<PREFIX>_* variable removed - a test builds its own sandbox project and can never be pointed at the real data by an inherited variable.
Nothing is written except state/selfcheck.json and, for failed checks only, state/selfcheck_logs/<name>.txt.
It refuses to start while a production run is live (the checks are CPU heavy): it prints "skipped: run live", exits 0 and leaves the
previous result as it is. It runs at LOW priority. Checks run 3 at a time.
selfcheck.json: {"ts", "duration_s", "ok", "warnings": [kit-origin texts, never a failure], "checks": [{"name", "status": ok|fail|skipped|timeout, "seconds", "detail"}]}
"""
import concurrent.futures
import glob
import os
import re
import shutil
import sys
import tempfile
import time

import common
import kit_origin
import locks

CODE = common.CODE
DEFAULT_TIMEOUT = 300
JOBS = 3


def checks(quick=False):
    """[(name, argv after python, timeout)]: the import check, then one entry per tests/test_*.py."""
    names = sorted(os.path.basename(p)[:-3] for p in glob.glob(os.path.join(CODE, "tests", "test_*.py")))
    if quick:
        names = [n for n in names if n in common.project().POST_INSTALL_TESTS]
    out = [("import_core", ["-c", "import sys; sys.path.insert(0, r'%s'); import project, core.settings, core.state, core.rules, core.gatekeeper, "
            "core.value, core.judge, core.actions, adapters.ports, adapters.ebay_source; print('import ok')" % CODE], 120)]
    return out + [(n, [os.path.join(CODE, "tests", n + ".py")], DEFAULT_TIMEOUT) for n in names]


def first_failing_line(text):
    """The line that says what failed: the last line of a traceback, else the first line that mentions a failure, else the last line."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if not lines:
        return "no output"
    if any(l.startswith("Traceback") for l in lines):
        return lines[-1][:300]
    return next((l[:300] for l in lines if re.search(r"\b(FAIL|FAILED|ERROR|AssertionError|Error)\b", l)), lines[-1][:300])


def evaluate(name, argv, timeout, work):
    env = {k: v for k, v in os.environ.items() if not k.startswith(common.project().ENV_PREFIX + "_")}
    env.update(PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
    cwd = tempfile.mkdtemp(prefix="cwd_", dir=work)
    rc, out, secs = common.run_child([common.python_exe()] + argv, cwd, env, timeout)
    if rc is None:
        return {"name": name, "status": "timeout", "seconds": round(secs, 1), "detail": f"no answer after {timeout} s"}, out
    status = "ok" if rc == 0 else "fail"
    return {"name": name, "status": status, "seconds": round(secs, 1), "detail": "" if rc == 0 else first_failing_line(out)}, out


def run_all(only=None, quick=False):
    work = tempfile.mkdtemp(prefix="kit_selfcheck_")
    todo = [c for c in checks(quick) if not only or c[0] in only]
    t0, results, logs = time.time(), [], {}
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=JOBS) as ex:
            futs = [ex.submit(evaluate, n, a, t, work) for n, a, t in todo]
            for (n, _a, _t), fu in zip(todo, futs):
                try:
                    res, out = fu.result()
                except Exception as e:                       # a broken check must not stop the others
                    res, out = {"name": n, "status": "fail", "seconds": 0, "detail": f"selfcheck error: {e!r}"[:300]}, repr(e)
                results.append(res)
                if res["status"] in ("fail", "timeout"):
                    logs[n] = out
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return {"ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t0)), "duration_s": round(time.time() - t0, 1),
            "ok": not logs, "checks": results}, logs


def summary_line(res):
    c = res["checks"]
    bad = [x for x in c if x["status"] in ("fail", "timeout")]
    text = f"Αυτοέλεγχος: {sum(1 for x in c if x['status'] == 'ok')} από {len(c)} ΟΚ"
    if bad:
        text += f", {len(bad)} απέτυχαν ({'; '.join(x['name'] + ': ' + x['detail'][:80] for x in bad[:3])})"
    return text + f" - {res['duration_s']:.0f} s."


def main(argv=None):
    common.low_priority()
    argv = sys.argv[1:] if argv is None else argv
    if "--list" in argv:
        for n, a, t in checks("--quick" in argv):
            print(f"{n:28s} timeout {t} s")
        return 0
    only = set(argv[argv.index("--only") + 1].split(",")) if "--only" in argv else None
    if only and only - {c[0] for c in checks()}:
        print("Άγνωστα checks: " + ", ".join(sorted(only - {c[0] for c in checks()})) + "  (δες --list)")
        return 2
    live, why = locks.production_live()
    if live:
        print(f"Αυτοέλεγχος: skipped: run live ({why}) - ο έλεγχος θα γίνει όταν τελειώσει (το προηγούμενο αποτέλεσμα μένει όπως ήταν).")
        return 0
    res, logs = run_all(only, "--quick" in argv)
    res["warnings"] = kit_origin.warnings()                      # a changed vinted-deals source is a WARNING, never a failure (docs/KIT_ORIGIN.md)
    print(summary_line(res))
    for w in res["warnings"]:
        print("ΠΡΟΣΟΧΗ (kit origin): " + w)
    for n, o in logs.items():
        print(f"--- {n} (tail)\n" + "\n".join(o.strip().splitlines()[-12:]))
    if "--no-write" not in argv:
        log_dir = os.path.join(common.S.state_dir(), "selfcheck_logs")
        shutil.rmtree(log_dir, ignore_errors=True)               # only the last run's failures are kept
        for n, text in logs.items():
            common.atomic_write(os.path.join(log_dir, n + ".txt"), text)
        common.atomic_json(os.path.join(common.S.state_dir(), "selfcheck.json"), res)
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
