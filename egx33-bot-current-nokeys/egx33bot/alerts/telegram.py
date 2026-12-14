"""إرسال تنبيهات تليجرام — التوكن ومعرف الشات من متغيرات البيئة فقط.

لا يُكتب أي توكن داخل الكود ولا في ملفات الإعدادات:
  export TELEGRAM_BOT_TOKEN="123456:ABC..."
  export TELEGRAM_CHAT_ID="-1001234567890"
إن لم تُضبط، يعمل الروبوت في وضع dry-run: يسجّل الرسالة في السجل ويكتبها
في ملف محلي (data/outbox/) بدل إرسالها.
"""

from __future__ import annotations

import json
import os
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional


class Telegram:
    name = "telegram"

    def __init__(
        self,
        token_env: str = "TELEGRAM_BOT_TOKEN",
        chat_env: str = "TELEGRAM_CHAT_ID",
        timeout: int = 20,
        retries: int = 3,
        outbox_dir: Optional[Path] = None,
    ):
        self.token_env = token_env
        self.chat_env = chat_env
        self.timeout = timeout
        self.retries = retries
        self.outbox_dir = outbox_dir
        self.ctx = ssl.create_default_context()
        self.ctx.check_hostname = False
        self.ctx.verify_mode = ssl.CERT_NONE
        self.last_error: Optional[str] = None
        self.sent = 0
        self.failed = 0

    # ------------------------------------------------------------------ #
    @property
    def token(self) -> str:
        return (os.environ.get(self.token_env) or "").strip()

    @property
    def chat_id(self) -> str:
        return (os.environ.get(self.chat_env) or "").strip()

    @property
    def enabled(self) -> bool:
        return bool(self.token and self.chat_id)

    # ------------------------------------------------------------------ #
    def _api(self, method: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        data = urllib.parse.urlencode(payload).encode("utf-8")
        last: Optional[Exception] = None
        for attempt in range(self.retries):
            try:
                req = urllib.request.Request(
                    url, data=data,
                    headers={"User-Agent": "EGX33Bot/1.0", "Content-Type": "application/x-www-form-urlencoded"},
                )
                with urllib.request.urlopen(req, timeout=self.timeout, context=self.ctx) as resp:
                    body = json.loads(resp.read().decode("utf-8", "replace"))
                    if body.get("ok"):
                        return body
                    last = RuntimeError(f"telegram error: {body.get('description')}")
            except Exception as exc:
                last = exc
            time.sleep(1.6 ** attempt)
        self.last_error = f"{type(last).__name__}: {last}" if last else "unknown"
        raise last if last else RuntimeError("telegram failed")

    # ------------------------------------------------------------------ #
    def send(self, message: str, silent: bool = False) -> Dict[str, Any]:
        """يرسل رسالة. يعيد dict {'sent': bool, 'mode': 'telegram'|'dryrun', ...}."""
        if not self.enabled:
            self._write_outbox(message)
            return {"sent": False, "mode": "dryrun", "reason": "missing env vars",
                    "message": message}
        try:
            self._api("sendMessage", {
                "chat_id": self.chat_id,
                "text": message,
                "disable_web_page_preview": True,
                "disable_notification": bool(silent),
            })
            self.sent += 1
            return {"sent": True, "mode": "telegram", "message": message}
        except Exception as exc:
            self.failed += 1
            self._write_outbox(message, error=str(exc))
            return {"sent": False, "mode": "error", "reason": str(exc), "message": message}

    def _write_outbox(self, message: str, error: str = "") -> None:
        if not self.outbox_dir:
            return
        self.outbox_dir.mkdir(parents=True, exist_ok=True)
        name = f"outbox-{time.strftime('%Y%m%d-%H%M%S')}.txt"
        body = message + (f"\n\n[ERROR] {error}" if error else "\n\n[DRY-RUN] لم تُضبط متغيرات البيئة")
        (self.outbox_dir / name).write_text(body, encoding="utf-8")

    def status(self) -> Dict[str, Any]:
        return {
            "enabled": self.enabled,
            "token_env": self.token_env,
            "chat_env": self.chat_env,
            "token_present": bool(self.token),
            "chat_present": bool(self.chat_id),
            "sent": self.sent,
            "failed": self.failed,
            "last_error": self.last_error,
            "mode": "telegram" if self.enabled else "dryrun",
        }
