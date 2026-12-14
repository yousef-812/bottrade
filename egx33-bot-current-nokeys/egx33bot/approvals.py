"""بوابة الموافقات: لا شراء ولا بيع بدون موافقة صريحة من المستخدم."""

from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional

from . import freshness
from .store import Store


class ApprovalDesk:
    def __init__(self, store: Store, logger=None, auto_expire_hours: float = 8.0):
        self.store = store
        self.logger = logger
        self.auto_expire_hours = auto_expire_hours

    # ------------------------------------------------------------------ #
    def pending(self) -> List[Dict[str, Any]]:
        return self.store.signals(status="pending", limit=200)

    def get(self, signal_id: int) -> Optional[Dict[str, Any]]:
        return self.store.get_signal(int(signal_id))

    def approve(self, signal_id: int, by: str = "user", note: str = "") -> Dict[str, Any]:
        sig = self.get(signal_id)
        if not sig:
            return {"ok": False, "error": "الإشارة غير موجودة"}
        if sig["status"] != "pending":
            return {"ok": False, "error": f"الإشارة حالتها {sig['status']} وليست pending"}
        block = str(sig.get("fresh_block") or "").strip()
        is_auto = str(by or "").lower() in ("auto", "system")
        _fresh = freshness.gate(self.store, sig)
        if is_auto and not _fresh["ok"]:
            # فحص الحداثة: الموافقة التلقائية ممنوعة على شمعة قديمة. محتاجة بشر.
            return {"ok": False, "error": "بيانات قديمة — الموافقة التلقائية مرفوضة: " + _fresh["reason"]}
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        extra: Dict[str, Any] = {}
        if not _fresh["ok"]:
            extra["fresh_override"] = stamp
            note = (note + " | تجاوز يدوي لفحص الحداثة: " + _fresh["reason"]).strip(" |")
            if self.logger:
                self.logger.warning("تجاوز يدوي لفحص الحداثة على الإشارة #%s: %s", signal_id, _fresh["reason"])
        self.store.update_signal(signal_id, status="approved", approved_at=stamp,
                                 approved_by=by, **extra)
        self.store.record_approval(signal_id, "approve", by, note)
        if self.logger:
            self.logger.info("موافقة على الإشارة #%s (%s) من %s", signal_id, sig["ticker"], by)
        return {"ok": True, "signal": self.get(signal_id)}

    def reject(self, signal_id: int, by: str = "user", note: str = "") -> Dict[str, Any]:
        sig = self.get(signal_id)
        if not sig:
            return {"ok": False, "error": "الإشارة غير موجودة"}
        if sig["status"] != "pending":
            return {"ok": False, "error": f"الإشارة حالتها {sig['status']} وليست pending"}
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        self.store.update_signal(
            signal_id, status="rejected", rejected_at=stamp, rejected_by=by, reject_reason=note
        )
        self.store.record_approval(signal_id, "reject", by, note)
        if self.logger:
            self.logger.info("رفض للإشارة #%s (%s) من %s", signal_id, sig["ticker"], by)
        return {"ok": True, "signal": self.get(signal_id)}

    def expire_old(self) -> int:
        """إلغاء الإشارات المعلّقة التي تجاوزت عمرها."""
        n = 0
        cutoff = time.time() - self.auto_expire_hours * 3600
        for sig in self.pending():
            try:
                ts = time.mktime(time.strptime(sig["created_at"], "%Y-%m-%d %H:%M:%S"))
            except Exception:
                continue
            if ts < cutoff:
                self.store.update_signal(
                    sig["id"], status="expired",
                    reject_reason=f"انتهت مهلة الموافقة ({self.auto_expire_hours} ساعة)",
                )
                n += 1
        return n

    def approved_open(self) -> List[Dict[str, Any]]:
        return self.store.signals(status="approved", limit=100)


class PaperBroker:
    """وسيط ورقي: يسجّل «الأوامر» في السجل ولا يتصل بأي وسيط حقيقي.

    لربط وسيط مرخص (FMS/حصة/ brokerage API) نفّذ نفس الواجهة:
        submit_order(signal) -> {"ok": bool, "order_id": str}
    """

    name = "paper"

    def __init__(self, store: Store, logger=None):
        self.store = store
        self.logger = logger

    def submit_order(self, signal: Dict[str, Any]) -> Dict[str, Any]:
        payload = {
            "kind": signal.get("direction", "BUY"),
            "ticker": signal.get("ticker"),
            "entry_low": signal.get("entry_low"),
            "entry_high": signal.get("entry_high"),
            "stop": signal.get("stop"),
            "target1": signal.get("target1"),
            "target2": signal.get("target2"),
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            "mode": "paper",
        }
        self.store.log_scan("order", payload)
        if self.logger:
            self.logger.info("أمر ورقي: %s %s", payload["kind"], payload["ticker"])
        return {"ok": True, "order_id": f"PAPER-{signal.get('id')}", "payload": payload}
