"""docs/KIT_ORIGIN.md + tools/kit_origin.py: sha1 table of the copied kit files; a changed source is a WARNING, never a failure; read-only on the source."""
import importlib.util
import os
import shutil
import tempfile
import unittest

import helpers

KIT = helpers.KIT


def load():
    spec = importlib.util.spec_from_file_location("kit_origin_t", os.path.join(KIT, "tools", "kit_origin.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class KitOriginTests(unittest.TestCase):
    def test_every_copied_file_is_listed_with_its_source_sha1(self):
        ko = load()
        listed = ko.read_doc(os.path.join(KIT, "docs", "KIT_ORIGIN.md"))
        self.assertEqual(set(listed), set(ko.COPIED))
        for dest in ("project.py", "core/gatekeeper.py", "core/report.py", "core/judge.py", "adapters/telegram.py", "tools/common.py", "tools/locks.py",
                     "tools/run_logger.py", "tools/runlog.py", "tools/run_hidden.py", "tools/selfcheck.py", "tools/selfheal.py", "tools/state_backup.py",
                     "tools/deploy.py", "tools/core_seal.py", "tools/nice.py", "tools/housekeeping.py", "core/settings.py", "core/schedule.py", "adapters/ports.py"):
            self.assertIn(dest, listed)
            self.assertTrue(os.path.isfile(os.path.join(KIT, *dest.split("/"))), dest)

    def test_a_changed_or_vanished_source_is_reported_as_a_warning(self):
        ko = load()
        tmp = tempfile.mkdtemp(prefix="origin_")
        try:
            src = os.path.join(tmp, "src")
            for dest, (rel, _how) in ko.COPIED.items():
                p = os.path.join(src, *rel.split("/"))
                os.makedirs(os.path.dirname(p), exist_ok=True)
                with open(p, "w") as f:
                    f.write("v1 of " + rel)
            doc = os.path.join(tmp, "KIT_ORIGIN.md")
            ko.write_doc(src, doc)
            self.assertEqual(ko.warnings(src, doc), [])
            with open(os.path.join(src, "tools", "common.py"), "w") as f:
                f.write("changed")
            os.remove(os.path.join(src, "core", "judge.py"))
            w = ko.warnings(src, doc)
            self.assertEqual(len(w), 2)
            self.assertTrue(any("tools/common.py: changed" in x for x in w))
            self.assertTrue(any("core/judge.py: source file is gone" in x for x in w))
            self.assertEqual(ko.warnings(src, os.path.join(tmp, "missing.md"))[0].split(" ")[0], "missing.md")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_selfcheck_prints_warnings_and_does_not_count_them_as_failures(self):
        src = open(os.path.join(KIT, "tools", "selfcheck.py"), encoding="utf-8").read()
        self.assertIn('res["warnings"] = kit_origin.warnings()', src)
        self.assertIn('"ok": not logs', src)                                  # ok depends on the checks only


if __name__ == "__main__":
    unittest.main(verbosity=1)
