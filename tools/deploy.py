"""tools/deploy.py - installs a STAGE folder (a copy where the work was done and tested) into the PRODUCTION folder with ONE command.

Run it FROM the production folder; the source is the stage folder this file lives in:

    python <stage>/tools/deploy.py                       # dry run (the default): prints the plan, writes NOTHING
    python <stage>/tools/deploy.py --apply               # installs it
    python <stage>/tools/deploy.py --apply --take a.py,b.py       # conflicts you looked at and decided to overwrite
    python <stage>/tools/deploy.py --apply --i-approve-core       # the plan contains CORE files: only the owner says this
    python <stage>/tools/deploy.py --rollback            # puts back the state before the last install
    python <stage>/tools/deploy.py --record-baseline     # declare "production as it is now" the base of the 3-way check (first install)

Per file a 3-way decision, using deploy_manifest.json in production (path -> sha1 of what the last install wrote):
    identical -> skipped | absent in production -> new | production == manifest -> update | anything else -> CONFLICT
A conflict stops the install BEFORE anything is written unless every conflict is named in --take. Without git there is no "base" for
a first install, so a production file that differs and has no manifest entry is a conflict by design (--record-baseline is the way
to say "what is there now is my base"). Deleted in the stage -> reported, never deleted in production.
Never copied: project.DEPLOY_DENY_* (runtime data, secrets, state, the seal itself).

Safety, in this order (blueprint B11: test on a copy -> proofs -> human yes -> one-step install -> small trial -> one-command undo):
    refuses while a run is live (waits up to LIVE_WAIT_S) | takes the install lock (a run that starts meanwhile ends at once) |
    puts control/PAUSE for the duration (and restores it) | stages every file as <file>.deploy_tmp | saves the old versions in
    deploy_backups/<time>/ (newest 5 kept) | replaces all files in one pass, sha1-verified | imports the program and runs the quick tests
    (project.POST_INSTALL_TESTS) | writes the CORE SEAL as the LAST step. ANY failure restores the old files, manifest and seal.
Standard library only. Bytes are copied as they are (CRLF / LF preserved).
"""
import argparse
import fnmatch
import hashlib
import os
import shutil
import sys
import tempfile
import time

import common
import core_seal
import locks

HERE = os.path.dirname(os.path.abspath(__file__))
STAGE = os.path.dirname(HERE)
MANIFEST_REL, BACKUP_DIR, KEEP_BACKUPS = "deploy_manifest.json", "deploy_backups", 5
LIVE_WAIT_S, LIVE_POLL_S, POST_TIMEOUT = 180, 10, 600
P = common.project()


def say(text=""):
    print(text, flush=True)


def sha1(data): return hashlib.sha1(data).hexdigest()
def abs_of(root, rel): return os.path.join(root, *rel.split("/"))


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def write_bytes(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def replace(tmp, final, lock=None):
    """os.replace with the Windows retry (a scanner or an open handle makes it raise PermissionError for a moment)."""
    if lock:
        lock.note_write()
    try:
        for i in range(6):
            try:
                return os.replace(tmp, final)
            except PermissionError:
                time.sleep(0.2 * (i + 1))
        os.replace(tmp, final)
    finally:
        if lock:
            lock.note_write()


def deny_reason(rel):
    low = rel.lower()
    if any(low.startswith(p) for p in P.DEPLOY_DENY_PREFIXES):
        return "data"
    base = low.rsplit("/", 1)[-1]
    if base in P.DEPLOY_DENY_NAMES:
        return "user" if base in ("claude.md", ".gitignore") else "data"      # 'user': the owner installs these by hand
    return "data" if any(fnmatch.fnmatch(base, g.lower()) for g in P.DEPLOY_DENY_GLOBS) else None


def candidates(root):
    out = []
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x != "__pycache__" and x != ".git"]
        for f in files:
            out.append(os.path.relpath(os.path.join(d, f), root).replace(os.sep, "/"))
    return sorted(out)


# ------------------------------------------------------------------------------------------------------------ the plan
class Item:
    def __init__(self, rel, action, why=""):
        self.rel, self.action, self.why = rel, action, why


def build_plan(stage, dst):
    manifest = common.load_json(abs_of(dst, MANIFEST_REL), {}) or {}
    recorded = manifest.get("files", {}) if isinstance(manifest, dict) else {}
    items, user_diff, present = [], [], set()
    for rel in candidates(stage):
        present.add(rel)
        why = deny_reason(rel)
        if why:
            if why == "user" and (not os.path.isfile(abs_of(dst, rel)) or read_bytes(abs_of(dst, rel)) != read_bytes(abs_of(stage, rel))):
                user_diff.append(rel)
            continue
        pp = abs_of(dst, rel)
        if not os.path.isfile(pp):
            items.append(Item(rel, "new"))
        elif read_bytes(pp) == read_bytes(abs_of(stage, rel)):
            items.append(Item(rel, "same"))
        elif rel in recorded:
            ok = sha1(read_bytes(pp)) == recorded[rel]
            items.append(Item(rel, "update" if ok else "conflict", "" if ok else "changed in production after the last install"))
        else:
            items.append(Item(rel, "conflict", "no base to compare with (first install): see --record-baseline / --take"))
    deleted = sorted(r for r in recorded if r not in present and not deny_reason(r) and os.path.isfile(abs_of(dst, r)))
    return {"items": items, "deleted": deleted, "user_diff": user_diff, "manifest": manifest}


def core_among(rels):
    core = {rel for rel, _ in P.CORE_FILES}
    return [r for r in rels if r in core]


def print_plan(plan, stage, dst, take):
    by = {}
    for it in plan["items"]:
        by.setdefault(it.action, []).append(it.rel)
    say(f"Πηγή (stage): {stage}\nΠροορισμός:   {dst}\nΣχέδιο εγκατάστασης:")
    for title, key in (("Νέα αρχεία", "new"), ("Αλλαγμένα αρχεία (κανείς δεν τα είχε πειράξει)", "update")):
        if by.get(key):
            say(f"  {title}: {len(by[key])}\n" + "\n".join(f"      {r}" for r in by[key][:30]))
    say(f"  Ίδια με την παραγωγή (παραλείπονται): {len(by.get('same', []))}")
    for it in plan["items"]:
        if it.action == "conflict":
            say(f"  ΣΥΓΚΡΟΥΣΗ {it.rel} - {it.why}" + ("  [θα ληφθεί από το stage]" if it.rel in take else ""))
    if plan["deleted"]:
        say(f"  Διαγραμμένα στο stage (ΔΕΝ διαγράφονται στην παραγωγή): {', '.join(plan['deleted'][:10])}")
    if plan["user_diff"]:
        say(f"  Τα εγκαθιστάς ΕΣΥ με το χέρι (διαφέρουν): {', '.join(plan['user_diff'])}")
    core = core_among([i.rel for i in plan["items"] if i.action in ("new", "update") or (i.action == "conflict" and i.rel in take)])
    if core:
        say(f"  ΠΡΟΣΟΧΗ: το σχέδιο αλλάζει αρχεία του ΠΥΡΗΝΑ ({', '.join(core)}): θέλει το δικό σου ναι (--i-approve-core).")


# ------------------------------------------------------------------------------------------------------------ backup / restore
def restore(dst, bdir, lock=None):
    """Puts back every file of the backup, the old manifest and the old seal; removes the files the install created. -> list of problems."""
    meta = common.load_json(os.path.join(bdir, "meta.json"), None)
    if not meta:
        return ["meta.json του αντιγράφου λείπει"]
    errs = []
    for rel in meta.get("replaced", []):
        try:
            tmp = abs_of(dst, rel) + ".deploy_tmp"
            write_bytes(tmp, read_bytes(os.path.join(bdir, "files", *rel.split("/"))))
            replace(tmp, abs_of(dst, rel), lock)
        except Exception as e:
            errs.append(f"{rel}: {e!r}")
    for rel in meta.get("created", []):
        try:
            if os.path.isfile(abs_of(dst, rel)):
                os.remove(abs_of(dst, rel))
        except Exception as e:
            errs.append(f"{rel}: {e!r}")
    for name, existed, before in ((MANIFEST_REL, "manifest_existed", "manifest_before.json"), (core_seal.SEAL_NAME, "seal_existed", "seal_before.json")):
        try:
            target = abs_of(dst, name)
            if existed in meta and meta[existed] and os.path.isfile(os.path.join(bdir, before)):
                write_bytes(target + ".deploy_tmp", read_bytes(os.path.join(bdir, before)))
                replace(target + ".deploy_tmp", target, lock)
            elif existed in meta and os.path.isfile(target):
                os.remove(target)
        except Exception as e:
            errs.append(f"{name}: {e!r}")
    return errs


def cleanup_tmp(dst, rels):
    for rel in rels:
        try:
            os.remove(abs_of(dst, rel) + ".deploy_tmp")
        except OSError:
            pass


# ------------------------------------------------------------------------------------------------------------ checks
def post_checks(dst):
    """[] when everything passed, else [(name, detail)] of the first failure: the installed program imports in a fresh process, then the
    quick tests of the INSTALLED copy run (project.POST_INSTALL_TESTS), each with its own temp working folder."""
    py, env = common.python_exe(), {k: v for k, v in os.environ.items() if not k.startswith(P.ENV_PREFIX + "_")}
    env["PYTHONIOENCODING"] = "utf-8"
    code = ("import sys; sys.path.insert(0, r'%s'); import project, core.settings, core.state, core.rules, core.gatekeeper, core.actions, "
            "core.value, adapters.ebay_source; print('import ok')" % dst)
    rc, out, _ = common.run_child([py, "-B", "-c", code], dst, env, 300)
    if rc != 0:
        return [("εισαγωγή του προγράμματος", (out.strip().splitlines() or ["no output"])[-1][:300] if rc is not None else "timeout")]
    work = tempfile.mkdtemp(prefix="kit_deploy_post_")
    try:
        for name in P.POST_INSTALL_TESTS:
            script = abs_of(dst, f"tests/{name}.py")
            if os.path.isfile(script):
                rc, out, _ = common.run_child([py, "-B", script], tempfile.mkdtemp(dir=work), env, POST_TIMEOUT)
                if rc != 0:
                    last = [l.strip() for l in out.splitlines() if l.strip()]
                    return [(name, "timeout" if rc is None else (last[-1][:300] if last else "no output"))]
        return []
    finally:
        shutil.rmtree(work, ignore_errors=True)


def wait_quiet(dst, lock):
    """[] when nothing is live (possibly after waiting), else the problems that remained after LIVE_WAIT_S."""
    t0, shown = time.time(), False
    while True:
        live, why = locks.production_live(dst)
        problems = [f"τρέχει παραγωγή ({why})"] if live else []
        if not problems and not lock.take_runs():             # install.lock is already held; now the whole run range
            problems = ["τρέχει παραγωγή (ένα run κρατά το κλείδωμά του στο run_logs/runs.lock)"]
        elif not problems:
            live, why = locks.production_live(dst)             # holding the range: one more look - a run that got in before it is seen by one of the two
            if live:
                lock.drop_runs()
                problems = [f"τρέχει παραγωγή ({why})"]
        if not problems:
            return []
        if time.time() - t0 >= LIVE_WAIT_S:
            return problems
        if not shown:
            say(f"Περιμένω να τελειώσει ό,τι τρέχει ({'; '.join(problems)}) - μέχρι {LIVE_WAIT_S}s...")
            shown = True
        time.sleep(min(LIVE_POLL_S, 0.5) if LIVE_WAIT_S < 30 else LIVE_POLL_S)


# ------------------------------------------------------------------------------------------------------------ commands
def new_manifest(stage, plan, todo):
    files = dict((plan["manifest"] or {}).get("files", {}))
    for it in plan["items"]:
        if it.action in ("same", "new", "update") or it.rel in todo:
            files[it.rel] = sha1(read_bytes(abs_of(stage, it.rel)))
    return {"version": 1, "updated": time.strftime("%Y-%m-%dT%H:%M:%S"), "files": dict(sorted(files.items()))}


def execute(stage, dst, plan, todo, lock):
    rels = [i.rel for i in todo]
    say(f"\nΕγκατάσταση {len(rels)} αρχείων...")
    payload = {}
    try:                                                       # 1. stage next to the targets, verified
        for rel in rels:
            payload[rel] = read_bytes(abs_of(stage, rel))
            write_bytes(abs_of(dst, rel) + ".deploy_tmp", payload[rel])
            if sha1(read_bytes(abs_of(dst, rel) + ".deploy_tmp")) != sha1(payload[rel]):
                raise OSError("το αντίγραφο διαφέρει από την πηγή: " + rel)
    except Exception as e:
        cleanup_tmp(dst, rels)
        say(f"ΣΦΑΛΜΑ στην προετοιμασία ({e!r}). Δεν άλλαξε τίποτα.")
        return 1
    base = abs_of(dst, BACKUP_DIR)                             # 2. backup of what is going to be replaced
    os.makedirs(base, exist_ok=True)
    bdir, k = os.path.join(base, time.strftime("%Y%m%d-%H%M%S")), 1
    while os.path.exists(bdir) or os.path.exists(bdir + "_rolledback"):
        k += 1
        bdir = os.path.join(base, time.strftime("%Y%m%d-%H%M%S") + f"-{k}")
    os.makedirs(bdir)
    mpath, spath = abs_of(dst, MANIFEST_REL), abs_of(dst, core_seal.SEAL_NAME)
    replaced = [r for r in rels if os.path.isfile(abs_of(dst, r))]
    meta = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "replaced": replaced, "created": [r for r in rels if r not in replaced],
            "written": {r: sha1(payload[r]) for r in rels}, "manifest_existed": os.path.isfile(mpath), "seal_existed": os.path.isfile(spath)}
    try:
        for rel in replaced:
            write_bytes(os.path.join(bdir, "files", *rel.split("/")), read_bytes(abs_of(dst, rel)))
        for path, name in ((mpath, "manifest_before.json"), (spath, "seal_before.json")):
            if os.path.isfile(path):
                write_bytes(os.path.join(bdir, name), read_bytes(path))
        common.atomic_json(os.path.join(bdir, "meta.json"), meta)
    except Exception as e:
        cleanup_tmp(dst, rels)
        shutil.rmtree(bdir, ignore_errors=True)
        say(f"ΣΦΑΛΜΑ στο αντίγραφο ασφαλείας ({e!r}). Δεν άλλαξε τίποτα.")
        return 1

    def fail(msg):
        errs = restore(dst, bdir, lock)
        cleanup_tmp(dst, rels)
        say(msg + "\n" + ("Όλα τα αρχεία γύρισαν όπως ήταν." if not errs else "ΠΡΟΣΟΧΗ: η επαναφορά είχε προβλήματα: " + "; ".join(errs[:5]) + f" - τα παλιά αρχεία είναι στο {bdir}"))
        return 1
    try:                                                       # 3. replace everything in one pass, manifest last
        for rel in rels:
            replace(abs_of(dst, rel) + ".deploy_tmp", abs_of(dst, rel), lock)
        for rel in rels:
            if sha1(read_bytes(abs_of(dst, rel))) != meta["written"][rel]:
                raise OSError("έλεγχος sha1 μετά την αντιγραφή απέτυχε: " + rel)
        common.atomic_json(mpath, new_manifest(stage, plan, set(rels)))
    except Exception as e:
        return fail(f"ΑΠΕΤΥΧΕ η αντικατάσταση αρχείων ({e!r}).")
    say("Έλεγχος: εισαγωγή του προγράμματος και γρήγορα τεστ...")      # 4. checks on the INSTALLED files
    bad = post_checks(dst)
    if bad:
        return fail(f"Η εγκατάσταση ΑΚΥΡΩΘΗΚΕ αυτόματα: απέτυχε ο έλεγχος «{bad[0][0]}» ({bad[0][1]}).")
    try:                                                       # 5. the seal - LAST, only now that the installed program imported and passed
        seal = core_seal.write(dst, f"tools/deploy.py from {stage}")
        ok, why = core_seal.check(dst)
        if not ok:
            raise RuntimeError(why)
    except Exception as e:
        return fail(f"Η εγκατάσταση ΑΚΥΡΩΘΗΚΕ αυτόματα: η σφραγίδα πυρήνα δεν γράφτηκε ({e!r}).")
    for n in sorted(d for d in os.listdir(base) if os.path.isdir(os.path.join(base, d)))[:-KEEP_BACKUPS]:
        shutil.rmtree(os.path.join(base, n), ignore_errors=True)
    say(f"Σφραγίδα πυρήνα γράφτηκε ({len(seal['files'])} αρχεία).\nΈτοιμο. Εγκαταστάθηκαν {len(rels)} αρχεία ({len(meta['created'])} νέα, {len(replaced)} αντικαταστάθηκαν).")
    say(f"Αναίρεση: python {os.path.join(stage, 'tools', 'deploy.py')} --rollback   (αντίγραφο: {bdir})")
    return 0


def cmd_install(stage, dst, apply, take, approve_core):
    lock = locks.InstallLock(dst, "install") if apply else None
    if lock:
        why = lock.acquire()                                    # FIRST: from here on no run can start
        if why:
            say(f"ΑΡΝΗΣΗ: {why}. Δεν άλλαξε τίποτα.")
            return 1
    pause, made_pause = abs_of(dst, "control/PAUSE"), False
    try:
        if apply:
            if not os.path.exists(pause):
                write_bytes(pause, f"deploy.py pid {os.getpid()}\n".encode())
                made_pause = True
            problems = wait_quiet(dst, lock)
            if problems:
                say("ΑΡΝΗΣΗ: " + "; ".join(problems) + ". Δεν άλλαξε τίποτα. Ξαναδοκίμασε όταν τελειώσει.")
                return 1
        plan = build_plan(stage, dst)
        print_plan(plan, stage, dst, take)
        conflicts = [i for i in plan["items"] if i.action == "conflict"]
        unknown = [t for t in take if t not in {i.rel for i in conflicts}]
        if unknown:
            say("ΣΦΑΛΜΑ: το --take αναφέρει αρχεία που δεν έχουν σύγκρουση: " + ", ".join(unknown))
            return 2
        todo = [i for i in plan["items"] if i.action in ("new", "update") or (i.action == "conflict" and i.rel in take)]
        open_conf = [i for i in conflicts if i.rel not in take]
        core = core_among([i.rel for i in todo])
        if not apply:
            say(f"\nΔοκιμαστική εκτέλεση: δεν γράφτηκε τίποτα. Θα εγκατασταθούν {len(todo)} αρχεία." + (f" Θα ΣΤΑΜΑΤΟΥΣΕ: {len(open_conf)} σύγκρουση(εις)." if open_conf else ""))
            return 0
        if open_conf:
            say(f"\nΔΙΑΚΟΠΗ: {len(open_conf)} σύγκρουση(εις) χωρίς απόφαση. Δεν άλλαξε τίποτα.")
            return 1
        if core and not approve_core:
            say("\nΔΙΑΚΟΠΗ: αλλάζει ο πυρήνας και δεν δόθηκε --i-approve-core. Δεν άλλαξε τίποτα.")
            return 1
        if not todo:
            say("Δεν υπάρχει τίποτα να εγκατασταθεί.")
            return 0
        return execute(stage, dst, plan, todo, lock)
    finally:
        if made_pause:
            try:
                os.remove(pause)
            except OSError:
                pass
        if lock:
            lock.release()


def cmd_rollback(dst, force):
    base = abs_of(dst, BACKUP_DIR)
    cands = sorted(n for n in (os.listdir(base) if os.path.isdir(base) else []) if not n.endswith("_rolledback") and os.path.isfile(os.path.join(base, n, "meta.json")))
    if not cands:
        say("Δεν υπάρχει αντίγραφο ασφαλείας για αναίρεση.")
        return 1
    lock = locks.InstallLock(dst, "rollback")
    why = lock.acquire()
    if why:
        say(f"ΑΡΝΗΣΗ: {why}. Δεν άλλαξε τίποτα.")
        return 1
    try:
        problems = wait_quiet(dst, lock)
        if problems:
            say("ΑΡΝΗΣΗ: " + "; ".join(problems) + ". Δεν άλλαξε τίποτα.")
            return 1
        bdir = os.path.join(base, cands[-1])
        meta = common.load_json(os.path.join(bdir, "meta.json"), {})
        changed = [r for r, s in meta.get("written", {}).items() if not os.path.isfile(abs_of(dst, r)) or sha1(read_bytes(abs_of(dst, r))) != s]
        if changed and not force:
            say(f"ΔΙΑΚΟΠΗ: {len(changed)} αρχεία άλλαξαν στην παραγωγή μετά την εγκατάσταση: {', '.join(changed[:6])}. (--force για να γίνει παρ' όλα αυτά.)")
            return 1
        errs = restore(dst, bdir, lock)
        if errs:
            say("ΠΡΟΣΟΧΗ: η αναίρεση είχε προβλήματα: " + "; ".join(errs[:5]))
            return 1
        os.rename(bdir, bdir + "_rolledback")
        say(f"Η εγκατάσταση της {meta.get('ts')} αναιρέθηκε: {len(meta.get('replaced', [])) + len(meta.get('created', []))} αρχεία επανήλθαν ή αφαιρέθηκαν.")
        return 0
    finally:
        lock.release()


def cmd_baseline(dst):
    files = {r: sha1(read_bytes(abs_of(dst, r))) for r in candidates(dst) if not deny_reason(r)}
    common.atomic_json(abs_of(dst, MANIFEST_REL), {"version": 1, "updated": time.strftime("%Y-%m-%dT%H:%M:%S"), "baseline": True, "files": files})
    say(f"Η παραγωγή όπως είναι τώρα ({len(files)} αρχεία) έγινε η βάση του ελέγχου.")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Install the stage folder into the production folder (dry run unless --apply).")
    ap.add_argument("dest", nargs="?", help="production folder (default: the current folder)")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--take", default="", help="comma separated conflict paths to overwrite with the stage version")
    ap.add_argument("--i-approve-core", action="store_true", help="the plan may change core files (the owner's yes)")
    ap.add_argument("--rollback", action="store_true")
    ap.add_argument("--force", action="store_true", help="with --rollback: also when files changed after the install")
    ap.add_argument("--record-baseline", action="store_true")
    a = ap.parse_args(sys.argv[1:] if argv is None else argv)
    dst = os.path.abspath(a.dest or os.getcwd())
    if os.path.realpath(dst) == os.path.realpath(STAGE):
        say("ΣΦΑΛΜΑ: ο προορισμός είναι το ίδιο το stage. Τρέξε το από τον φάκελο της παραγωγής.")
        return 2
    if not all(os.path.exists(os.path.join(dst, m)) for m in P.ROOT_MARKERS):
        say(f"ΣΦΑΛΜΑ: ο φάκελος {dst} δεν μοιάζει με φάκελο παραγωγής του {P.NAME} (λείπουν {P.ROOT_MARKERS}).")
        return 2
    if a.rollback:
        return cmd_rollback(dst, a.force)
    if a.record_baseline:
        return cmd_baseline(dst)
    return cmd_install(STAGE, dst, a.apply, [t.strip().replace("\\", "/") for t in a.take.split(",") if t.strip()], a.i_approve_core)


if __name__ == "__main__":
    sys.exit(main())
