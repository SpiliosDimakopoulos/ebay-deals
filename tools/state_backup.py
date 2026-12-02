"""tools/state_backup.py - verified snapshots of the one source of truth (state/ebay.sqlite, without its candidates table: eBay listing data is never kept past 24 h). Blueprint B3: "memory has backups and can be restored".

    python tools/state_backup.py snapshot [--force]    gzip snapshot into state/backups/ (at most one per 6 h unless --force; newest 14 kept)
    python tools/state_backup.py verify                the newest snapshot opens, passes integrity_check, and is not much smaller than the live store
    python tools/state_backup.py restore --yes         puts the newest snapshot back (the OWNER's command; refused while a run is live;
                                                       the store it replaces is kept as state.sqlite.before_restore)
A snapshot is made with SQLite's backup API (safe while others write), then VERIFIED before it counts: a backup nobody opened is a hope.
"""
import glob
import gzip
import os
import shutil
import sqlite3
import sys
import tempfile
import time

import common
import locks

KEEP, MIN_INTERVAL_S = 14, 6 * 3600


def backup_dir():
    return os.path.join(common.S.state_dir(), "backups")


def snapshots():
    return sorted(glob.glob(os.path.join(backup_dir(), "state_*.sqlite.gz")), key=os.path.getmtime)


def count_rows(path):
    conn = common.ro_connect(path)
    try:
        if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            return None
        return conn.execute("SELECT COUNT(*) FROM publications").fetchone()[0]
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def _unzip(snap, tmp):
    out = os.path.join(tmp, "snap.sqlite")
    with gzip.open(snap, "rb") as src, open(out, "wb") as dst:
        shutil.copyfileobj(src, dst)
    return out


def strip_listings(path):
    """HARD RULE 2: listing fields live at most 24 h. A snapshot is kept for 14 days, so it must not carry the candidates table."""
    conn = sqlite3.connect(path)
    try:
        conn.execute("DELETE FROM candidates")
        conn.commit()
        conn.execute("VACUUM")
    finally:
        conn.close()


def snapshot(force=False, quiet=False):
    """Path of the new (or, when one is young enough, the newest) verified snapshot, or None when the store does not exist / the snapshot
    failed verification (it is then deleted, never kept as if it were good)."""
    live = common.S.db_path()
    if not os.path.exists(live):
        return None
    old = snapshots()
    if old and not force and time.time() - os.path.getmtime(old[-1]) < MIN_INTERVAL_S:
        return old[-1]
    os.makedirs(backup_dir(), exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="state_snap_")
    try:
        raw = os.path.join(tmp, "raw.sqlite")
        common.copy_store(live, raw)
        strip_listings(raw)
        dest = os.path.join(backup_dir(), "state_" + time.strftime("%Y%m%d-%H%M%S") + ".sqlite.gz")
        with open(raw, "rb") as src, gzip.open(dest, "wb") as dst:
            shutil.copyfileobj(src, dst)
        n_snap, n_live = count_rows(_unzip(dest, tmp)), count_rows(raw)
        if n_snap is None or n_snap != n_live:
            os.remove(dest)
            if not quiet:
                print("[state_backup] the snapshot FAILED verification and was deleted")
            return None
        for p in snapshots()[:-KEEP]:
            os.remove(p)
        return dest
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def verify():
    snaps = snapshots()
    if not snaps:
        print("no snapshot in state/backups/")
        return 1
    tmp = tempfile.mkdtemp(prefix="state_verify_")
    try:
        try:
            n_snap = count_rows(_unzip(snaps[-1], tmp))
        except Exception:                                    # a damaged gzip is a corrupt snapshot, not a crash
            n_snap = None
        n_live = count_rows(common.S.db_path()) if os.path.exists(common.S.db_path()) else None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"newest snapshot rows: {n_snap} (live store: {n_live})")
    if n_snap is None:
        print("the newest snapshot is unreadable or corrupt")
        return 1
    if n_live and n_snap and n_live < 0.8 * n_snap:
        print("the live store has far fewer rows than the snapshot - look before the next snapshot overwrites the evidence")
        return 1
    return 0


def restore():
    live, why = locks.production_live()
    if live:
        print(f"REFUSED: a run is live ({why}).")
        return 1
    snaps = snapshots()
    if not snaps:
        print("no snapshot to restore")
        return 1
    tmp = tempfile.mkdtemp(prefix="state_restore_")
    try:
        try:
            raw = _unzip(snaps[-1], tmp)
            n_raw = count_rows(raw)
        except Exception:
            n_raw = None
        if n_raw is None:
            print("REFUSED: the newest snapshot is corrupt - nothing was changed.")
            return 1
        target = common.S.db_path()
        if os.path.exists(target):
            shutil.copy2(target, target + ".before_restore")
        shutil.copy2(raw, target + ".restoring")
        os.replace(target + ".restoring", target)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"restored {os.path.basename(snaps[-1])}")
    return 0


def main(argv=None):
    a = sys.argv[1:] if argv is None else argv
    cmd = a[0] if a else ""
    if cmd == "snapshot":
        p = snapshot(force="--force" in a)
        print(f"snapshot: {p}" if p else "no snapshot made")
        return 0 if p else 1
    if cmd == "verify":
        return verify()
    if cmd == "restore" and "--yes" in a:
        return restore()
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
