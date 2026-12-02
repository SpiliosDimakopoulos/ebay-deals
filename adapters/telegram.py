"""adapters/telegram.py - sends the alert text to the owner's own Telegram chat (Bot API sendMessage, free, official). urllib only (no httpx).

Config in .env: TELEGRAM_TOKEN, TELEGRAM_CHAT_ID. Missing config -> NotSent: definitively nothing left, the message stays in the outbox and the
HTML report is the fallback. exists() cannot ask Telegram (the Bot API has no "find my message"); it reports the message_id Telegram itself
returned to THIS process for the key. In shadow mode (config/mode.json {"telegram": false}) cli.py never calls this adapter at all.
"""
import json
import urllib.error
import urllib.parse
import urllib.request

from adapters.ports import DestinationPort, NotSent
from core import settings


def config():
    env = settings.env_file()
    return env.get("TELEGRAM_TOKEN"), env.get("TELEGRAM_CHAT_ID")


class _Response:
    def __init__(self, status_code, body):
        self.status_code, self._body = status_code, body

    def json(self):
        return json.loads(self._body or "{}")


def _urllib_post(url, data=None, timeout=30):
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data or {}).encode("utf-8"), method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return _Response(r.status, r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        return _Response(e.code, e.read().decode("utf-8", "replace"))


class TelegramDestination(DestinationPort):
    def __init__(self, post=None):
        self._post, self._sent = post or _urllib_post, {}

    def send(self, name, data, key):
        token, chat = config()
        if not token or not chat:
            raise NotSent("Telegram is not configured (TELEGRAM_TOKEN / TELEGRAM_CHAT_ID in .env)")
        try:
            r = self._post(f"https://api.telegram.org/bot{token}/sendMessage",
                           data={"chat_id": chat, "text": data.decode("utf-8"), "disable_web_page_preview": "true"}, timeout=30)
        except Exception as e:
            raise RuntimeError(f"Telegram request failed ({type(e).__name__})") from None   # unknown outcome; never echo the URL (it holds the token)
        if r.status_code in (400, 401, 403, 404):
            raise NotSent(f"Telegram refused the message (HTTP {r.status_code})")
        body = r.json() if r.status_code == 200 else {}
        if not body.get("ok"):
            raise RuntimeError(f"Telegram answered HTTP {r.status_code} without ok")
        self._sent[key] = str(body["result"]["message_id"])
        return self._sent[key]

    def exists(self, key):
        return key in self._sent
