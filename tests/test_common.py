"""tools/common.py: atomic writes, json, claude env + usage cap, process tree kill, pid probe, store copy, low priority."""
import inspect
import warnings
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import helpers

warnings.simplefilter("ignore", ResourceWarning)      # the tests read tiny files inline
sys.warnoptions.append("ignore::ResourceWarning")     # (unittest.main would otherwise re-enable the default filters)


class Common(helpers.KitTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        import common
        cls.common = common

    def tmpdir(self):
        d = tempfile.mkdtemp(dir=self.sb.tmp)
        return d

    # ---- atomic_write
    def test_atomic_write_ok_and_failure_keeps_old_content(self):
        c, d = self.common, self.tmpdir()
        p = os.path.join(d, "a.json")
        c.atomic_write(p, "old")
        self.assertEqual(open(p, encoding="utf-8").read(), "old")
        with mock.patch("os.replace", side_effect=OSError("disk says no")):
            with self.assertRaises(OSError):
                c.atomic_write(p, "NEW")
        self.assertEqual(open(p, encoding="utf-8").read(), "old")           # negative proof: never half-written
        self.assertEqual([n for n in os.listdir(d) if n.endswith(".tmp")], [])
        c.atomic_json(p, {"x": 1})
        self.assertEqual(json.load(open(p, encoding="utf-8")), {"x": 1})

    def test_atomic_write_waits_out_permission_error_then_succeeds(self):
        c, d = self.common, self.tmpdir()
        p = os.path.join(d, "b.txt")
        real, calls = os.replace, []

        def flaky(a, b):
            calls.append(1)
            if len(calls) < 3:
                raise PermissionError("a reader holds it")
            return real(a, b)
        with mock.patch("os.replace", side_effect=flaky):
            c.atomic_write(p, "ok")
        self.assertEqual(open(p, encoding="utf-8").read(), "ok")
        self.assertEqual(len(calls), 3)

    def test_atomic_write_persistent_permission_error_raises_and_cleans(self):
        c, d = self.common, self.tmpdir()
        with mock.patch("os.replace", side_effect=PermissionError("locked")):
            with self.assertRaises(PermissionError):
                c.atomic_write(os.path.join(d, "c.txt"), "x")
        self.assertEqual(os.listdir(d), [])

    # ---- load_json
    def test_load_json_default_and_on_error(self):
        c, d = self.common, self.tmpdir()
        seen = []
        self.assertEqual(c.load_json(os.path.join(d, "missing.json"), {"d": 1}, on_error=seen.append), {"d": 1})
        bad = os.path.join(d, "bad.json")
        open(bad, "w", encoding="utf-8").write("{not json")
        self.assertEqual(c.load_json(bad, [], on_error=seen.append), [])
        self.assertEqual(len(seen), 2)
        good = os.path.join(d, "good.json")
        open(good, "w", encoding="utf-8").write('{"a": 2}')
        self.assertEqual(c.load_json(good, None), {"a": 2})

    # ---- claude_env / claude_allowed
    def test_claude_env_drops_key_and_session_vars_with_no_switch(self):
        c = self.common
        env = {"ANTHROPIC_API_KEY": "sk-secret", "CLAUDECODE": "1", "CLAUDE_CODE_ENTRYPOINT": "x", "CLAUDE_PID": "5", "KEEPME": "yes"}
        with mock.patch.dict(os.environ, env):
            out = c.claude_env()
            self.assertEqual(out.get("KEEPME"), "yes")                      # positive control
            for k in ("ANTHROPIC_API_KEY", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_PID"):
                self.assertNotIn(k, out)
            self.assertEqual(c.claude_env({"X": "1"})["X"], "1")
            self.assertEqual(list(inspect.signature(c.claude_env).parameters), ["extra"])   # no parameter that could keep the key
            # even asking for the key through `extra` is the caller's explicit act, but the environment itself never leaks it
            self.assertNotIn("ANTHROPIC_API_KEY", c.claude_env())

    def test_claude_allowed_cap_reset_and_fail_closed(self):
        c = self.common
        path = os.path.join(c.S.state_dir(), "claude_calls.json")
        if os.path.exists(path):
            os.remove(path)
        t0 = time.mktime((2026, 10, 10, 12, 0, 0, 0, 0, -1))
        self.assertEqual([c.claude_allowed(3, now=t0) for _ in range(5)], [True, True, True, False, False])
        self.assertTrue(c.claude_allowed(3, now=t0 + 86400))                # next day resets
        open(path, "w", encoding="utf-8").write("{garbage")
        self.assertFalse(c.claude_allowed(3, now=t0 + 86400))               # corrupt counter: fail closed
        self.assertFalse(c.claude_allowed(0, now=t0 + 2 * 86400))           # a cap of zero allows nothing
        self.assertEqual(c.claude_calls_left(3, now=t0 + 86400), 0)         # corrupt counter: nothing left either

    def test_claude_calls_left_and_refund(self):
        c = self.common
        path = os.path.join(c.S.state_dir(), "claude_calls.json")
        if os.path.exists(path):
            os.remove(path)
        t0 = time.mktime((2026, 10, 11, 12, 0, 0, 0, 0, -1))
        self.assertEqual(c.claude_calls_left(3, now=t0), 3)
        self.assertTrue(c.claude_allowed(3, now=t0))
        self.assertEqual(c.claude_calls_left(3, now=t0), 2)                  # peeking does not count a call
        self.assertEqual(c.claude_calls_left(3, now=t0), 2)
        c.claude_refund(now=t0)                                             # a call that failed before answering is given back
        self.assertEqual(c.claude_calls_left(3, now=t0), 3)
        c.claude_refund(now=t0)                                             # never below zero
        self.assertEqual(c.claude_calls_left(3, now=t0), 3)

    # ---- run_child
    def test_run_child_exit_code_output_and_timeout_kills_tree(self):
        c, d = self.common, self.tmpdir()
        rc, out, secs = c.run_child([sys.executable, "-c", "print('hi'); import sys; sys.exit(4)"], timeout=30)
        self.assertEqual((rc, out.strip()), (4, "hi"))
        pidfile = os.path.join(d, "gpid.txt")
        script = ("import subprocess, sys, time\n"
                  "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
                  "open(%r, 'w').write(str(g.pid))\ntime.sleep(120)\n" % pidfile)
        sp = os.path.join(d, "tree.py")
        open(sp, "w", encoding="utf-8").write(script)
        rc, out, secs = c.run_child([sys.executable, sp], timeout=4)
        self.assertIsNone(rc)                                               # timed out
        self.assertLess(secs, 60)
        gpid = int(open(pidfile, encoding="utf-8").read())
        for _ in range(50):
            if not c.pid_running(gpid):
                break
            time.sleep(0.1)
        self.assertFalse(c.pid_running(gpid), "the grandchild survived the timeout kill")

    # ---- pid_running
    def test_pid_running(self):
        c = self.common
        self.assertTrue(c.pid_running(os.getpid()))
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        time.sleep(0.2)
        self.assertFalse(c.pid_running(p.pid))
        for bad in (0, -5, "garbage", None):
            self.assertFalse(c.pid_running(bad))

    # ---- stores
    def test_copy_store_exact_and_source_read_only(self):
        c, d = self.common, self.tmpdir()
        src, dst = os.path.join(d, "s.sqlite"), os.path.join(d, "d.sqlite")
        con = sqlite3.connect(src)
        con.execute("CREATE TABLE t (a INTEGER, b TEXT)")
        con.executemany("INSERT INTO t VALUES (?,?)", [(i, f"row{i}") for i in range(50)])
        con.commit()
        con.close()
        before = open(src, "rb").read()
        c.copy_store(src, dst)
        rows = lambda p: sqlite3.connect(p).execute("SELECT a, b FROM t ORDER BY a").fetchall()
        self.assertEqual(rows(src), rows(dst))
        self.assertEqual(open(src, "rb").read(), before)                    # source untouched
        ro = c.ro_connect(src)
        with self.assertRaises(sqlite3.OperationalError):
            ro.execute("INSERT INTO t VALUES (99, 'x')")                    # negative proof: a reader cannot write
        ro.close()

    def test_sandbox_copy(self):
        c = self.common
        db = c.S.db_path()
        os.makedirs(os.path.dirname(db), exist_ok=True)
        if os.path.exists(db):
            os.remove(db)
        tmp, none = c.sandbox_copy()
        self.assertIsNone(none)
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE IF NOT EXISTS t (a)")
        con.execute("INSERT INTO t VALUES (7)")
        con.commit()
        con.close()
        tmp2, copy = c.sandbox_copy()
        self.assertNotEqual(os.path.abspath(copy), os.path.abspath(db))
        self.assertEqual(sqlite3.connect(copy).execute("SELECT a FROM t").fetchall(), [(7,)])

    # ---- low priority
    def test_low_priority_in_child_and_grandchild(self):
        code = ("import sys, subprocess; sys.path.insert(0, %r); import common\n"
                "SRC = 'import ctypes\\nk = ctypes.windll.kernel32\\nk.GetCurrentProcess.restype = ctypes.c_void_p\\nk.GetPriorityClass.argtypes = [ctypes.c_void_p]\\nprint(k.GetPriorityClass(k.GetCurrentProcess()))'\n"
                "print('RET', common.low_priority())\n"
                "exec(SRC)\n"
                "print(subprocess.run([sys.executable, '-c', SRC], capture_output=True, text=True).stdout.strip())\n" % os.path.join(self.sb.root, "tools"))
        rc, out = helpers.run_py(["-c", code], self.sb.root)
        self.assertEqual(rc, 0, out)
        if os.name == "nt":
            lines = out.split()
            self.assertEqual(lines[:2], ["RET", "True"], out)
            self.assertEqual(lines[2:], ["16384", "16384"], out)


if __name__ == "__main__":
    helpers.main()
