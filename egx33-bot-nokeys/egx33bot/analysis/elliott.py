"""التحليل الموجي (إليوت) — تنفيذ heuristics صريح وليس تنبؤًا.

المنطق:
  1. Zigzag لتحديد القمم/القيعان (مثل 1.5×ATR أو 5% حركة).
  2. عدّ أرجل الموجة من آخر القمم/القيعان.
  3. تحديد المرحلة: موجة دافعة (1-5) أو تصحيحية (A-B-C).
  4. أهداف فيبوناتشي: الموجة 3 = 1.618 من الموجة 1، الموجة 5 = 0.618/1.0
     من طول الموجة 3، التصحيح C = 0.618 من A.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence


@dataclass
class WaveState:
    phase: str = "unclear"            # impulse | wave3 | wave5 | corrective | unclear
    direction: str = "neutral"         # up | down | neutral
    label: str = "غير محدد"
    confidence: float = 0.0
    target: Optional[float] = None
    target_reason: str = ""
    legs: List[Dict[str, Any]] = field(default_factory=list)
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "phase": self.phase,
            "direction": self.direction,
            "label": self.label,
            "confidence": round(self.confidence, 3),
            "target": round(self.target, 4) if self.target else None,
            "target_reason": self.target_reason,
            "legs": self.legs,
            "note": self.note,
        }


def zigzag(
    candles: Sequence[Dict[str, Any]],
    threshold_pct: float = 5.0,
    atr_value: Optional[float] = None,
    atr_mult: float = 1.5,
    min_legs: int = 5,
) -> List[Dict[str, Any]]:
    """قمة/قاع متناوبان مع عتبة = max(نسبة%, 1.5×ATR)."""
    if len(candles) < 10:
        return []
    thr_pct = threshold_pct / 100.0
    pivots: List[Dict[str, Any]] = []
    last_price = candles[0]["close"]
    direction = 0  # 1 صاعد، -1 هابط
    extreme = last_price
    extreme_i = 0
    for i, c in enumerate(candles):
        h, l = c["high"], c["low"]
        if direction >= 0 and h >= extreme:
            extreme, extreme_i = h, i
        if direction <= 0 and l <= extreme:
            extreme, extreme_i = l, i
        move_pct = abs(extreme - last_price) / max(last_price, 1e-9)
        thr_atr = (atr_value or 0.0) * atr_mult
        if move_pct >= thr_pct or (thr_atr and abs(extreme - last_price) >= thr_atr):
            pivots.append({
                "i": extreme_i,
                "date": candles[extreme_i]["date"],
                "price": extreme,
                "type": "high" if extreme >= last_price else "low",
            })
            last_price = extreme
            direction = -1 if extreme >= last_price else 1
            if pivots[-1]["type"] == "high":
                direction = -1
            else:
                direction = 1
            extreme = candles[i]["close"]
            extreme_i = i
    if len(pivots) >= 2:
        pivots = pivots[-max(min_legs + 2, 8):]
    return pivots


def classify(
    candles: Sequence[Dict[str, Any]],
    atr_value: Optional[float] = None,
    cfg: Optional[Dict[str, Any]] = None,
) -> WaveState:
    cfg = cfg or {}
    thr_pct = float(cfg.get("min_pivot_pct", 5.0))
    atr_mult = float(cfg.get("zigzag_atr_mult", 1.5))
    fib3 = float(cfg.get("fib_wave3", 1.618))
    fib5a = float(cfg.get("fib_wave5_a", 0.618))
    fib5b = float(cfg.get("fib_wave5_b", 1.0))

    pivots = zigzag(candles, thr_pct, atr_value, atr_mult)
    state = WaveState()
    if len(pivots) < 3:
        state.note = "عدد القمم/القيعان غير كافٍ لتحديد الموجة"
        return state

    state.legs = [
        {"type": p["type"], "price": round(p["price"], 4), "date": p["date"]} for p in pivots[-6:]
    ]
    highs = [p for p in pivots if p["type"] == "high"]
    lows = [p for p in pivots if p["type"] == "low"]
    if len(highs) < 2 or len(lows) < 2:
        state.note = "أقل من قمّتين/قاعين"
        return state

    uptrend = highs[-1]["price"] > highs[-2]["price"] and lows[-1]["price"] > lows[-2]["price"]
    downtrend = highs[-1]["price"] < highs[-2]["price"] and lows[-1]["price"] < lows[-2]["price"]

    # أرجل متناوبة: نأخذ آخر 5 نقاط
    last5 = pivots[-5:]
    leg_types = [p["type"] for p in last5]
    # نمط دافعة صاعدة: high, low, high, low, high
    impulse_up = leg_types == ["high", "low", "high", "low", "high"]
    impulse_down = leg_types == ["low", "high", "low", "high", "low"]

    close = candles[-1]["close"]
    price_band = (close * 0.75, close * 1.35)  # لا نقبل هدف خارج نطاق معقول

    def _sane(target: Optional[float]) -> Optional[float]:
        if target is None or not price_band[0] <= target <= price_band[1]:
            return None
        return target

    if impulse_up:
        state.phase = "wave5"
        state.direction = "up"
        state.label = "الموجة 5 الصاعدة (إextension محتمل)"
        w1_start = last5[0]["price"]
        w1_end = last5[1]["price"]
        w3_start = last5[2]["price"]
        w3_end = last5[3]["price"]
        w5_target_a = w3_end + fib5a * (w3_start - last5[3]["price"] + 0)  # placeholder
        # حساب أدق: هدف الموجة 5 = نهاية الموجة 3 + (طول الموجة 3→4)×معامل
        wave3_len = abs(w3_end - w3_start)
        wave4_low = last5[3]["price"]
        target = w3_end + fib5a * (w3_end - wave4_low) if w3_end > wave4_low else w3_end + fib5a * wave3_len
        state.target = _sane(target)
        state.target_reason = f"موجة 5 = نهاية الموجة 3 ({w3_end:.2f}) + {fib5a}×(الموجة 3→4)"
        state.confidence = 0.45 if uptrend else 0.3
        state.note = "بنية 5 أرجل صاعدة — خطر تكرار الموجة 5"
    elif impulse_down:
        state.phase = "wave5"
        state.direction = "down"
        state.label = "الموجة 5 الهابطة"
        state.confidence = 0.4
        state.note = "بنية 5 أرجل هابطة"
    else:
        # تصحيح ABC أو غير واضح
        if len(pivots) >= 3:
            a_leg = abs(last5[-1]["price"] - last5[-2]["price"]) if len(last5) >= 2 else 0
            b_leg = abs(last5[-2]["price"] - last5[-3]["price"]) if len(last5) >= 3 else 0
            c_leg = abs(last5[-1]["price"] - last5[-3]["price"]) if len(last5) >= 3 else 0
            if b_leg and c_leg >= 0.6 * a_leg:
                state.phase = "corrective"
                state.direction = "down" if last5[-1]["type"] == "low" else "up"
                state.label = "موجة تصحيحية A-B-C"
                state.confidence = 0.35
                state.note = "الموجة C تحتاج ≥0.6 من طول الموجة A"
        if state.phase == "unclear":
            state.label = "بنية غير واضحة"
            state.note = "لم يتحقق نمط موجي موثوق"

    if state.phase == "unclear":
        state.confidence = 0.2 if uptrend or downtrend else 0.1
    if state.target is not None and not (price_band[0] <= state.target <= price_band[1]):
        state.target = None
        state.target_reason = ""
    return state
