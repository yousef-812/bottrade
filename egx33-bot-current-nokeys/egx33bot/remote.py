"""أوامر PowerShell من كمبيوتر المستخدم (قناة مساعدة).

الفكرة زي المُنفِّذ: السيرفر بيحط أوامر في طابور، وبرنامج صغير على الكمبيوتر
بيسأل السيرفر (اتصال خارج بس) وينفّذ الأمر ويرجّع المخرجات.

قواعد الأمان:
  * توكن منفصل تماماً (EGX33_REMOTE_TOKEN) — مش توكن التطبيق ولا المُنفِّذ.
  * مفيش أي بورت داخل، ولا استقبال اتصالات: الكمبيوتر هو اللي بيسأل.
  * الأمر بيموت بعد EXPIRE ثانية لو محدش سحبه، وبيتسحب مرة واحدة.
  * كل أمر ومخرجاته بيتسجلوا في حالة السيرفر (app_state).
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from typing import Any, Dict, List

from . import appstate
from .clock import now_cairo

TOKEN_ENV = "EGX33_REMOTE_TOKEN"
QUEUE_KEY = "remote_queue"
HEARTBEAT_KEY = "remote_heartbeat"
ONLINE_WINDOW = 60.0
EXPIRE = 300.0
MAX_QUEUE = 60
MAX_OUT = 20000
UPLOAD_DIR = os.environ.get("EGX33_UPLOAD_DIR") or "/app/state/uploads"
MAX_UPLOAD = 200 * 1024 * 1024
MAX_PATH = 1000              # حد طول المسار المطلوب من الجهاز


def configured() -> bool:
    return bool(os.environ.get(TOKEN_ENV, ""))


def token_ok(given) -> bool:
    want = os.environ.get(TOKEN_ENV, "")
    if not want or not given:
        return False
    return hmac.compare_digest(str(given), want)


def _queue(cfg) -> List[Dict[str, Any]]:
    row = appstate.get(cfg, QUEUE_KEY, [])
    return row if isinstance(row, list) else []


def _save(cfg, queue: List[Dict[str, Any]]) -> None:
    appstate.put(cfg, QUEUE_KEY, queue[-MAX_QUEUE:])


def _expire(queue: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    now = time.time()
    for item in queue:
        if item.get("status") == "queued" and now - float(item.get("at") or 0) > EXPIRE:
            item["status"] = "expired"
    return queue


def enqueue(cfg, command, by: str = "agent") -> Dict[str, Any]:
    text = str(command or "").strip()
    if not text:
        return {"ok": False, "error": "الأمر فاضي"}
    queue = _expire(_queue(cfg))
    item = {
        "id": secrets.token_hex(8),
        "kind": "command",
        "command": text[:4000],
        "by": str(by or "agent")[:40],
        "at": time.time(),
        "at_cairo": now_cairo().strftime("%Y-%m-%d %H:%M:%S"),
        "status": "queued",
        "stdout": None,
        "stderr": None,
        "exit_code": None,
        "done_at": None,
    }
    queue.append(item)
    _save(cfg, queue)
    return {"ok": True, "id": item["id"], "at": item["at_cairo"]}


def enqueue_fetch(cfg, path, by: str = "agent") -> Dict[str, Any]:
    """أمر من نوع fetch: الجهاز يرفع ملف من مسار حرفي (مش أمر شل) على /api/remote/upload."""
    raw = str(path or "").strip()
    if not raw:
        return {"ok": False, "error": "المسار فاضي"}
    if len(raw) > MAX_PATH:
        return {"ok": False, "error": "المسار أطول من الحد (%d حرف)" % MAX_PATH}
    if any(ord(ch) < 32 for ch in raw):
        return {"ok": False, "error": "المسار فيه حروف تحكم"}
    # المساعد الأقدم من 1.1 مش بيفهم النوع ده: كان هيعتبر المسار أمر شل. نرفض بدل الفشل الصامت.
    hb = appstate.get(cfg, HEARTBEAT_KEY, {}) or {}
    ver = str(hb.get("version") or "0")
    try:
        major, minor = [int(x) for x in ver.split(".")[:2]]
    except Exception:
        major, minor = 0, 0
    if (major, minor) < (1, 1):
        return {"ok": False,
                "error": "نسخة المساعد على الجهاز %s — نوع fetch محتاج 1.1 أو أحدث، حدّث المساعد الأول" % ver}
    queue = _expire(_queue(cfg))
    item = {
        "id": secrets.token_hex(8),
        "kind": "fetch",
        "path": raw,
        "command": None,
        "by": str(by or "agent")[:40],
        "at": time.time(),
        "at_cairo": now_cairo().strftime("%Y-%m-%d %H:%M:%S"),
        "status": "queued",
        "stdout": None,
        "stderr": None,
        "exit_code": None,
        "done_at": None,
    }
    queue.append(item)
    _save(cfg, queue)
    return {"ok": True, "id": item["id"], "kind": "fetch", "at": item["at_cairo"]}


def pending(cfg) -> Dict[str, Any]:
    queue = _expire(_queue(cfg))
    _save(cfg, queue)
    for item in queue:
        if item.get("status") == "queued":
            item["status"] = "taken"
            item["taken_at"] = time.time()
            _save(cfg, queue)
            out = {"id": item["id"], "kind": item.get("kind") or "command"}
            if out["kind"] == "fetch":
                out["path"] = item.get("path")
            else:
                out["command"] = item.get("command")
            return {"ok": True, "command": out}
    return {"ok": True, "command": None}


def result(cfg, body: Dict[str, Any]) -> Dict[str, Any]:
    rid = str(body.get("id") or "")
    queue = _queue(cfg)
    for item in queue:
        if item.get("id") == rid:
            item["status"] = "done" if body.get("ok", True) else "error"
            item["stdout"] = str(body.get("stdout") or "")[:MAX_OUT]
            item["stderr"] = str(body.get("stderr") or "")[:MAX_OUT]
            item["exit_code"] = body.get("exit_code")
            item["done_at"] = now_cairo().strftime("%Y-%m-%d %H:%M:%S")
            _save(cfg, queue)
            return {"ok": True}
    return {"ok": False, "error": "الأمر مش موجود"}


def heartbeat(cfg, info: Dict[str, Any]) -> Dict[str, Any]:
    row = {
        "at": time.time(),
        "at_cairo": now_cairo().strftime("%Y-%m-%d %H:%M:%S"),
        "host": str(info.get("host") or "")[:80],
        "user": str(info.get("user") or "")[:80],
        "version": str(info.get("version") or "")[:40],
    }
    appstate.put(cfg, HEARTBEAT_KEY, row)
    return row


def status(cfg, limit: int = 10) -> Dict[str, Any]:
    hb = appstate.get(cfg, HEARTBEAT_KEY, {})
    if not isinstance(hb, dict):
        hb = {}
    age = None
    if hb.get("at"):
        try:
            age = round(time.time() - float(hb["at"]), 1)
        except Exception:
            age = None
    queue = _expire(_queue(cfg))
    _save(cfg, queue)
    counts = {"queued": 0, "taken": 0, "done": 0, "error": 0, "expired": 0}
    for item in queue:
        key = str(item.get("status") or "")
        if key in counts:
            counts[key] += 1
    recent = [i for i in queue if i.get("status") in ("done", "error")][-max(1, int(limit)):]
    return {
        "ok": True,
        "configured": configured(),
        "online": bool(age is not None and age < ONLINE_WINDOW),
        "seconds_since_seen": age,
        "last_seen": hb.get("at_cairo"),
        "host": hb.get("host"),
        "user": hb.get("user"),
        "version": hb.get("version"),
        "counts": counts,
        "recent": recent,
    }


# --------------------------------------------------------------------------- #
# نقل ملفات من جهاز المستخدم (مسار مؤقت)
# --------------------------------------------------------------------------- #
def safe_name(name) -> str:
    base = os.path.basename(str(name or "")).strip()
    base = "".join(c for c in base if c.isalnum() or c in "._-")
    return (base or "upload.bin")[:120]


def save_upload_stream(cfg, name, stream, length: int) -> Dict[str, Any]:
    """يستقبل ملف من الكمبيوتر على شكل chunks ويكتبه على القرص (من غير تحميله في الرام)."""
    if not length or length <= 0:
        return {"ok": False, "error": "ملف فاضي"}
    if length > MAX_UPLOAD:
        return {"ok": False, "error": "الملف أكبر من الحد (%d MB)" % (MAX_UPLOAD // (1024 * 1024))}
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    fname = safe_name(name)
    path = os.path.join(UPLOAD_DIR, fname)
    digest = hashlib.sha256()
    written = 0
    with open(path, "wb") as fh:
        remaining = length
        while remaining > 0:
            chunk = stream.read(min(1024 * 1024, remaining))
            if not chunk:
                break
            fh.write(chunk)
            digest.update(chunk)
            written += len(chunk)
            remaining -= len(chunk)
    if written != length:
        try:
            os.remove(path)
        except Exception:
            pass
        return {"ok": False, "error": "الملف وصل ناقص (%d من %d)" % (written, length)}
    return {"ok": True, "name": fname, "bytes": written, "sha256": digest.hexdigest()}


def upload_path(name):
    fname = safe_name(name)
    path = os.path.join(UPLOAD_DIR, fname)
    return path if os.path.isfile(path) else None


def uploads():
    try:
        names = sorted(os.listdir(UPLOAD_DIR))
    except Exception:
        return []
    out = []
    for fname in names:
        path = os.path.join(UPLOAD_DIR, fname)
        try:
            out.append({"name": fname, "bytes": os.path.getsize(path)})
        except Exception:
            continue
    return out
