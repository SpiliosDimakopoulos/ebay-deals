"""core/settings.py - every path and every flag of the system, in one place. Nothing is cached: each call reads the environment
again, so a test (or an owner) changes behaviour by setting a variable, never by editing code.

Layout under root():  state/ebay.sqlite (the one source of truth)  state/vinted_ref.sqlite (read-only copy of the Vinted database, for valuation)
state/deals.html  state/photos/<day>/ (thumbnails for the judge, 1 day)  control/ (STOP, PAUSE)  config/ (queries, countries, schedule, title_terms, mode)
run_logs/  outbox/ (Telegram texts)  deploy_backups/
"""
import importlib.util
import os

_HERE = os.path.dirname(os.path.abspath(__file__))
CODE = os.path.dirname(_HERE)                  # where project.py and the program live; root() may point elsewhere (tests, a data drive)
_PROJECT = []


def project():
    """project.py loaded by path (cached) - this module must work before anything is on sys.path."""
    if not _PROJECT:
        spec = importlib.util.spec_from_file_location("kit_project", os.path.join(CODE, "project.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _PROJECT.append(mod)
    return _PROJECT[0]


def env_name(suffix):
    return f"{project().ENV_PREFIX}_{suffix}"


def root():
    return os.path.abspath(os.environ.get(env_name("ROOT")) or CODE)


def path(*parts):
    return os.path.join(root(), *parts)


def state_dir(): return path("state")
def db_path(): return os.path.join(state_dir(), "ebay.sqlite")
def vinted_ref_path(): return os.path.join(state_dir(), "vinted_ref.sqlite")
def html_path(): return os.path.join(state_dir(), "deals.html")
def photo_dir(day): return os.path.join(state_dir(), "photos", day)
def config_file(name): return os.path.join(CODE, "config", name)       # config is code-adjacent (deployed), not data
def control_dir(): return path("control")
def stop_file(): return os.path.join(control_dir(), "STOP")
def pause_file(): return os.path.join(control_dir(), "PAUSE")
def log_dir(): return path("run_logs")
def outbox_dir(): return path("outbox")


def flag(name, default=False):
    """A boolean switch from the environment (<PREFIX>_<NAME>=1/true/yes). The only flags are the ones listed in the README."""
    v = os.environ.get(env_name(name))
    return default if v is None else v.strip().lower() in ("1", "true", "yes", "on")


def runlog_enabled():
    return os.environ.get(env_name("RUNLOG")) != "0"          # the run logger's off switch; it is fail-open, never fail-closed


def env_file():
    """{KEY: value} of <root>/.env. Values are read for use only and are never printed or logged anywhere (HARD RULE 11)."""
    out = {}
    p = path(".env")
    if os.path.isfile(p):
        with open(p, encoding="utf-8") as f:
            for ln in f:
                if "=" in ln and not ln.lstrip().startswith("#"):
                    k, v = ln.split("=", 1)
                    out[k.strip()] = v.strip().strip('"')
    return out


def vinted_root():
    """The vinted-deals folder (read-only source of valuation data): VINTED_DEALS_ROOT in .env, else the sibling folder."""
    return env_file().get("VINTED_DEALS_ROOT") or os.path.join(os.path.dirname(CODE), "vinted-deals")
