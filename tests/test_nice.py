"""tools/nice.py: runs a script at low priority, propagates exit code and output, children inherit the class."""
import os
import unittest

import helpers

PROBE = '''
import os, subprocess, sys
SRC = """
import os
def cls():
    if os.name != 'nt':
        return -1
    import ctypes
    k = ctypes.windll.kernel32
    k.GetCurrentProcess.restype = ctypes.c_void_p
    k.GetPriorityClass.argtypes = [ctypes.c_void_p]
    return k.GetPriorityClass(k.GetCurrentProcess())
"""
exec(SRC)
print('SELF', cls())
r = subprocess.run([sys.executable, '-c', SRC + 'print("CHILD", cls())'], capture_output=True, text=True)
print(r.stdout.strip())
sys.exit(7)
'''


class Nice(helpers.KitTestCase):
    def test_exit_code_output_and_priority(self):
        script = self.sb.write("probe_nice.py", PROBE)
        rc, out = self.sb.tool("nice.py", script)
        self.assertEqual(rc, 7, out)
        self.assertIn("SELF", out)
        if os.name == "nt":
            self.assertIn("SELF 16384", out)                       # BELOW_NORMAL
            self.assertIn("CHILD 16384", out)                      # inherited by the grandchild

    def test_without_nice_priority_is_normal(self):                # negative control: the probe sees NORMAL when not niced
        if os.name != "nt":
            self.skipTest("Windows priority classes")
        import ctypes
        kernel = ctypes.windll.kernel32
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        if kernel.GetPriorityClass(ctypes.c_void_p(kernel.GetCurrentProcess())) == 0x4000:
            self.skipTest("this test runs below normal itself (the Windows task scheduler): the child inherits it, so there is nothing to compare")
        script = self.sb.write("probe_plain.py", PROBE)
        rc, out = helpers.run_py([script], self.sb.root)
        self.assertEqual(rc, 7)
        self.assertNotIn("SELF 16384", out)

    def test_no_argument_prints_usage(self):
        rc, out = self.sb.tool("nice.py")
        self.assertNotEqual(rc, 0)
        self.assertIn("low CPU priority", out)


if __name__ == "__main__":
    helpers.main()
