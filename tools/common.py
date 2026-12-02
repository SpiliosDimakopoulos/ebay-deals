"""tools/common.py - the helpers every tool (and cli.py) shares. Standard library only. One implementation of each:

    S / project()              core/settings.py and project.py loaded by path (so tools work from any folder, and tests can move the root)
    load_json / atomic_write   tolerant read; temp file + os.replace with the Windows PermissionError retry
    low_priority / python_exe  CPU class of this process; python.exe next to a pythonw parent
    run_child                  a child process with a timeout that is killed TOGETHER WITH ITS CHILDREN
    pid_running                a process exists (ctypes on Windows)
    copy_store                 SQLite backup-API copy (the only safe way to copy a live database)
    claude_env / claude_allowed  the environment for a headless `claude -p` child, and the per-day usage cap

NAMING RULE: no file in tools/ may carry the name of a standard-library module. The source project had a tools/operator.py that
shadowed `operator` whenever tools/ was first on sys.path (it is, when a tool runs as `python tools/x.py`), and all its tools had to
load each other by path. Here the tools simply `import common` - tests/test_no_shadow.py fails if a file name ever collides.
"""
import importlib.util
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CODE = os.path.dirname(HERE)
VENDOR = os.path.join(CODE, "vendor")       # third-party packages (pip install --target vendor): no venv, whose python.exe is a
if VENDOR not in sys.path:                  # launcher that re-spawns the real interpreter and breaks the pid-based locks
    sys.path.append(VENDOR)                 # appended: the standard library always wins
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
# Session variables of whatever started us: a child Claude must not inherit them.
CLAUDE_SESSION_VARS = ("CLAUDECODE", "CLAUDE_PID", "CLAUDE_JOB_DIR", "CLAUDE_EFFORT")


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


S = sys.modules.get("kit_settings") or _load("kit_settings", os.path.join(CODE, "core", "settings.py"))
sys.modules["kit_settings"] = S
project = S.project


def root():
    return S.root()


# ------------------------------------------------------------------------------------------------------------ json / files
def load_json(path, default=None, on_error=None):
    """The parsed JSON file, or `default` when it is missing / unreadable / corrupt. `on_error(exc)` is told about a failure."""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        if on_error is not None:
            on_error(e)
        return default


def atomic_write(path, text):
    """Temp file next to `path` + os.replace: a reader never sees a half-written file. On Windows a reader holding the target
    (browser, panel, antivirus) makes os.replace raise PermissionError for a moment - it is waited out, not treated as a failure."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{secrets.token_hex(3)}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
        for i in range(6):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                time.sleep(0.05 * (i + 1))
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def atomic_json(path, obj, indent=1):
    atomic_write(path, json.dumps(obj, indent=indent, ensure_ascii=False, default=str))


def read_index_rows(log_dir):
    """Every JSON object of run_logs/index*.jsonl in file order; unreadable files and bad lines are skipped."""
    import glob
    rows = []
    for p in sorted(glob.glob(os.path.join(log_dir, "index*.jsonl"))):
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                for line in f:
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(r, dict):
                        rows.append(r)
        except OSError:
            pass
    return rows


# ------------------------------------------------------------------------------------------------------------ processes
def low_priority():
    """Puts THIS process (and the children it starts from now on - Windows children inherit a below-normal class) at low CPU
    priority, so tests, proofs and self-checks never slow a production run started meanwhile. Never raises."""
    try:
        if os.name == "nt":
            import ctypes
            k = ctypes.windll.kernel32
            k.GetCurrentProcess.restype = ctypes.c_void_p
            k.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            return bool(k.SetPriorityClass(k.GetCurrentProcess(), 0x00004000))        # BELOW_NORMAL_PRIORITY_CLASS
        os.nice(10)
        return True
    except Exception:
        return False


def python_exe():
    """python.exe next to the running interpreter (so a pythonw parent still starts a console-less python.exe child)."""
    cand = os.path.join(os.path.dirname(sys.executable), "python.exe")
    return cand if os.name == "nt" and os.path.exists(cand) else sys.executable


def run_child(cmd, cwd=None, env=None, timeout=600):
    """(returncode or None on timeout, output text, seconds). A hanging child is killed together with its own children
    (taskkill /T on Windows) - a plain kill would leave grandchildren holding the pipe and the folder."""
    t0 = time.time()
    p = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
    try:
        out, _ = p.communicate(timeout=timeout)
        rc = p.returncode
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True, creationflags=NO_WINDOW)
        else:
            p.kill()
        try:
            out, _ = p.communicate(timeout=20)
        except Exception:
            out = b""
        rc = None
    return rc, (out or b"").decode("utf-8", errors="replace"), time.time() - t0


def pid_running(pid, started=None, window_s=120):
    """True when `pid` is a running process (and, with `started`, was created within [started-5, started+window_s] - guards against
    a recycled pid). Windows: OpenProcess + GetExitCodeProcess. NEVER os.kill(pid, 0) there: on Windows it sends Ctrl+C."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except PermissionError:
            return True
        except OSError:
            return False
    import ctypes
    from ctypes import wintypes as W
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = W.HANDLE
    k32.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
    k32.CloseHandle.argtypes = [W.HANDLE]
    h = k32.OpenProcess(0x1000, False, pid)          # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ctypes.get_last_error() == 5          # ACCESS_DENIED: it exists, we may not look
    try:
        code = W.DWORD()
        if not k32.GetExitCodeProcess(h, ctypes.byref(code)) or code.value != 259:       # STILL_ACTIVE
            return False
        if started is not None:
            c, e, kt, ut = (W.FILETIME() for _ in range(4))
            if k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(kt), ctypes.byref(ut)):
                created = (((c.dwHighDateTime << 32) | c.dwLowDateTime) - 116444736000000000) / 1e7
                return started - 5 <= created <= started + window_s
        return True
    finally:
        k32.CloseHandle(h)


# ------------------------------------------------------------------------------------------------------------ the state store
def ro_connect(path, timeout=30):
    """A read-only SQLite connection (a reader can never change the store by accident)."""
    return sqlite3.connect("file:" + os.path.abspath(path).replace(os.sep, "/") + "?mode=ro", uri=True, timeout=timeout)


def copy_store(src_path, dst_path, timeout=30):
    """Copies a SQLite database with the backup API; the source is opened read-only. Copying the file with shutil while a
    writer is active can produce a corrupt copy - tests and tools that need "the real data" always go through here."""
    src = ro_connect(src_path, timeout)
    dst = sqlite3.connect(dst_path)
    try:
        src.backup(dst)
    finally:
        src.close()
        dst.close()


def sandbox_copy(prefix="kit_sandbox_"):
    """(temp dir, copy of the live state store inside it or None). The caller removes the dir. Used by every tool or test that
    wants to run against realistic data without any chance of touching the real store."""
    tmp = tempfile.mkdtemp(prefix=prefix)
    src, dst = S.db_path(), os.path.join(tmp, "state.sqlite")
    if os.path.exists(src):
        copy_store(src, dst)
        return tmp, dst
    return tmp, None


# ------------------------------------------------------------------------------------------------------------ headless Claude
def claude_env(extra=None):
    """The environment for a child `claude -p`. ANTHROPIC_API_KEY is removed UNCONDITIONALLY (there is deliberately no switch):
    in -p mode a key wins over the subscription login, which means pay-per-use billing - or a 401 when the key is stale. The
    owner's rule is "subscription login only, zero running cost". The session variables of whatever started us go too."""
    env = {k: v for k, v in os.environ.items()
           if not (k.startswith("CLAUDE_CODE_") or k in CLAUDE_SESSION_VARS or k == "ANTHROPIC_API_KEY")}
    if extra:
        env.update(extra)
    return env


def _claude_calls(now=None, bucket="judge"):
    """(path, day, {bucket: calls made today}, calls in `bucket`), or None when the counter exists but cannot be read. One file, one count per
    bucket (D15: the judge and the copilot have separate caps). A counter from before the buckets ({"day", "n"}) counts as the judge's."""
    path = os.path.join(S.state_dir(), "claude_calls.json")
    day = time.strftime("%Y-%m-%d", time.localtime(now or time.time()))
    broken = []
    data = load_json(path, {}, on_error=broken.append) if os.path.exists(path) else {}
    if broken or not isinstance(data, dict):
        return None                                          # an existing but unreadable counter must not read as "zero calls today"
    counts = {k: int(v) for k, v in data.items() if k not in ("day", "n")} if data.get("day") == day else {}
    if data.get("day") == day and "n" in data:
        counts.setdefault("judge", int(data["n"]))
    return path, day, counts, counts.get(bucket, 0)


def _claude_save(path, day, counts):
    atomic_json(path, dict(counts, day=day))


def claude_allowed(max_per_day, now=None, bucket="judge"):
    """True (and the call is counted in `bucket`) while fewer than `max_per_day` headless Claude calls of that bucket were made today. A usage
    cap is a normal state, not an error: the caller skips the call and tries again tomorrow. Fail closed: an unreadable counter = no call."""
    try:
        got = _claude_calls(now, bucket)
        if got is None or got[3] >= int(max_per_day):
            return False
        _claude_save(got[0], got[1], dict(got[2], **{bucket: got[3] + 1}))
        return True
    except Exception:
        return False


def claude_calls_left(max_per_day, now=None, bucket="judge"):
    """How many calls claude_allowed would still grant today in `bucket`, without counting one (0 when the counter is unreadable)."""
    try:
        got = _claude_calls(now, bucket)
        return 0 if got is None else max(0, int(max_per_day) - got[3])
    except Exception:
        return 0


def claude_refund(now=None, bucket="judge"):
    """Gives back the call counted for an attempt that failed before Claude answered (non-zero exit, timeout): a broken call must not
    use up the day's cap and leave the queue unjudged."""
    try:
        got = _claude_calls(now, bucket)
        if got is not None and got[3] > 0:
            _claude_save(got[0], got[1], dict(got[2], **{bucket: got[3] - 1}))
    except Exception:
        pass
