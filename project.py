"""project.py - the ONE place that names this project. Everything generic in tools/ asks this file, never hard-codes a name.

To start a new project from the kit: copy the skeleton, edit THIS file first (checklist step 3), then the rest.
It is plain data (no imports, no side effects) so every tool can load it by path, also from a different folder.
"""
NAME = "ebay-deals"                         # shown in dashboards, task names, log headers
ENV_PREFIX = "EBAY_DEALS"                   # <PREFIX>_ROOT moves the data root (tests use it); <PREFIX>_RUN_ID / _RUNLOG belong to the run logger
ROOT_MARKERS = ("project.py", "core")         # a folder is this project's root when all of these exist (selfheal / deploy refuse other folders)

# The frozen zone: (path relative to the project root, why it is core). Sealed by tools/core_seal.py, protected by the hook guard,
# and a deploy that touches one of them needs the owner's explicit yes. Extensions, adapters' fakes, docs, tests are NOT core.
CORE_FILES = (
    ("project.py", "names the project"), ("cli.py", "entry point, starts the runs"),
    ("core/settings.py", "every path and flag"), ("core/state.py", "the one source of truth, the 24 h purge"), ("core/rules.py", "the hard limits"),
    ("core/gatekeeper.py", "the last check"), ("core/actions.py", "the irreversible action"), ("core/value.py", "landed cost, profit, the elite gate"), ("core/judge.py", "the headless Claude call"),
    ("adapters/ebay_source.py", "the only code that talks to eBay"), ("adapters/telegram.py", "the only code that sends messages"),
    ("adapters/ports.py", "the contract of the outside world"),
    ("tools/common.py", "shared helpers"), ("tools/locks.py", "byte locks"), ("tools/run_logger.py", "starts and logs runs"),
    ("tools/core_seal.py", "the seal"), ("tools/vinted_ref_worker.py", "the read-only bridge to the Vinted valuation"),
)

# `python cli.py <command>` commands that are PRODUCTION runs: they go through the run logger (log + index line + liveness lock),
# take the account lock and are what the hook guard / deploy / housekeeping wait for.
PRODUCTION_COMMANDS = ("run",)

# What identifies one "target" (= one account at one destination): the account lock, the weekly cap and the dashboard rows use this.
TARGET_FIELDS = ("destination", "account")

# Files whose KEY=VALUE values must never appear in a log or a report (the run logger masks them; selfheal reads key names only).
SECRET_FILES = (".env",)
SECRET_KEY_PATTERN = r"USER|PASS|PW|SECRET|TOKEN|KEY|AUTH|CRED|CLIENT"
REQUIRED_CONFIG_KEYS = ()                     # EBAY_CLIENT_ID / EBAY_CLIENT_SECRET are checked by the gatekeeper at the first request; TELEGRAM_* are optional (HTML only)

# Scheduled tasks tools/selfheal.py keeps alive: name -> (hidden-runner job, schtasks schedule args, what it is for in Greek)
SCHEDULED_TASKS = (
    # hourly, but `cli.py run` exits at once when no slot of config/schedule.json is due: six real sweeps a day, caught up when the PC is on
    ("ebay-deals sweep", "daily", ("/SC", "HOURLY", "/ST", "08:00"), "σάρωση eBay ανά slot"),
    ("ebay-deals selfcheck", "selfcheck", ("/SC", "WEEKLY", "/D", "SUN", "/ST", "12:30"), "εβδομαδιαίος αυτοέλεγχος"),
    ("ebay-deals backup", "backup", ("/SC", "DAILY", "/ST", "21:30"), "ημερήσιο αντίγραφο της βάσης"),
)
REQUIRED_BINARIES = ()                        # e.g. (("ffmpeg", "warn", "videos will fail"),) - only reported, never installed
REQUIRED_PACKAGES = ()                      # standard library only: urllib, sqlite3, json (Telegram uses urllib too)
MIN_FREE_DISK_GB = 1.0

# The FAST tests tools/deploy.py runs on the INSTALLED files right after copying them (a failure restores the old files). Keep this list
# short and quick, and never list a test that starts a deploy or takes the install lock - it is held at that moment.
# tools/selfcheck.py runs ALL tests of tests/ (the nightly check); `--quick` runs only these.
POST_INSTALL_TESTS = ("test_flow", "test_gatekeeper", "test_core_seal")

# Deploy: never copied from the stage folder into production (runtime data, secrets, state). Matched on forward-slash relative paths.
DEPLOY_DENY_PREFIXES = (".pytest_cache/", "state/", "control/", "run_logs/", "deploy_backups/", "inbox/", "outbox/", "fake_destination/", "__pycache__/", ".git/", ".claude/", ".venv/", "samples/", "vendor/")
DEPLOY_DENY_NAMES = ("core_seal.json", "deploy_manifest.json", ".env", "claude.md", ".gitignore", ".git")   # the seal is WRITTEN by the install (its last step), never copied; .git is a FILE in a git-worktree stage
DEPLOY_DENY_GLOBS = ("*.sqlite*", "*.env", "*.deploy_tmp", "*.pyc", "*.log", "*.lock", "*.BACKUP_before_*")

# Housekeeping: folders in the root that are leftovers of finished runs (removed only when they hold NO deliverable), and what a deliverable is.
LEFTOVER_DIR_REGEX = r"(batch|scratch)_\d+"
DELIVERABLE_EXT = (".txt", ".csv", ".zip", ".mp4", ".jpg", ".png", ".svg", ".pdf")
# Housekeeping: top-level names the planner may never produce an item for (second guard on top of the fixed list of leftovers).
PROTECTED_TOP = ("state", "control", "run_logs", "deploy_backups", "inbox", "outbox", "fake_destination", ".git", ".claude", "tests", "docs", ".venv", "samples", "config", "vendor")
PROTECTED_SUFFIXES = (".sqlite", ".sqlite-wal", ".sqlite-shm", ".env", ".csv")   # ledgers / state / secrets
