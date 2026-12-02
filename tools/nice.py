"""tools/nice.py - runs any project script at low CPU priority, so it never slows a production run started meanwhile.

    python tools/nice.py tools/selfcheck.py
    python tools/nice.py tests/test_deploy.py

Use it for every heavy test / audit / sweep (assistants: always). The script runs in this same process (`runpy`), and every child
process it starts inherits the low priority. Exit code and output are the script's own.
"""
import os
import runpy
import sys

import common

if len(sys.argv) < 2:
    raise SystemExit(__doc__)
common.low_priority()
script = os.path.abspath(sys.argv[1])
sys.argv = [script] + sys.argv[2:]
sys.path.insert(0, os.path.dirname(script))
runpy.run_path(script, run_name="__main__")
