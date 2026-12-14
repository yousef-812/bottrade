"""التنبؤ بحركة الشمعة القادمة: تشابه تاريخي (analogs) + توافق المؤشرات.

الجزء (أ): بحث عن أقرب حالات مشابهة في تاريخ السهم نفسه.
الجزء (ب): درجة توافق من المؤشرات (اتجاه + RSI + MACD + حجم + نمط + مستويات).
الجزء (ج): الدمج بأوزان من الإعدادات → احتمال صعود الشمعة التالية + متوقع الحركة.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence

from . import indicators as ind


def _feature_vector(
    candles: Sequence[Dict[str, Any]],
    idx: int,
    atr_value: float,
    ma20: Optional[float],
    rsi_series: Sequence[Optional[float]],
    vol_ma: Sequence[Optional[float]],
    window: int = 10,
) -> Optional[List[float]]:
    """متجه سمات مطبَّع لشمعة عند الفهرس idx."""
    if idx - window < 1:
        return None
    closes = [c["close"] for c in candles]
    base = closes[idx - window]
    if not base:
        return None
    atr_v = atr_value if atr_value and atr_value > 0 else max(base * 0.02, 0.01)
    vec: List[float] = []
    # اتجاه 3 نوافذ
    for k in (3, 5, 10):
        prev = closes[idx - k]
        vec.append((closes[idx] - prev) / atr_v)
    # جسم آخر 3 شموع
    for k in (1, 2, 3):
        c = candles[idx - k + 1]
        vec.append((c["close"] - c["open"]) / atr_v)
    # موقع السعر من MA20
    m = ma20[idx] if idx < len(ma20) else None
    vec.append(((closes[idx] - m) / atr_v) if m else 0.0)
    # RSI
    r = rsi_series[idx] if idx < len(rsi_series) else None
    vec.append(((r - 50.0) / 50.0) if r is not None else 0.0)
    # حجم نسبي
    vm = vol_ma[idx] if idx < len(vol_ma) else None
    v = candles[idx].get("volume") or 0
    vec.append((v / vm - 1.0) if vm else 0.0)
    # مدى الشمعة
    c = candles[idx]
    vec.append(((c["high"] - c["low"]) / atr_v) - 1.0)
    return vec


def _dist(a: Sequence[float], b: Sequence[float]) -> float:
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))


def analog_forecast(
    candles: Sequence[Dict[str, Any]],
    atr_value: float,
    ma20: Sequence[Optional[float]],
    rsi_series: Sequence[Optional[float]],
    vol_ma: Sequence[Optional[float]],
    window: int = 10,
    k: int = 40,
    min_samples: int = 30,
) -> Dict[str, Any]:
    """أقرب k حالة تاريخية → احتمال أن الشمعة القادمة صاعدة ومتوسط العائد."""
    n = len(candles)
    base_idx = n - 1
    base_vec = _feature_vector(candles, base_idx, atr_value, ma20, rsi_series, vol_ma, window)
    if base_vec is None:
        return {"ok": False, "reason": "بيانات غير كافية", "p_up": None}

    scored: List[tuple[float, int]] = []
    for j in range(window + 1, n - 1):
        vec = _feature_vector(candles, j, atr_value, ma20, rsi_series, vol_ma, window)
        if vec is None:
            continue
        scored.append((_dist(base_vec, vec), j))
    scored.sort()
    if len(scored) < min_samples:
        return {"ok": False, "reason": f"حالات مشابهة قليلة ({len(scored)})", "p_up": None}

    top = scored[:k]
    ups = 0
    rets: List[float] = []
    for _, j in top:
        nxt = candles[j + 1]
        if nxt["close"] > nxt["open"]:
            ups += 1
        base = candles[j]["close"] or 1e-9
        rets.append((nxt["close"] - base) / base * 100.0)
    rets_sorted = sorted(rets)
    p_up = ups / len(top)
    avg_ret = sum(rets) / len(rets)
    median_ret = rets_sorted[len(rets_sorted) // 2]
    hit = sum(1 for r in rets if r > 0) / len(rets)
    return {
        "ok": True,
        "samples": len(scored),
        "used": len(top),
        "p_up": p_up,
        "avg_next_ret_pct": avg_ret,
        "median_next_ret_pct": median_ret,
        "hit_rate": hit,
        "best_matches": [
            {"date": candles[j]["date"], "distance": round(d, 3)} for d, j in top[:5]
        ],
    }


def indicator_score(
    candles: Sequence[Dict[str, Any]],
    inds: Dict[str, Sequence[Optional[float]]],
    patterns: Dict[str, List[Any]],
    close: float,
    atr_value: float,
) -> Dict[str, Any]:
    """درجة توافق المؤشرات من -1 (سلبي) إلى +1 (إيجابي)."""
    i = len(candles) - 1
    ma20 = inds["ma20"][i]
    ma50 = inds["ma50"][i]
    ma200 = inds["ma200"][i]
    rsi14 = inds["rsi14"][i]
    rsi_prev = inds["rsi14"][i - 1] if i >= 1 else None
    macd_hist = inds["macd_hist"][i]
    macd_hist_prev = inds["macd_hist"][i - 1] if i >= 1 else None
    vol = candles[i].get("volume") or 0
    vol_ma = inds["vol_ma"][i] or 0

    score = 0.0
    reasons: List[str] = []

    if ma20 is not None and close > ma20:
        score += 0.2
        reasons.append("السعر فوق MA20")
    if ma50 is not None and ma20 is not None and ma50 is not None and ma20 > ma50:
        score += 0.15
        reasons.append("MA20 فوق MA50")
    if ma200 is not None and close > ma200:
        score += 0.1
        reasons.append("السعر فوق MA200")
    if rsi14 is not None:
        if rsi14 < 35 and rsi_prev is not None and rsi14 > rsi_prev:
            score += 0.25
            reasons.append(f"RSI {rsi14:.1f} (<35) ويتحسّن")
        elif 45 <= rsi14 <= 60:
            score += 0.12
            reasons.append(f"RSI {rsi14:.1f} في النطاق المحايد الصاعد")
        elif rsi14 > 70:
            score -= 0.2
            reasons.append(f"RSI {rsi14:.1f} (>70) تشبع شرائي")
        elif rsi14 < 25:
            score += 0.1
            reasons.append(f"RSI {rsi14:.1f} (<25) تشبع بيعي عميق")
    if macd_hist is not None and macd_hist_prev is not None:
        if macd_hist > 0 and macd_hist > macd_hist_prev:
            score += 0.2
            reasons.append("MACD hist موجب ومتصاعد")
        elif macd_hist < 0 and macd_hist < macd_hist_prev:
            score -= 0.2
            reasons.append("MACD hist سالب ومتناقص")
    if vol_ma and vol > 1.5 * vol_ma:
        score += 0.15
        reasons.append(f"حجم {vol/vol_ma:.1f}× متوسط")
    elif vol_ma and vol < 0.7 * vol_ma:
        score -= 0.05
        reasons.append("حجم ضعيف")

    bull = patterns.get("bullish") or []
    bear = patterns.get("bearish") or []
    if bull:
        score += 0.2 * min(1.0, max(p.strength for p in bull))
        reasons.append(f"نمط صاعد: {bull[0].name_ar}")
    if bear:
        score -= 0.2 * min(1.0, max(p.strength for p in bear))
        reasons.append(f"نمط هابط: {bear[0].name_ar}")

    return {"score": max(-1.0, min(1.0, score)), "reasons": reasons}


def forecast(
    candles: Sequence[Dict[str, Any]],
    inds: Dict[str, Sequence[Optional[float]]],
    patterns: Dict[str, List[Any]],
    atr_value: float,
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    cfg = cfg or {}
    fc = cfg.get("forecast", {}) if isinstance(cfg, dict) else {}
    window = int(fc.get("analog_window", 10))
    k = int(fc.get("analog_k", 40))
    min_samples = int(fc.get("analog_min_samples", 30))
    w_analog = float(fc.get("blend_analog_weight", 0.6))
    w_ind = float(fc.get("blend_indicator_weight", 0.4))
    close = candles[-1]["close"]

    ana = analog_forecast(candles, atr_value, inds["ma20"], inds["rsi14"], inds["vol_ma"], window, k, min_samples)
    iscore = indicator_score(candles, inds, patterns, close, atr_value)
    ind_prob = 0.5 + 0.5 * iscore["score"]

    if ana.get("ok"):
        p_up = w_analog * ana["p_up"] + w_ind * ind_prob
        exp_ret = ana["avg_next_ret_pct"]
        basis = "hybrid"
    else:
        p_up = ind_prob
        exp_ret = iscore["score"] * (atr_value / max(close, 1e-9)) * 100.0 * 0.8
        basis = "indicators_only"

    return {
        "p_up": max(0.0, min(1.0, p_up)),
        "expected_move_pct": exp_ret,
        "expected_range_1atr": atr_value,
        "expected_range_2atr": atr_value * 2,
        "basis": basis,
        "analog": ana,
        "indicator": iscore,
    }
