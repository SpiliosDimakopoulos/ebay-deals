"""tools/core_seal.py: tamper -> the guard refuses; extensions stay free; only the owner's explicit command seals."""
import json
import os
import unittest
from unittest import mock

import helpers


class CoreSeal(unittest.TestCase):
    def setUp(self):
        self.sb = helpers.Sandbox(prepare=False)
        import core_seal
        self.cs = core_seal
        self.addCleanup(self.sb.cleanup)

    def seal_bytes(self):
        return open(self.sb.path("core_seal.json"), "rb").read()

    def test_sealed_sandbox_checks_ok(self):
        self.assertEqual(self.cs.check(self.sb.root), (True, ""))
        rc, out = self.sb.tool("core_seal.py", "status")
        self.assertEqual(rc, 0, out)
        self.assertIn("RESULT: sealed", out)

    def test_one_flipped_byte_breaks_the_seal_and_names_the_file(self):
        p = self.sb.path("core", "rules.py")
        data = bytearray(open(p, "rb").read())
        data[10] ^= 0x01
        open(p, "wb").write(bytes(data))
        ok, why = self.cs.check(self.sb.root)
        self.assertFalse(ok)
        self.assertIn("core/rules.py (changed)", why)
        self.assertNotIn("core/state.py", why)                               # only the touched file is named
        rc, out = self.sb.tool("core_seal.py", "status")
        self.assertEqual(rc, 1)
        self.assertIn("NOT sealed", out)

    def test_missing_core_file(self):
        os.remove(self.sb.path("core", "gatekeeper.py"))
        ok, why = self.cs.check(self.sb.root)
        self.assertFalse(ok)
        self.assertIn("core/gatekeeper.py (missing)", why)

    def test_seal_file_missing_corrupt_wrong_version_or_empty(self):
        good = self.seal_bytes()
        seal_path = self.sb.path("core_seal.json")
        os.remove(seal_path)
        ok, why = self.cs.check(self.sb.root)
        self.assertFalse(ok)
        self.assertIn("missing", why)
        open(seal_path, "w", encoding="utf-8").write("{not json")
        self.assertFalse(self.cs.check(self.sb.root)[0])
        seal = json.loads(good)
        for mutate in (lambda s: s.update(version=2), lambda s: s.update(files={}), lambda s: s.update(files={"core/rules.py": 5})):
            s = dict(seal)
            mutate(s)
            open(seal_path, "w", encoding="utf-8").write(json.dumps(s))
            self.assertFalse(self.cs.check(self.sb.root)[0])
        open(seal_path, "wb").write(good)                                    # positive control: the original seal works again
        self.assertTrue(self.cs.check(self.sb.root)[0])

    def test_core_file_not_listed_in_seal(self):
        seal = json.loads(self.seal_bytes())
        del seal["files"]["core/rules.py"]
        open(self.sb.path("core_seal.json"), "w", encoding="utf-8").write(json.dumps(seal))
        ok, why = self.cs.check(self.sb.root)
        self.assertFalse(ok)
        self.assertIn("core/rules.py (not sealed)", why)

    def test_changes_outside_the_core_do_not_break_the_seal(self):
        for rel in ("extensions/trim_lines.py", "tools/housekeeping.py", "docs/NOTE.md"):
            p = self.sb.path(*rel.split("/"))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "a", encoding="utf-8") as f:
                f.write("\n# edited\n")
        self.assertTrue(self.cs.check(self.sb.root)[0])
        with open(self.sb.path("tools", "core_seal.py"), "a", encoding="utf-8") as f:      # control: this one IS core
            f.write("\n# edited\n")
        self.assertFalse(self.cs.check(self.sb.root)[0])

    def test_write_needs_the_explicit_flag(self):
        with open(self.sb.path("core", "rules.py"), "a", encoding="utf-8") as f:
            f.write("\n# edited by hand\n")
        before = self.seal_bytes()
        for args in (("write",), ("write", "--yes"), ("write", "--i-reviewed-the-changes", "x")):
            rc, out = self.sb.tool("core_seal.py", *args)
            self.assertNotEqual(rc, 0, out)
            self.assertEqual(self.seal_bytes(), before)                      # nothing written
        self.assertFalse(self.cs.check(self.sb.root)[0])
        rc, out = self.sb.tool("core_seal.py", "write", "--i-reviewed-the-changes")
        self.assertEqual(rc, 0, out)
        self.assertTrue(self.cs.check(self.sb.root)[0])

    def test_write_refused_while_a_run_is_live(self):
        with open(self.sb.path("core", "rules.py"), "a", encoding="utf-8") as f:
            f.write("\n# edited\n")
        before = self.seal_bytes()
        live = os.path.join(self.sb.root, "run_logs", "live", "r1.lock")
        child = self.sb.hold("import locks\nl = locks.acquire(%r, {'run': 'r1'})\nassert l\nready()\ntime.sleep(120)\n" % live, "seallive")
        try:
            rc, out = self.sb.tool("core_seal.py", "write", "--i-reviewed-the-changes")
            self.assertEqual(rc, 1, out)
            self.assertIn("REFUSED", out)
            self.assertEqual(self.seal_bytes(), before)
        finally:
            self.sb.release(child)
        rc, out = self.sb.tool("core_seal.py", "write", "--i-reviewed-the-changes")
        self.assertEqual(rc, 0, out)

    def test_write_refuses_when_a_core_file_is_missing(self):
        os.remove(self.sb.path("core", "actions.py"))
        before = self.seal_bytes()
        with self.assertRaises(FileNotFoundError):
            self.cs.write(self.sb.root, "test")
        self.assertEqual(self.seal_bytes(), before)

    def test_check_never_raises(self):
        with mock.patch.object(self.cs, "read_seal", side_effect=RuntimeError("boom")):
            ok, why = self.cs.check(self.sb.root)
        self.assertFalse(ok)
        self.assertIn("itself failed", why)


if __name__ == "__main__":
    helpers.main()
