"""منبهات التليفون — ريلاي بسيط على نفس السيرفر.

السيرفر بيحتفظ بقايمة منبهات (label + وقت بتوقيت القاهرة)، والتطبيق على التليفون
بيسحبها كل شوية ويضبطها في AlarmManager. التوكن منفصل تماماً (EGX33_ALARM_TOKEN):
مش توكن التطبيق ولا المُنفِّذ ولا الريموت ولا بيانات السوق، وبيفتح /api/alarms بس.
مفيش هنا أي وصول للحساب أو الأوامر أو الأسعار.
"""

from __future__ import annotations

import hmac
import os
import re
import secrets
import time
from typing import Any, Dict, List

from . import appstate
from .clock import now_cairo

TOKEN_ENV = "EGX33_ALARM_TOKEN"
STORE_KEY = "phone_alarms"
MAX_ALARMS = 50
MAX_LABEL = 120
RATE_PER_MIN = 120
AT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2})?$")

_calls: List[float] = []


def configured() -> bool:
    return bool(os.environ.get(TOKEN_ENV, ""))


def token_ok(given) -> bool:
    want = os.environ.get(TOKEN_ENV, "")
    if not want or not given:
        return False
    return hmac.compare_digest(str(given), want)


def rate_ok() -> bool:
    now = time.time()
    _calls[:] = [t for t in _calls if now - t < 60]
    if len(_calls) >= RATE_PER_MIN:
        return False
    _calls.append(now)
    return True


def _load(cfg) -> List[Dict[str, Any]]:
    row = appstate.get(cfg, STORE_KEY, [])
    return row if isinstance(row, list) else []


def _save(cfg, items: List[Dict[str, Any]]) -> None:
    appstate.put(cfg, STORE_KEY, items[-MAX_ALARMS:])


def list_alarms(cfg) -> Dict[str, Any]:
    items = [a for a in _load(cfg) if a.get("enabled", True)]
    items.sort(key=lambda a: str(a.get("at") or ""))
    return {"ok": True, "alarms": items,
            "now_cairo": now_cairo().strftime("%Y-%m-%d %H:%M:%S")}


def create(cfg, body: Dict[str, Any]) -> Dict[str, Any]:
    label = str(body.get("label") or "").strip()[:MAX_LABEL]
    at = str(body.get("at") or "").strip()
    if not label:
        return {"ok": False, "error": "label required"}
    if not AT_RE.match(at):
        return {"ok": False, "error": "at must be 'YYYY-MM-DD HH:MM' (Africa/Cairo)"}
    at = at.replace("T", " ")[:16]
    now_s = now_cairo().strftime("%Y-%m-%d %H:%M")
    if at <= now_s:
        return {"ok": False, "error": "at is in the past"}
    items = _load(cfg)
    if len([a for a in items if a.get("enabled", True)]) >= MAX_ALARMS:
        return {"ok": False, "error": "too many alarms"}
    alarm = {
        "id": secrets.token_hex(6),
        "label": label,
        "at": at,
        "enabled": True,
        "created_at": now_cairo().strftime("%Y-%m-%d %H:%M:%S"),
    }
    items.append(alarm)
    _save(cfg, items)
    return {"ok": True, "alarm": alarm}


def delete(cfg, body: Dict[str, Any]) -> Dict[str, Any]:
    aid = str(body.get("id") or "").strip()
    if not aid:
        return {"ok": False, "error": "id required"}
    items = _load(cfg)
    new = [a for a in items if str(a.get("id")) != aid]
    if len(new) == len(items):
        return {"ok": False, "error": "alarm not found"}
    _save(cfg, new)
    return {"ok": True, "deleted": aid}
