"""حارس الجلسة وحالات وقف التداول (قواعد البورصة المصرية)."""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, Optional

from . import clock


class SessionGuard:
    def __init__(self, cfg: Dict[str, Any]):
        self.cfg = cfg or {}
        sc = self.cfg.get("session", {}) if isinstance(self.cfg, dict) else {}
        self.open_hm = sc.get("open", "10:00")
        self.close_hm = sc.get("close", "14:30")
        self.preopen_hm = sc.get("preopen", "09:30")
        self.halt_soft_pct = float(sc.get("halt_soft_pct", 10.0))
        self.halt_soft_minutes = int(sc.get("halt_soft_minutes", 10))
        self.halt_hard_pct = float(sc.get("halt_hard_pct", 20.0))

    # ------------------------------------------------------------------ #
    def state(self, now: Optional[dt.datetime] = None) -> str:
        return clock.market_state(now, self.open_hm, self.close_hm, self.preopen_hm)

    def state_ar(self, now: Optional[dt.datetime] = None) -> str:
        return clock.state_ar(self.state(now))

    def is_open(self, now: Optional[dt.datetime] = None) -> bool:
        return self.state(now) == "open"

    def progress(self, now: Optional[dt.datetime] = None) -> float:
        return clock.session_progress(now, self.open_hm, self.close_hm)

    def next_open(self, now: Optional[dt.datetime] = None) -> dt.datetime:
        now = now or clock.now_cairo()
        day = now.date()
        for _ in range(10):
            if clock.is_trading_day(day):
                s, _ = clock.session_window(day, self.open_hm, self.close_hm)
                if now < s:
                    return s
            day = day + dt.timedelta(days=1)
        return now + dt.timedelta(days=1)

    def seconds_to_close(self, now: Optional[dt.datetime] = None) -> float:
        now = now or clock.now_cairo()
        _, e = clock.session_window(now.date(), self.open_hm, self.close_hm)
        return max(0.0, (e - now).total_seconds())

    # ------------------------------------------------------------------ #
    def limits(self, reference_price: float) -> Dict[str, float]:
        """حدود السعر اليومية (ناعم ±10% وصلب ±20%) من السعر المرجعي."""
        if not reference_price:
            return {"soft_up": 0.0, "soft_down": 0.0, "hard_up": 0.0, "hard_down": 0.0}
        return {
            "soft_up": round(reference_price * (1 + self.halt_soft_pct / 100.0), 4),
            "soft_down": round(reference_price * (1 - self.halt_soft_pct / 100.0), 4),
            "hard_up": round(reference_price * (1 + self.halt_hard_pct / 100.0), 4),
            "hard_down": round(reference_price * (1 - self.halt_hard_pct / 100.0), 4),
        }

    def halt_state(self, price: Optional[float], reference_price: Optional[float]) -> Dict[str, Any]:
        """هل السهم في حالة وقف؟ none | soft | hard."""
        if not price or not reference_price:
            return {"state": "unknown", "pct": None, "limits": {}}
        lim = self.limits(reference_price)
        pct = round((price / reference_price - 1.0) * 100.0, 6)
        if pct >= self.halt_hard_pct:
            state = "hard"
        elif pct <= -self.halt_hard_pct:
            state = "hard"
        elif pct >= self.halt_soft_pct:
            state = "soft"
        elif pct <= -self.halt_soft_pct:
            state = "soft"
        else:
            state = "none"
        return {
            "state": state,
            "pct": round(pct, 2),
            "limits": lim,
            "soft_minutes": self.halt_soft_minutes,
            "message": {
                "none": "ضمن الحدود — لا وقف",
                "soft": f"وقف ناعم ({self.halt_soft_pct}%) لمدة {self.halt_soft_minutes} دقيقة",
                "hard": f"وقف صلب ({self.halt_hard_pct}%) — لا يمكن التداول",
                "unknown": "لا توجد سعر مرجعي",
            }.get(state, ""),
        }
