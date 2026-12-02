"""tools/locks.py with REAL child processes: account lock, descriptions, liveness locks, install vs run ordering, settle time."""
import json
import os
import time
import unittest

import helpers


class Locks(helpers.KitTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        import common
        import locks
        cls.locks, cls.common = locks, common

    def test_account_lock_child_holds_then_killed(self):
        L = self.locks
        child = self.sb.hold("import locks\nlock, why = locks.account_lock('fake/a', {'cmd': 'child'})\nassert lock, why\nready()\ntime.sleep(120)\n", "acct_a")
        try:
            lock, why = L.account_lock("fake/a")
            self.assertIsNone(lock)
            self.assertIn(f"pid {child.pid}", why)                          # names the holder
            self.assertIn("fake/a", why)
            self.assertTrue(L.account_busy("fake/a"))
            self.assertFalse(L.account_busy("fake/zzz"))                     # control: another key is free
        finally:
            self.sb.release(child)                                           # KILLED, not released politely
        lock, why = L.account_lock("fake/a")                                 # the OS dropped it; the stale file is no problem
        self.assertIsNotNone(lock, why)
        again, _ = L.account_lock("fake/a")
        self.assertIs(again, lock)                                           # cached: one handle per process

    def test_same_process_second_handle_fails_on_windows(self):
        L = self.locks
        p = os.path.join(self.sb.tmp, "same.lock")
        first = L.acquire(p, {"what": "first"})
        self.assertIsNotNone(first)
        if os.name == "nt":                                                  # per-handle locks: exactly why account_lock caches fds
            self.assertIsNone(L.acquire(p, {"what": "second"}))
        first.release()
        second = L.acquire(p, {"what": "second"})
        self.assertIsNotNone(second)
        second.release()

    def test_held_reads_description_while_locked(self):
        L = self.locks
        p = os.path.join(self.sb.tmp, "desc.lock")
        self.assertEqual(L.held(p), (False, {}))                             # no file
        child = self.sb.hold("import locks\nl = locks.acquire(%r, {'what': 'child-desc'})\nassert l\nready()\ntime.sleep(120)\n" % p, "desc")
        try:
            is_held, info = L.held(p)
            self.assertTrue(is_held)
            self.assertEqual(info.get("what"), "child-desc")
            self.assertEqual(info.get("pid"), child.pid)
        finally:
            self.sb.release(child)
        self.assertEqual(L.held(p)[0], False)

    def test_live_runs_lists_held_and_sweeps_stale(self):
        L = self.locks
        d = L.live_dir()
        os.makedirs(d, exist_ok=True)
        stale = os.path.join(d, "stale-run.lock")
        with open(stale, "w", encoding="utf-8") as f:
            json.dump({"run": "stale-run", "pid": 1}, f)
        self.assertEqual(L.live_runs(), [])                                  # nobody holds it ...
        self.assertFalse(os.path.exists(stale))                              # ... so it was swept
        self.assertEqual(L.production_live(), (False, ""))
        live_path = os.path.join(d, "run-live.lock")
        child = self.sb.hold("import locks\nl = locks.acquire(%r, {'run': 'run-live'})\nassert l\nready()\ntime.sleep(120)\n" % live_path, "live")
        try:
            runs = L.live_runs()
            self.assertEqual([r.get("run") for r in runs], ["run-live"])
            live, why = L.production_live()
            self.assertTrue(live)
            self.assertIn("run-live", why)
            self.assertTrue(os.path.exists(live_path))                       # a held lock is NOT swept
        finally:
            self.sb.release(child)
        self.assertEqual(L.live_runs(), [])
        self.assertFalse(os.path.exists(live_path))

    def test_install_lock_held_blocks_enter_run_and_leaves_no_run_byte(self):
        L = self.locks
        child = self.sb.hold("import locks, common\nil = locks.InstallLock(common.root(), 'install')\nassert il.acquire() is None\nready()\ntime.sleep(120)\n", "inst")
        try:
            self.assertTrue(L.install_in_progress())
            lock, problem = L.enter_run()
            self.assertIsNone(lock)
            self.assertIn("install", problem)
        finally:
            self.sb.release(child)
        self.assertFalse(L.install_in_progress())
        # no run byte was left behind by the refused enter_run: the whole range can be taken by this very process (per-handle locks on Windows)
        il = L.InstallLock(self.common.root(), "after")
        self.assertIsNone(il.acquire())
        self.assertTrue(il.take_runs())
        il.release(settle=False)
        lock, problem = L.enter_run()                                        # positive control: with no install a run may start
        self.assertIsNotNone(lock, problem)
        lock.release(remove=False)

    def test_run_byte_blocks_install_range_until_killed(self):
        L = self.locks
        child = self.sb.hold("import locks\nlock, why = locks.enter_run()\nassert lock, why\nready()\ntime.sleep(120)\n", "runbyte")
        il = L.InstallLock(self.common.root(), "t")
        try:
            self.assertIsNone(il.acquire())
            self.assertFalse(il.take_runs())                                 # a running run excludes the install
        finally:
            self.sb.release(child)
        try:
            self.assertTrue(il.take_runs())                                  # the OS dropped the run's byte
            il.drop_runs()
        finally:
            il.release(settle=False)
        self.assertFalse(L.install_in_progress())

    def test_settle_time_is_honoured(self):
        L = self.locks
        il = L.InstallLock(self.common.root(), "settle")
        il.SETTLE_S = 0.4
        self.assertIsNone(il.acquire())
        t0 = time.time()
        il.release()                                                         # no file was written: no settling
        self.assertLess(time.time() - t0, 0.3)
        il = L.InstallLock(self.common.root(), "settle2")
        il.SETTLE_S = 0.4
        self.assertIsNone(il.acquire())
        il.note_write()
        t0 = time.time()
        il.release()
        self.assertGreaterEqual(time.time() - t0, 0.3)                       # kept after the last write

    def test_second_install_is_refused(self):
        L = self.locks
        a = L.InstallLock(self.common.root(), "a")
        self.assertIsNone(a.acquire())
        child = self.sb.hold("import locks, common\nil = locks.InstallLock(common.root(), 'b')\nprint(il.acquire())\nsys.stdout.flush()\nready()\n", "inst2")
        out = child.stdout.read().decode("utf-8", "replace")
        child.wait(timeout=30)
        a.release(settle=False)
        self.assertNotIn("None", out.splitlines()[0] if out else "None")     # the child did not get it (acquire returned the reason)


if __name__ == "__main__":
    helpers.main()
