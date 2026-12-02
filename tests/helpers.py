"""tests/helpers.py - the sandbox every test works in.

THE RULE: a test never touches the folder it lives in, and never imports program code from it. It copies the skeleton to a temp folder
(Sandbox), puts that COPY first on sys.path, and imports core/, tools/, adapters/ from the copy. Nothing the test does can reach the kit's
own state, and the real production folder of a project built from the kit is never named anywhere in a test.
Every test file is a standalone `unittest` script: `python tests/test_x.py` exits non-zero on failure (tools/selfcheck.py runs them all).

    sb = Sandbox()                  # copy + folders + a fake .env (never the real keys) + seal; env <PREFIX>_* variables removed; sys.path set
    sb.cli("status")                                    -> (returncode, output)   a real child process, like the owner would run it
    sb.tool("core_seal.py", "status")                   -> (returncode, output)
    sb.hold(SCRIPT)                 starts a child process that holds a lock (script below) and waits until it says READY; sb.release(child)
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
KIT = os.path.dirname(HERE)
SKIP = shutil.ignore_patterns("__pycache__", "state", "control", "run_logs", "inbox", "outbox", "fake_destination", "deploy_backups", "tests",
                              "core_seal.json", "deploy_manifest.json", "*.sqlite*", ".env", "docs", "*.deploy_tmp", ".venv", ".git", "samples", "vendor")


def _prefix():
    ns = {}
    with open(os.path.join(KIT, "project.py"), encoding="utf-8") as f:
        exec(compile(f.read(), "project.py", "exec"), ns)
    return ns["ENV_PREFIX"]


PREFIX = _prefix()


def clean_env(extra=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith(PREFIX + "_")}
    env.update(PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
    env.update(extra or {})
    return env


def run_py(args, cwd, env=None, timeout=120, input_text=None):
    r = subprocess.run([sys.executable] + list(args), cwd=cwd, env=env or clean_env(), capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout, input=input_text)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def tree_hash(root, skip=("__pycache__",)):
    """{relative path: size+mtime-free content hash} of a folder - used to prove that a dry run wrote NOTHING."""
    import hashlib
    out = {}
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in skip]
        for f in files:
            p = os.path.join(d, f)
            with open(p, "rb") as fh:
                out[os.path.relpath(p, root)] = hashlib.sha1(fh.read()).hexdigest()
    return out


def wait_for(path, timeout=15.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if os.path.exists(path):
            return True
        time.sleep(0.05)
    return False


class Sandbox:
    def __init__(self, init=True, prepare=True, seal=True, tests=False, use_env_root=False):
        self.tmp = tempfile.mkdtemp(prefix="kit_test_")
        self.root = os.path.join(self.tmp, "proj")
        shutil.copytree(KIT, self.root, ignore=SKIP)
        os.makedirs(os.path.join(self.root, "tests"), exist_ok=True)
        if tests:                                               # a copy of the real tests (rarely needed)
            shutil.copytree(HERE, os.path.join(self.root, "tests"), ignore=shutil.ignore_patterns("__pycache__"), dirs_exist_ok=True)
        for k in [k for k in os.environ if k.startswith(PREFIX + "_")]:
            del os.environ[k]                                   # a test must not inherit a root / flag from whoever started it
        if use_env_root:
            os.environ[PREFIX + "_ROOT"] = self.root
        self._path = list(sys.path)
        sys.path[:0] = [self.root, os.path.join(self.root, "tools")]
        if init:                                                # NOT `cli.py init`: that would copy the real Vinted database
            for d in ("state", "outbox", "control", "run_logs"):
                os.makedirs(os.path.join(self.root, d), exist_ok=True)
            self.write(".env", "EBAY_CLIENT_ID=fake-client-id\nEBAY_CLIENT_SECRET=fake-client-secret\n")
        if seal:
            self.seal()

    # ---- running things in the sandbox as the owner would
    def env(self, extra=None):
        return clean_env(extra)

    def cli(self, *args, extra_env=None):
        return run_py([os.path.join(self.root, "cli.py")] + list(args), self.root, clean_env(extra_env))

    def tool(self, name, *args, extra_env=None, timeout=120):
        return run_py([os.path.join(self.root, "tools", name)] + list(args), self.root, clean_env(extra_env), timeout)

    def seal(self):
        rc, out = self.tool("core_seal.py", "write", "--i-reviewed-the-changes")
        assert rc == 0, out

    def path(self, *parts):
        return os.path.join(self.root, *parts)

    def write(self, rel, text, binary=False):
        p = self.path(*rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb" if binary else "w", **({} if binary else {"encoding": "utf-8", "newline": "\n"})) as f:
            f.write(text)
        return p

    def hold(self, script, name="holder"):
        """Starts a child python process running `script` (it must print/touch READY itself by creating the file given as argv[1]) and waits
        until it is ready. The child imports the sandbox's tools. Returns the Popen; call release() to end it."""
        ready = os.path.join(self.tmp, name + ".ready")
        path = os.path.join(self.tmp, name + ".py")
        with open(path, "w", encoding="utf-8") as f:
            f.write("import sys, os, time\nsys.path[:0] = [%r, %r]\nos.environ.pop(%r, None)\n" % (self.root, os.path.join(self.root, "tools"), PREFIX + "_ROOT")
                    + "def ready():\n    open(sys.argv[1], 'w').write('1')\n" + script)
        p = subprocess.Popen([sys.executable, path, ready], cwd=self.root, env=clean_env(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if not wait_for(ready):
            p.kill()
            raise AssertionError("the holder process did not become ready: " + (p.stdout.read() or b"").decode("utf-8", "replace"))
        return p

    @staticmethod
    def release(p):
        if p.poll() is None:
            p.kill()
        p.wait(timeout=20)
        if p.stdout:
            p.stdout.close()

    def cleanup(self):
        sys.path[:] = self._path
        shutil.rmtree(self.tmp, ignore_errors=True)
        for k in [k for k in os.environ if k.startswith(PREFIX + "_")]:
            del os.environ[k]


class KitTestCase(unittest.TestCase):
    """Base class: self.sb is a fresh Sandbox per test class (override make_sandbox for other options).
    CAVEAT: core.settings remembers the folder it was first imported from, so a test FILE that imports core/tools in-process may have only
    ONE sandbox per process (use setUpModule with one Sandbox, or run things through sb.cli / sb.tool child processes)."""

    @classmethod
    def make_sandbox(cls):
        return Sandbox()

    @classmethod
    def setUpClass(cls):
        cls.sb = cls.make_sandbox()

    @classmethod
    def tearDownClass(cls):
        cls.sb.cleanup()


def main():
    unittest.main(verbosity=1)


# ---- eBay-deals specifics ------------------------------------------------------------------------------------------------------------------
def fixture(name):
    with open(os.path.join(HERE, "fixtures", name), encoding="utf-8") as f:
        return json.load(f)


FORBIDDEN = r"(?i)username|feedback|\bseller"      # `ref_sellers` (the Vinted sellers behind a median) is our own column and has no word boundary before "seller"


def scan_tree(root, skip=("vinted_ref.sqlite", "__pycache__")):
    """[(relative path, match)] of every forbidden seller-data string in the files under `root` (bytes, so sqlite files are scanned too)."""
    import re
    rx = re.compile(FORBIDDEN.encode())
    hits = []
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in skip]
        for f in files:
            if f in skip or f.endswith((".gz",)):
                continue
            p = os.path.join(d, f)
            with open(p, "rb") as fh:
                m = rx.search(fh.read())
            if m:
                hits.append((os.path.relpath(p, root), m.group(0).decode("utf-8", "replace")))
    return hits


class EbaySandboxCase(KitTestCase):
    """KitTestCase whose sandbox root is also <PREFIX>_ROOT, with the program modules imported FROM the sandbox copy."""

    _shared = []                 # ONE sandbox per test process: core.settings remembers the folder it was first imported from

    @classmethod
    def make_sandbox(cls):
        if not EbaySandboxCase._shared:
            import atexit
            sb = Sandbox(use_env_root=True)
            EbaySandboxCase._shared.append(sb)
            atexit.register(sb.cleanup)
        return EbaySandboxCase._shared[0]

    @classmethod
    def tearDownClass(cls):
        pass                     # cleaned at exit

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        import importlib
        for n in ("rules", "state", "settings", "normalise", "sweep", "value", "judge", "report", "gatekeeper", "schedule", "actions"):
            setattr(cls, n, importlib.import_module("core." + n))
        cls.ebay_source = importlib.import_module("adapters.ebay_source")
        cls.fake_ebay = importlib.import_module("adapters.fake_ebay")
        cls.ports = importlib.import_module("adapters.ports")

    _open = []

    def fresh_db(self):
        """A new empty store (the previous test's connections are closed first: Windows cannot delete an open file)."""
        while self._open:
            try:
                self._open.pop().close()
            except Exception:
                pass
        for n in os.listdir(self.sb.path("state")):
            if n.startswith("ebay.sqlite"):
                os.remove(self.sb.path("state", n))
        conn = self.state.connect()
        self._open.append(conn)
        return conn
