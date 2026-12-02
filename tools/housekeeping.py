"""tools/housekeeping.py - keeps the project folder down to what is needed. SAFE BY CONSTRUCTION: it removes only things from a FIXED LIST of
leftover kinds, never the state store, never a ledger, never a deliverable. Blueprint B14: "leaves no residue; what is finished, goes".

    python tools/housekeeping.py            # show what WOULD be removed (dry run - the default)
    python tools/housekeeping.py --apply    # remove it
    python tools/housekeeping.py --apply --quiet   # what the controller runs when nothing is being produced

The fixed list:
  1. folders directly in the root matching project.LEFTOVER_DIR_REGEX that hold NO deliverable (project.DELIVERABLE_EXT; nothing
     inside is looked at beyond that), are not being written (nothing modified in the last 15 minutes) and while no run is live.
     A folder that still holds deliverables is NEVER touched: whether those are sent or deleted is the owner's decision.
  2. `*.BACKUP_before_*` code backups: the newest 6 stay, and everything younger than 3 days.
  3. `*.deploy_tmp` older than 1 day (a deploy that was interrupted), and `__pycache__/*.pyc` older than 14 days.
A second, independent guard (`is_protected`) filters every planned item again - the planner's fixed list AND the protected list must both
agree, so a future planner bug cannot reach the store: project.PROTECTED_TOP, project.PROTECTED_SUFFIXES (*.sqlite, *.env, ledgers *.csv).
"""
import glob
import os
import re
import shutil
import stat
import sys
import time

import common
import locks

P = common.project()
QUIET_MINUTES, KEEP_BACKUPS, KEEP_BACKUP_DAYS, DEPLOY_TMP_DAYS = 15, 6, 3, 1
LAST_ERROR = None


def root():
    return common.root()


def _size(path):
    if os.path.isfile(path):
        return os.path.getsize(path)
    return sum(os.path.getsize(os.path.join(d, f)) for d, _x, fs in os.walk(path) for f in fs if os.path.exists(os.path.join(d, f)))


def _newest_mtime(path):
    newest = os.path.getmtime(path)
    for d, dirs, files in os.walk(path):
        for n in dirs + files:
            try:
                newest = max(newest, os.path.getmtime(os.path.join(d, n)))
            except OSError:
                pass
    return newest


def has_deliverable(folder):
    return any(f.lower().endswith(tuple(P.DELIVERABLE_EXT)) for _d, _x, files in os.walk(folder) for f in files)


def is_protected(path):
    """Second guard on top of the fixed list: whatever the planner produced, these are never removed."""
    parts = os.path.relpath(path, root()).split(os.sep)
    if parts[0] in P.PROTECTED_TOP or parts[-1] in P.PROTECTED_TOP or parts[-1].lower().endswith(tuple(P.PROTECTED_SUFFIXES)):
        return True
    if os.path.isdir(path):                                  # a folder is protected by what it CONTAINS: a store or a secret inside a "leftover" folder
        for _r, ds, fs in os.walk(path):
            if any(d in P.PROTECTED_TOP for d in ds) or any(f.lower().endswith(tuple(P.PROTECTED_SUFFIXES)) for f in fs):
                return True
    return False


def plan(now=None):
    """[(kind, path, bytes, why)] - everything that may be removed right now."""
    now, out, base = now or time.time(), [], root()
    live = locks.production_live(base)[0]
    for name in sorted(os.listdir(base)):
        path = os.path.join(base, name)
        if os.path.isdir(path) and re.fullmatch(P.LEFTOVER_DIR_REGEX, name):
            if not live and not has_deliverable(path) and now - _newest_mtime(path) > QUIET_MINUTES * 60:
                out.append(("empty leftover folder", path, _size(path), "no deliverable left - a finished run's leftover"))
    backups = sorted((p for p in glob.glob(os.path.join(base, "*BACKUP_before_*")) if os.path.isfile(p)), key=os.path.getmtime, reverse=True)
    out += [("old code backup", p, _size(p), f"older than {KEEP_BACKUP_DAYS} days and not among the newest {KEEP_BACKUPS}")
            for p in backups[KEEP_BACKUPS:] if now - os.path.getmtime(p) > KEEP_BACKUP_DAYS * 86400]
    out += [("old bytecode", p, _size(p), "older than 14 days") for p in glob.glob(os.path.join(base, "**", "__pycache__", "*.pyc"), recursive=True)
            if now - os.path.getmtime(p) > 14 * 86400]
    for d, dirs, files in os.walk(base):
        dirs[:] = [x for x in dirs if x not in P.PROTECTED_TOP and x != "__pycache__"]
        out += [("stale deploy temp file", os.path.join(d, f), 0, "interrupted deploy") for f in files
                if f.endswith(".deploy_tmp") and now - os.path.getmtime(os.path.join(d, f)) > DEPLOY_TMP_DAYS * 86400]
    return [i for i in out if not is_protected(i[1])]


def _clear_readonly(path):
    paths = [path]
    if os.path.isdir(path) and not os.path.islink(path):
        paths += [os.path.join(d, n) for d, ds, fs in os.walk(path, followlinks=False) for n in ds + fs]
    for p in paths:
        try:
            if not os.path.islink(p):
                os.chmod(p, stat.S_IWRITE | stat.S_IREAD | (0o700 if os.path.isdir(p) else 0))
        except OSError:
            pass


def remove(path):
    """True when gone. Windows answers `[WinError 5] Access is denied` for a folder / file carrying the READ-ONLY attribute (an open
    handle gives WinError 32 instead), so the attribute is cleared first (never following symlinks); a folder an indexer or sync client
    still holds is retried. On final failure LAST_ERROR holds the winerror number."""
    global LAST_ERROR
    for attempt in range(4):
        try:
            _clear_readonly(path)
            if os.path.isdir(path) and not os.path.islink(path):
                shutil.rmtree(path, onerror=lambda f, p, _e: (os.chmod(p, stat.S_IWRITE), f(p)))
            elif os.path.lexists(path):
                os.remove(path)
            return True
        except OSError as e:
            LAST_ERROR = getattr(e, "winerror", None) or e.errno
            time.sleep(0.5 * (attempt + 1))
    return not os.path.lexists(path)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    apply, quiet = "--apply" in argv, "--quiet" in argv
    items, removed, failed = plan(), 0, 0
    for kind, path, size, why in items:
        rel = os.path.relpath(path, root())
        if not apply:
            print(f"would remove  {size / 1e6:8.1f} MB  {kind:24}  {rel}  ({why})")
        elif remove(path):
            removed += 1
            if not quiet:
                print(f"removed       {size / 1e6:8.1f} MB  {kind:24}  {rel}")
        else:
            failed += 1
            print(f"COULD NOT REMOVE {rel} (winerror/errno {LAST_ERROR}) - something holds it open; it is retried next time. This is a defect to look at, not noise.")
    if not apply:
        print(f"[housekeeping] dry run: {len(items)} item(s). Run with --apply to remove them.")
    elif removed or failed or not quiet:
        print(f"[housekeeping] removed {removed} item(s)" + (f"; {failed} could not be removed" if failed else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
