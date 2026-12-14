"""الدعوم والمقاومات وخطوط الاتجاه — كلها محسوبة من الشموع التاريخية."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence


@dataclass
class Level:
    price: float
    touches: int = 1
    kind: str = "pivot"       # pivot | trendline | round
    strength: float = 0.0
    last_touch: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "price": round(self.price, 4),
            "touches": self.touches,
            "kind": self.kind,
            "strength": round(self.strength, 3),
            "last_touch": self.last_touch,
        }


def find_pivots(candles: Sequence[Dict[str, Any]], lookback: int = 2) -> Dict[str, List[Dict[str, Any]]]:
    """قمم وقيعان محلية (fractals) بهامش lookback شمعة لكل جهة."""
    highs: List[Dict[str, Any]] = []
    lows: List[Dict[str, Any]] = []
    n = len(candles)
    for i in range(lookback, n - lookback):
        h = candles[i]["high"]
        l = candles[i]["low"]
        window_h = [candles[j]["high"] for j in range(i - lookback, i + lookback + 1)]
        window_l = [candles[j]["low"] for j in range(i - lookback, i + lookback + 1)]
        if h == max(window_h) and window_h.count(h) == 1:
            highs.append({"i": i, "date": candles[i]["date"], "price": h})
        if l == min(window_l) and window_l.count(l) == 1:
            lows.append({"i": i, "date": candles[i]["date"], "price": l})
    return {"highs": highs, "lows": lows}


def cluster_levels(
    pivots: Sequence[Dict[str, Any]],
    atr_value: float,
    price: float,
    max_distance_atr: float = 1.5,
    max_levels: int = 8,
) -> List[Level]:
    """يجمع القمم/القيعان القريبة في مستويات، مرجّحة بعدد اللمسات وحداثتها."""
    if not pivots:
        return []
    tol = max(atr_value * 0.5, price * 0.002)
    clusters: List[Dict[str, Any]] = []
    for p in sorted(pivots, key=lambda x: x["price"]):
        placed = False
        for cl in clusters:
            if abs(cl["price"] - p["price"]) <= tol:
                cl["touches"] += 1
                cl["price"] = (cl["price"] * (cl["touches"] - 1) + p["price"]) / cl["touches"]
                cl["last_touch"] = max(cl["last_touch"], p["date"])
                placed = True
                break
        if not placed:
            clusters.append({"price": p["price"], "touches": 1, "last_touch": p["date"]})
    out: List[Level] = []
    for cl in clusters:
        dist = abs(cl["price"] - price)
        if dist > atr_value * max_distance_atr:
            continue
        prox = max(0.0, 1.0 - dist / (atr_value * max_distance_atr))
        strength = min(1.0, 0.35 * cl["touches"] + 0.35 * prox)
        out.append(Level(price=cl["price"], touches=cl["touches"], kind="pivot",
                         strength=strength, last_touch=cl["last_touch"]))
    out.sort(key=lambda x: -x.strength)
    return out[:max_levels]


def linear_trendline(
    pivots: Sequence[Dict[str, Any]],
    candles: Sequence[Dict[str, Any]],
    kind: str,
    min_touches: int = 3,
    window: int = 60,
) -> Optional[Level]:
    """خط اتجاه من انحدار خطي على آخر القمم/القيعان (يتطلب ≥3 نقاط)."""
    pts = [p for p in pivots if p["i"] >= len(candles) - window]
    if len(pts) < min_touches:
        return None
    xs = [float(p["i"]) for p in pts]
    ys = [float(p["price"]) for p in pts]
    n = len(xs)
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    den = sum((x - mean_x) ** 2 for x in xs)
    if den == 0:
        return None
    slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / den
    intercept = mean_y - slope * mean_x
    last_i = len(candles) - 1
    value = slope * last_i + intercept
    # عدد اللمسات: كم نقطة من النقاط تقترب من الخط
    touches = sum(1 for x, y in zip(xs, ys) if abs(slope * x + intercept - y) <= max(y * 0.01, 1e-6))
    if touches < min_touches:
        return None
    return Level(price=value, touches=touches, kind="trendline",
                 strength=min(1.0, 0.3 + 0.12 * touches), last_touch=pts[-1]["date"])


def round_numbers(price: float) -> List[float]:
    """أرقام rounded القريبة (0.5 / 1 / 2 / 5 / 10 / 25 / 50 حسب السعر)."""
    steps = [0.5, 1, 2, 5, 10, 25, 50, 100]
    step = next((s for s in steps if price / s >= 4), 100)
    base = round(price / step) * step
    out = []
    for k in range(-2, 3):
        val = base + k * step
        if val > 0:
            out.append(round(val, 4))
    return out


def compute_levels(
    candles: Sequence[Dict[str, Any]],
    atr_value: float,
    price: float,
    pivot_lookback: int = 2,
    sr_cluster_atr_mult: float = 0.5,
    trendline_min_touches: int = 3,
    trendline_window: int = 60,
    min_touches: int = 2,
) -> Dict[str, Any]:
    """حزمة كاملة: مستويات، خطوط اتجاه، أقرب دعم/مقاومة."""
    piv = find_pivots(candles, pivot_lookback)
    all_pivots = list(piv["highs"]) + list(piv["lows"])
    levels = cluster_levels(all_pivots, atr_value * sr_cluster_atr_mult / 0.5, price)

    # ترشيح: المستوى المُجمّع يحتاج touch_count >= min_touches أو قوة كافية
    strong = [lv for lv in levels if lv.touches >= min_touches] or levels[:3]

    tl_support = linear_trendline(piv["lows"], candles, "support", trendline_min_touches, trendline_window)
    tl_resist = linear_trendline(piv["highs"], candles, "resistance", trendline_min_touches, trendline_window)
    if tl_support:
        strong.append(tl_support)
    if tl_resist:
        strong.append(tl_resist)

    for r in round_numbers(price):
        strong.append(Level(price=r, touches=1, kind="round", strength=0.2))

    supports = sorted([lv for lv in strong if lv.price < price], key=lambda x: -x.price)
    resistances = sorted([lv for lv in strong if lv.price > price], key=lambda x: x.price)

    def best(items: Sequence[Level]) -> Optional[Level]:
        if not items:
            return None
        # الأقرب مع وزن القوة
        return max(items, key=lambda x: (x.strength - 0.02 * abs(x.price - price) / max(atr_value, 1e-9)))

    return {
        "supports": [lv.to_dict() for lv in supports[:6]],
        "resistances": [lv.to_dict() for lv in resistances[:6]],
        "nearest_support": best(supports).to_dict() if supports else None,
        "nearest_resistance": best(resistances).to_dict() if resistances else None,
        "trendline_support": tl_support.to_dict() if tl_support else None,
        "trendline_resistance": tl_resist.to_dict() if tl_resist else None,
        "pivot_highs": piv["highs"][-8:],
        "pivot_lows": piv["lows"][-8:],
    }


def level_prices(levels: Sequence[Dict[str, Any]], limit: int = 3) -> List[float]:
    return [lv["price"] for lv in list(levels)[:limit]]
