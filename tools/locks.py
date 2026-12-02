"""tools/locks.py - operating-system byte locks: the only way two things are made unable to coincide. Standard library only.

Why byte locks and not "a lock file exists": the operating system drops the lock on ANY death of its holder (kill, crash, power
loss), so a lock can never be left behind and "is X running?" never depends on a heartbeat or on scanning processes.
Windows details that cost the source project days, all kept here:
  * msvcrt.locking locks from the CURRENT file position: always lseek to the offset first. Use LK_NBLCK (never waits); plain
    LK_LOCK retries for about 10 seconds and then raises.
  * Locks are per HANDLE: a second open() of the same file in the SAME process also fails to lock. So a lock is taken once per
    process and its descriptor is kept open (account locks are cached in _HELD). A test that locks twice in one process proves
    nothing about two processes - tests/test_locks.py uses real child processes.
  * The JSON description sits at offset 0, the locked byte far beyond the end of the file (LOCK_OFFSET). A Windows lock is
    mandatory but only for the locked bytes, so every reader can still read the description while the lock is held.
  * Lock FIRST, write the description SECOND: a reader that sees an empty file still finds the lock held.

Three families:
  live/<run>.lock        one per production run (run_logger.py): "a run is live" - exact, survives the gaps between sub-runs
  accounts/<key>.lock    one per target: at most one run per account at a time (the rule the gatekeeper's caps rely on)
  install.lock + runs.lock   installs and runs exclude each other. ORDER MATTERS: an install takes install.lock FIRST and then
                         the WHOLE run range of runs.lock; a run takes its own byte of runs.lock FIRST and then looks at
                         install.lock. So at least one of the two always sees the other.
"""
import errno
import json
import os
import time

import common

LOCK_OFFSET = 1 << 20
RUN_LOCK_SPAN = 1 << 22
_BIN = getattr(os, "O_BINARY", 0)
_HELD = {}                                    # path -> HeldLock this process keeps for its whole life (account locks)


def byte_lock(fd, offset, nbytes=1):
    """True when this process now holds the bytes; False when somebody else holds any of them. Never waits."""
    try:
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, offset, 0)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, nbytes)
        else:
            import fcntl
            fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB, nbytes, offset, 0)
        return True
    except OSError as e:
        if e.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            return False
        raise


def byte_unlock(fd, offset, nbytes=1):
    try:
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, offset, 0)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, nbytes)
        else:
            import fcntl
            fcntl.lockf(fd, fcntl.LOCK_UN, nbytes, offset, 0)
    except OSError:
        pass


def read_description(fd):
    try:
        os.lseek(fd, 0, 0)
        raw = os.read(fd, 65536)
        d = json.loads(raw.decode("utf-8")) if raw.strip(b"\0 \r\n") else {}
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}                              # empty or half-written: still a holder, details unknown


class HeldLock:
    def __init__(self, path, fd, offset=LOCK_OFFSET, nbytes=1):
        self.path, self.fd, self.offset, self.nbytes = path, fd, offset, nbytes

    def release(self, remove=True):
        """Never raises. The file is removed too (best effort: a reader may hold it for a moment - stale files are swept by readers)."""
        fd, self.fd = self.fd, None
        if fd is None:
            return
        byte_unlock(fd, self.offset, self.nbytes)
        try:
            os.close(fd)
        except OSError:
            pass
        if remove:
            try:
                os.remove(self.path)
            except OSError:
                pass


def acquire(path, description, offset=LOCK_OFFSET, attempts=1, pause=0.2):
    """HeldLock, or None when another process holds it. Raises OSError when the lock file cannot even be created (the caller
    decides fail-open or fail-closed). `attempts` > 1: a holder that only PROBES (see held()) is waited out for a moment."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | _BIN)
    try:
        for i in range(attempts):
            if byte_lock(fd, offset):
                break
            if i + 1 < attempts:
                time.sleep(pause)
        else:
            os.close(fd)
            return None
        body = json.dumps(dict(description, pid=os.getpid(), started=time.strftime("%Y-%m-%dT%H:%M:%S")), ensure_ascii=False).encode("utf-8")
        os.lseek(fd, 0, 0)
        os.write(fd, body + b" " * max(0, 512 - len(body)))        # padded: an older, longer description is overwritten
        return HeldLock(path, fd, offset)
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


def held(path, offset=LOCK_OFFSET):
    """(is the lock held by someone else, its description). Probes by taking and dropping the byte at once - a starting holder
    retries (acquire attempts=...), so a probe costs it at most a few hundred milliseconds."""
    try:
        fd = os.open(path, os.O_RDWR | _BIN)
    except FileNotFoundError:
        return False, {}
    except OSError:
        return True, {"unreadable": True}      # cannot even open it: never guess "free"
    try:
        if byte_lock(fd, offset):
            byte_unlock(fd, offset)
            return False, {}
        return True, read_description(fd)
    finally:
        os.close(fd)


# ------------------------------------------------------------------------------------------------------------ runs
def live_dir(root=None):
    return os.path.join(root or common.root(), "run_logs", "live")


def live_runs(root=None):
    """The descriptions of every production run whose liveness lock is HELD. A lock that can be taken is stale (its holder died):
    the file is deleted. Never raises."""
    d, out = live_dir(root), []
    try:
        names = sorted(n for n in os.listdir(d) if n.endswith(".lock"))
    except OSError:
        return out
    for n in names:
        p = os.path.join(d, n)
        is_held, info = held(p)
        if is_held:
            out.append(dict(info, lock=p))
        else:
            try:
                os.remove(p)
            except OSError:
                pass
    return out


def production_live(root=None):
    """(live, why). Fail closed for the callers that wait on it: an unreadable folder is reported by live_runs as no runs, but
    an unreadable single lock file counts as live."""
    runs = live_runs(root)
    if runs:
        r = runs[0]
        return True, f"run {r.get('run', '?')} (pid {r.get('pid', '?')}, since {r.get('started', '?')})" + (f" +{len(runs) - 1} more" if len(runs) > 1 else "")
    return False, ""


# ------------------------------------------------------------------------------------------------------------ accounts
def account_lock(key, description=None, root=None):
    """(HeldLock, None) or (None, reason): the lock "one run per target at a time". Taken once per process and kept until it ends.
    Fail closed: a lock that cannot be taken at all is a refusal - without it nobody can tell whether another run is live."""
    path = os.path.join(root or common.root(), "run_logs", "accounts", "".join(c if c.isalnum() or c == "_" else "-" for c in key) + ".lock")
    if path in _HELD:
        return _HELD[path], None
    try:
        lock = acquire(path, dict(description or {}, key=key), attempts=3)
    except OSError as e:
        return None, f"the lock of {key} could not be taken ({type(e).__name__}: {str(e)[:100]}) - refused, nothing was done"
    if lock is None:
        who = held(path)[1]
        return None, (f"another run is live on {key}: pid {who.get('pid', '?')}, since {who.get('started', '?')}. "
                      f"Two runs on one account are forbidden - start this again when that one has ended")
    _HELD[path] = lock
    return lock, None


def account_busy(key, root=None):
    """True when some process holds the account lock of `key` (the controller's check before it launches)."""
    path = os.path.join(root or common.root(), "run_logs", "accounts", "".join(c if c.isalnum() or c == "_" else "-" for c in key) + ".lock")
    return path not in _HELD and held(path)[0]


# ------------------------------------------------------------------------------------------------------------ install vs runs
def install_lock_path(root=None): return os.path.join(root or common.root(), "run_logs", "install.lock")
def runs_lock_path(root=None): return os.path.join(root or common.root(), "run_logs", "runs.lock")


def install_in_progress(root=None):
    return held(install_lock_path(root))[0]


def enter_run(root=None):
    """For a starting run: (HeldLock, None) or (None, reason). Takes the run's own byte of runs.lock FIRST, then looks at
    install.lock (see the ordering in the module docstring). Hold the lock until the run ends. Fail open on 'cannot create the
    file' (None, None): the run logger is bookkeeping and must never be the reason a run does not start."""
    try:
        lock = acquire(runs_lock_path(root), {"what": "run"}, offset=LOCK_OFFSET + os.getpid() % RUN_LOCK_SPAN)
        if lock is None:
            return None, None
    except OSError:
        return None, None
    if install_in_progress(root):
        lock.release(remove=False)
        return None, "an install is in progress - this run ends at once (nothing was started); start it again in a minute"
    return lock, None


class InstallLock:
    """install.lock + the whole run range of runs.lock, for one deploy --apply / --rollback."""
    SETTLE_S = 20                              # kept this long after the LAST file was replaced: a process that read a program
                                               # file just before the replacement still finds the lock held when its first line runs

    def __init__(self, root, what):
        self.root, self.what, self.t0 = root, what, time.time()
        self.main = self.runs = None
        self.last_write = 0.0

    def acquire(self):
        """None when install.lock is held by this process now, else why not. If the lock cannot be created nothing is installed:
        without it a run could start in the middle."""
        try:
            self.main = acquire(install_lock_path(self.root), {"what": self.what}, attempts=10)
        except OSError as e:
            return f"the install lock could not be created ({e!r})"
        return None if self.main else "another install is running"

    def take_runs(self):
        """True when no run holds its byte of runs.lock - the whole range is then held until release."""
        if self.runs:
            return True
        try:
            self.runs = self._take_range()
        except OSError:
            self.runs = None
        return self.runs is not None

    def _take_range(self):
        os.makedirs(os.path.dirname(runs_lock_path(self.root)), exist_ok=True)
        fd = os.open(runs_lock_path(self.root), os.O_RDWR | os.O_CREAT | _BIN)
        if byte_lock(fd, LOCK_OFFSET, RUN_LOCK_SPAN):
            return HeldLock(runs_lock_path(self.root), fd, LOCK_OFFSET, RUN_LOCK_SPAN)
        os.close(fd)
        return None

    def drop_runs(self):
        if self.runs:
            self.runs.release(remove=False)
            self.runs = None

    def note_write(self):
        self.last_write = time.time()

    def release(self, settle=True):
        if settle and self.main and self.last_write >= self.t0:
            time.sleep(max(0.0, self.SETTLE_S - (time.time() - self.last_write)))
        self.drop_runs()
        if self.main:
            self.main.release(remove=False)
            self.main = None
