"""tools/selfheal.py - the system looks after its own environment: scheduled tasks, external tools, python packages, disk, config
completeness (key NAMES only), clock, STOP / PAUSE age, state backup.  Blueprint B14 (self-healing).

    python tools/selfheal.py            # report only
    python tools/selfheal.py --apply    # also repair what is safe: recreate a MISSING scheduled task, re-enable a DISABLED one
    python tools/selfheal.py --quiet    # print only problems
    python tools/selfheal.py --out PATH # write the JSON result there instead of state/selfheal.json

NEVER repaired, only reported: a task whose action differs from the expected one (the owner may have changed it on purpose), missing
tools, missing packages, low disk, empty config values. Nothing is ever installed, no permission is ever changed.
SECRETS: the secrets file is read for key names and "is the value empty" only; no value, length or fragment is kept, printed or written.
check(root, cfg, env=None) -> findings {"key", "ok", "severity" (info|warn|block), "text_gr", "fixed"}. `env` injects the outside world for
tests: runner(cmd)->(rc, stdout), which(name), disk_usage(path), now(), pyimport(mods)->[failed], apply, create_task, enable_task, pythonw.
The controller reads state/selfheal.json (ignored when older than 3 hours = the check stopped running); a `block` finding stops launches.
"""
import json
import locale
import os
import shutil
import subprocess
import sys
import time

import common

P = common.project()
HOUR = 3600.0
PAUSE_NOTE_AFTER_H, CLOCK_SLACK_S, BACKUP_MAX_AGE_H = 24, 300, 24


def F(key, ok, severity, text_gr, fixed=False):
    return {"key": key, "ok": bool(ok), "severity": "info" if ok else severity, "text_gr": text_gr, "fixed": bool(fixed)}


# ---------------------------------------------------------------------------------------------------- the outside world (injectable)
def default_runner(cmd, timeout=60):
    r = subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=common.NO_WINDOW)
    return r.returncode, (r.stdout or b"").decode(locale.getpreferredencoding(False) or "utf-8", errors="replace")


def default_pyimport(modules):
    """Imports each module in a CHILD process (a broken extension module must not take this tool down); returns the failed names."""
    code = "import importlib,json,sys\nsys.path.append(sys.argv[1])\nbad=[]\nfor m in sys.argv[2:]:\n    try:\n        importlib.import_module(m)\n    except BaseException:\n        bad.append(m)\nprint(json.dumps(bad))\n"
    r = subprocess.run([common.python_exe(), "-I", "-c", code, common.VENDOR] + list(modules), capture_output=True, text=True, timeout=120, creationflags=common.NO_WINDOW)
    try:
        return json.loads((r.stdout or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return list(modules)


def make_env(over=None):
    env = {"runner": default_runner, "which": shutil.which, "disk_usage": shutil.disk_usage, "now": time.time, "pyimport": default_pyimport,
           "apply": False, "create_task": None, "enable_task": None}
    pw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    env["pythonw"] = pw if os.path.exists(pw) else None
    env.update(over or {})
    env["create_task"] = env["create_task"] or (lambda name, args: env["runner"](["schtasks", "/Create", "/TN", name] + args + ["/F"]))
    env["enable_task"] = env["enable_task"] or (lambda name: env["runner"](["schtasks", "/Change", "/TN", name, "/ENABLE"]))
    return env


# ---------------------------------------------------------------------------------------------------- scheduled tasks
def parse_schtasks(text):
    """{task name: {"disabled": bool, "action": str}} from `schtasks /Query /FO CSV /V`. schtasks writes every field in quotes but does NOT
    escape quotes inside a field (the action `"pythonw.exe" "run_hidden.py" job` has some), so csv.reader mis-splits it: split on `","`.
    A task with several triggers appears several times: it counts as enabled when any row is. Column positions are the fallback for a
    localized header."""
    out = {}
    for ln in text.splitlines():
        ln = ln.strip()
        if not (ln.startswith('"') and ln.endswith('"')):
            continue
        r = ln[1:-1].split('","')
        if len(r) < 12 or r[1].strip().lower() in ("taskname", ""):
            continue
        name = r[1].strip().lstrip("\\")
        disabled = (r[11] or r[3]).strip().lower() == "disabled" or r[3].strip().lower() == "disabled"
        cur = out.get(name)
        if cur is None:
            out[name] = {"disabled": disabled, "action": r[8].strip()}
        elif not disabled:
            cur["disabled"] = False
    return out


def check_tasks(root, env):
    try:
        rc, text = env["runner"](["schtasks", "/Query", "/FO", "CSV", "/V"])
    except Exception:
        rc, text = -1, ""
    if rc != 0 or not text.strip():
        return [F("tasks.query", False, "warn", "Δεν μπόρεσα να διαβάσω τις προγραμματισμένες εργασίες των Windows (schtasks). Δεν άλλαξα τίποτα.")]
    have, out = parse_schtasks(text), []
    runner = os.path.join(root, "tools", "run_hidden.py")
    for name, job, sched, what in P.SCHEDULED_TASKS:
        key, cur = "task." + job, have.get(name)
        if cur is None:
            fixed, note = False, ""
            if env["apply"]:
                if not env["pythonw"]:
                    note = " (δεν βρέθηκε το pythonw.exe - δεν τη δημιούργησα)"
                else:
                    try:
                        fixed = env["create_task"](name, ["/TR", f'"{env["pythonw"]}" "{runner}" {job}'] + list(sched))[0] == 0
                    except Exception:
                        fixed = False
                    note = " Την ξαναδημιούργησα." if fixed else " Η αυτόματη δημιουργία απέτυχε."
            out.append(F(key, False, "warn", f"Λείπει η προγραμματισμένη εργασία «{name}» ({what}).{note}", fixed))
        elif f"run_hidden.py" not in cur["action"] or not cur["action"].rstrip('"').rstrip().endswith(job):
            out.append(F(key, False, "warn", f"Η εργασία «{name}» κάνει κάτι διαφορετικό από το αναμενόμενο. Δεν την πείραξα - κοίτα την εσύ."))
        elif cur["disabled"]:
            fixed = False
            if env["apply"]:
                try:
                    fixed = env["enable_task"](name)[0] == 0
                except Exception:
                    fixed = False
            out.append(F(key, False, "warn", f"Η εργασία «{name}» είναι απενεργοποιημένη." + (" Την ξανάνοιξα." if fixed else ""), fixed))
        else:
            out.append(F(key, True, "info", f"Η εργασία «{name}» είναι εντάξει."))
    return out


# ---------------------------------------------------------------------------------------------------- tools, packages, disk
def check_binaries(env):
    return [F("bin." + n, bool(env["which"](n)), sev, f"Βρέθηκε το {n}." if env["which"](n) else f"Δεν βρέθηκε το {n} στο PATH: {what}. Δεν το εγκατέστησα.")
            for n, sev, what in P.REQUIRED_BINARIES]


def check_packages(env):
    if not P.REQUIRED_PACKAGES:
        return []
    failed = set(env["pyimport"]([m for m, _, _ in P.REQUIRED_PACKAGES]))
    return [F("pkg." + m, m not in failed, sev, f"Το πακέτο {m} φορτώνει." if m not in failed else f"Το πακέτο Python «{m}» δεν φορτώνει: σταματά {what}. Δεν το εγκατέστησα.")
            for m, sev, what in P.REQUIRED_PACKAGES]


def check_disk(root, env):
    need = float(P.MIN_FREE_DISK_GB)
    try:
        free = env["disk_usage"](root).free / 1e9
    except Exception:
        return [F("disk.free", False, "warn", "Δεν μπόρεσα να διαβάσω τον ελεύθερο χώρο του δίσκου.")]
    if free < need:
        return [F("disk.free", False, "block", f"Ο δίσκος έχει μόνο {free:.1f} GB ελεύθερα (όριο {need:g} GB). Καμία νέα παραγωγή μέχρι να ελευθερωθεί χώρος.")]
    if free < need * 1.5:
        return [F("disk.free", False, "warn", f"Ο δίσκος στενεύει: {free:.1f} GB ελεύθερα (όριο {need:g} GB).")]
    return [F("disk.free", True, "info", f"Ελεύθερος χώρος {free:.1f} GB (όριο {need:g} GB).")]


def config_state(root):
    """{KEY: True when its value is non-empty} or None when the file is missing. Values are dropped on the spot."""
    try:
        with open(os.path.join(root, P.SECRET_FILES[0]), encoding="utf-8-sig", errors="replace") as f:
            return {k.strip(): bool(v.strip().strip('"').strip("'")) for k, s, v in (l.strip().partition("=") for l in f if l.strip() and not l.startswith("#")) if s}
    except OSError:
        return None


def check_config(root):
    if not P.REQUIRED_CONFIG_KEYS:
        return []
    cfg = config_state(root)
    if cfg is None:
        return [F("config.file", False, "block", f"Λείπει το αρχείο {P.SECRET_FILES[0]}: δεν γίνεται καμία ενέργεια προς τα έξω.")]
    miss = [k for k in P.REQUIRED_CONFIG_KEYS if not cfg.get(k)]
    return [F("config.keys", not miss, "block", f"Στο αρχείο {P.SECRET_FILES[0]} λείπουν ή είναι κενά τα: {', '.join(miss)}." if miss
              else "Οι απαιτούμενες ρυθμίσεις είναι συμπληρωμένες (ελέγχθηκαν μόνο τα ονόματα).")]


# ---------------------------------------------------------------------------------------------------- clock, pauses, backup
def newest_run_time(root):
    try:
        with open(os.path.join(root, "run_logs", "index.jsonl"), "rb") as f:
            f.seek(max(0, os.path.getsize(f.name) - 100_000))
            lines = f.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return None
    best = None
    for ln in lines:
        try:
            ts = time.mktime(time.strptime(str(json.loads(ln).get("started")), "%Y-%m-%dT%H:%M:%S"))
        except (ValueError, OverflowError, AttributeError):
            continue
        best = ts if best is None or ts > best else best
    return best


def check_clock(root, env):
    newest, now = newest_run_time(root), env["now"]()
    if newest is not None and newest > now + CLOCK_SLACK_S:
        return [F("clock.sanity", False, "warn", f"Το ρολόι του υπολογιστή φαίνεται πίσω: η τελευταία εκτέλεση καταγράφηκε {int((newest - now) / 60)} λεπτά στο μέλλον.")]
    return [F("clock.sanity", True, "info", "Το ρολόι του υπολογιστή είναι λογικό σε σχέση με τις εκτελέσεις.")]


def check_pauses(root, env):
    out, now = [], env["now"]()
    for name in ("STOP", "PAUSE"):
        p = os.path.join(root, "control", name)
        if os.path.exists(p):
            age = now - os.path.getmtime(p)
            old = age > PAUSE_NOTE_AFTER_H * HOUR
            out.append(F("pause." + name.lower(), not old, "info", f"Ο ελεγκτής είναι σε παύση ({name}) πάνω από 24 ώρες. Αν δεν το θες, σβήσε το αρχείο control/{name}." if old
                         else f"Υπάρχει το {name} από {time.strftime('%d/%m %H:%M', time.localtime(now - age))}."))
    return out


def check_backup(root, env):
    import glob
    if not os.path.exists(os.path.join(root, "state", "ebay.sqlite")):
        return [F("backup.age", True, "info", "Δεν υπάρχει ακόμα αρχείο μνήμης - δεν ελέγχω αντίγραφα.")]
    snaps = glob.glob(os.path.join(root, "state", "backups", "state_*.sqlite.gz"))
    if not snaps:
        return [F("backup.age", False, "warn", "Δεν υπάρχει κανένα αντίγραφο ασφαλείας του αρχείου μνήμης (python tools/state_backup.py snapshot).")]
    age_h = (env["now"]() - max(os.path.getmtime(p) for p in snaps)) / HOUR
    return [F("backup.age", age_h <= BACKUP_MAX_AGE_H, "warn", f"Το τελευταίο αντίγραφο της μνήμης είναι {age_h:.0f} ώρες παλιό." + (" (πάνω από 24)" if age_h > BACKUP_MAX_AGE_H else ""))]


def check(root, env=None):
    env, findings = env if env is not None else make_env(), []
    for fn in (lambda: check_tasks(root, env), lambda: check_binaries(env), lambda: check_packages(env), lambda: check_disk(root, env),
               lambda: check_config(root), lambda: check_clock(root, env), lambda: check_pauses(root, env), lambda: check_backup(root, env)):
        try:
            findings.extend(fn())
        except Exception as e:                              # one broken check never hides the others
            findings.append(F("selfheal.internal", False, "warn", f"Ένας έλεγχος απέτυχε ({type(e).__name__})."))
    return findings


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    apply, quiet = "--apply" in argv, "--quiet" in argv
    root = common.root()
    out_path = os.path.abspath(argv[argv.index("--out") + 1]) if "--out" in argv else os.path.join(root, "state", "selfheal.json")
    env = make_env({"apply": apply})
    findings = check(root, env)
    common.atomic_json(out_path, {"ts": env["now"](), "findings": findings})
    bad = [f for f in findings if not f["ok"]]
    for f in bad:
        print(f"[selfheal] {  {'block': 'ΜΠΛΟΚ', 'warn': 'ΠΡΟΣΟΧΗ', 'info': 'ΣΗΜΕΙΩΣΗ'}[f['severity']]}  {f['text_gr']}")
    if not quiet or bad:
        print(f"[selfheal] {len(findings)} έλεγχοι, {len(bad)} προβλήματα" + ("" if apply else " (μόνο αναφορά)"))
    return 2 if any(f["severity"] == "block" and not f["ok"] and not f["fixed"] for f in findings) else 0


if __name__ == "__main__":
    sys.exit(main())
