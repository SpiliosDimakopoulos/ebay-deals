"""tools/run_hidden.py - what a scheduled task starts (`pythonw tools\\run_hidden.py <job>`): runs one named job with no console window
and appends its output to run_logs/hidden_<job>.log, so a job that dies leaves a trace instead of vanishing (pythonw has no stderr).
The job names are the ones in project.SCHEDULED_TASKS; this table is the ONE place that says what each job runs.
"""
import os
import subprocess
import sys
import time

import common

JOBS = {"daily": [os.path.join("..", "cli.py"), "run"], "selfcheck": ["selfcheck.py"], "housekeeping": ["housekeeping.py", "--apply", "--quiet"],
        "selfheal": ["selfheal.py", "--apply", "--quiet"], "backup": ["state_backup.py", "snapshot"]}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or argv[0] not in JOBS:
        return 2
    cmd = [common.python_exe(), os.path.join(common.HERE, JOBS[argv[0]][0])] + JOBS[argv[0]][1:]
    os.makedirs(common.S.log_dir(), exist_ok=True)
    with open(os.path.join(common.S.log_dir(), f"hidden_{argv[0]}.log"), "a", encoding="utf-8", newline="\n") as log:
        log.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} {argv[0]}\n")
        log.flush()
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        return subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, env=env, creationflags=common.NO_WINDOW).returncode


if __name__ == "__main__":
    sys.exit(main())
