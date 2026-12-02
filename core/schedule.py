"""core/schedule.py - the day's slots. config/schedule.json says WHICH modes ("new", "auction") run at which hour; the hourly task asks
`slot_for` and the run does exactly that slot. A broken file is refused with the reason (ValueError), never silently cut."""
import json
import os
import time

from core import rules, settings, state

DEFAULT = {"slots": {"8": ["new", "auction"], "11": ["new", "auction"], "14": ["new", "auction"], "17": ["new", "auction"], "20": ["new", "auction"], "23": ["new", "auction"]}}


def load(path=None):
    """{"slots": {...}} from config/schedule.json. ValueError with the reason when it is invalid (a missing file means the default)."""
    path = path or settings.config_file("schedule.json")
    if not os.path.exists(path):
        data = DEFAULT
    else:
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as e:
            raise ValueError(f"schedule.json cannot be read ({type(e).__name__}: {e})") from e
    bad = rules.check_schedule(data.get("slots") if isinstance(data, dict) else None)
    if bad:
        raise ValueError(bad)
    return data


def today_key(now=None):
    return time.strftime("%Y%m%d", time.localtime(now))


def slot_for(conn, slots, now=None):
    """(hour, modes) of the first slot whose hour has come and that did not run today, else None. Two missed slots run one per tick, the earlier first."""
    now = now if now is not None else time.time()
    day, hour = today_key(now), time.localtime(now).tm_hour
    for h in sorted(int(x) for x in slots):
        if h <= hour and not state.slot_done(conn, day, h):
            return h, list(slots[str(h)])
    return None
