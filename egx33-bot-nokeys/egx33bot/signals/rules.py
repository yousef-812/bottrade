"""قواعد الإشارة — شروط رقمية صريحة (دخول / إلغاء / خروج) لكل أداة.

كل قاعدة: مفتاح، مجموعة أداة، اتجاه، نص رقمي، واختبار منطقي.
المجموعة (group) هي ما يُحتسب كـ«أدوات متوافقة» — لا تُصدر إشارة إلا بتوافق
3 أدوات مختلفة على الأقل، مع اشتراط أداة بنية/نمط وأداة زخم/مذبذب.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

Features = Dict[str, Any]


@dataclass
class Rule:
    key: str
    group: str
    direction: str        # bull | bear
    label: str
    test: Callable[[Features], bool]
    weight: float = 1.0
    kind: str = "entry"   # entry | cancel | exit


def _f(feats: Features, key: str, default: Any = None) -> Any:
    return feats.get(key, default)


def _num(feats: Features, key: str, default: float = 0.0) -> float:
    v = feats.get(key)
    return float(v) if isinstance(v, (int, float)) else default


# --------------------------------------------------------------------------- #
# قواعد الدخول — صاعدة (شراء)
# --------------------------------------------------------------------------- #
ENTRY_RULES: List[Rule] = [
    # ---- الاتجاه ----
    Rule("trend_above_ma20", "trend", "bull",
         "الإغلاق > MA20 (الإغلاق {close:.2f} مقابل MA20 {ma20:.2f})",
         lambda f: bool(f.get("above_ma20")), 1.0),
    Rule("trend_ma20_rising", "trend", "bull",
         "MA20 صاعد (MA20 الآن > MA20 قبل 3 جلسات)",
         lambda f: bool(f.get("ma20_rising")), 0.8),
    Rule("trend_above_ma50", "trend", "bull",
         "الإغلاق > MA50",
         lambda f: bool(f.get("above_ma50")), 0.8),
    Rule("trend_ma20_over_ma50", "trend", "bull",
         "MA20 > MA50",
         lambda f: not bool(f.get("ma20_below_ma50")), 0.7),
    Rule("trend_above_ma200", "trend", "bull",
         "الإغلاق > MA200 (اتجاه طويل المدى صاعد)",
         lambda f: bool(f.get("above_ma200")), 0.6),

    # ---- البنية والدعوم ----
    Rule("structure_at_support", "structure", "bull",
         "السعر ملاصق لدعم (≤0.6×ATR من أقرب دعم)",
         lambda f: bool(f.get("at_support")), 1.2),
    Rule("structure_breakout20", "structure", "bull",
         "اختراق أعلى قمة من 20 جلسة",
         lambda f: bool(f.get("breakout_20")), 1.1),
    Rule("structure_not_broken", "structure", "bull",
         "لا كسر لأسفل لأدنى قاع من 20 جلسة",
         lambda f: not bool(f.get("breakdown_20")), 0.6),

    # ---- الأنماط ----
    Rule("pattern_bull", "pattern", "bull",
         "نمط شموع صاعد (قوة ≥ 0.45)",
         lambda f: _num(f, "bull_pattern_strength") >= 0.45, 1.2),

    # ---- المذبذب ----
    Rule("rsi_oversold_zone", "oscillator", "bull",
         "RSI14 ≤ 40 (منطقة تشبع بيعي/ضعف)",
         lambda f: (_num(f, "rsi", 100) <= 40), 1.0),
    Rule("rsi_recovering", "oscillator", "bull",
         "RSI14 يتحسّن (الآن {rsi:.1f} > السابق) مع RSI سابق ≤ 35",
         lambda f: bool(f.get("rsi_recovering")) and _num(f, "rsi", 100) <= 60, 1.0),
    Rule("rsi_buy_zone", "oscillator", "bull",
         "RSI14 بين 40 و 58 (منطقة شراء محايدة)",
         lambda f: bool(f.get("rsi_buy_zone")), 0.6),

    # ---- الزخم ----
    Rule("macd_positive", "momentum", "bull",
         "MACD histogram > 0",
         lambda f: bool(f.get("macd_positive")), 1.0),
    Rule("macd_cross_up", "momentum", "bull",
         "تقاطع MACD صاعد خلال 3 جلسات",
         lambda f: bool(f.get("macd_cross_up")), 1.0),

    # ---- الحجم ----
    Rule("volume_spike", "volume", "bull",
         "حجم التداول ≥ 1.5× متوسط 20 جلسة",
         lambda f: bool(f.get("vol_spike")), 1.0),
    Rule("obv_rising", "volume", "bull",
         "OBV صاعد (تراكم فعلي)",
         lambda f: bool(f.get("obv_rising")), 0.7),

    # ---- الموجة ----
    Rule("wave_up", "wave", "bull",
         "بنية موجية صاعدة (الموجة {elliott_phase})",
         lambda f: bool(f.get("elliott_up")), 0.8),

    # ---- التوقع ----
    Rule("forecast_p_up", "forecast", "bull",
         "احتمال صعود الشمعة القادمة ≥ 0.55",
         lambda f: (_num(f, "p_up", 0.5) >= 0.55), 0.9),
]

# --------------------------------------------------------------------------- #
# قواعد الدخول — هابطة (بيع/إغلاق)
# --------------------------------------------------------------------------- #
ENTRY_RULES_BEAR: List[Rule] = [
    Rule("trend_below_ma20", "trend", "bear",
         "الإغلاق < MA20",
         lambda f: not bool(f.get("above_ma20")), 1.0),
    Rule("trend_ma20_falling", "trend", "bear",
         "MA20 هابط",
         lambda f: not bool(f.get("ma20_rising")), 0.8),
    Rule("trend_below_ma50", "trend", "bear",
         "الإغلاق < MA50",
         lambda f: not bool(f.get("above_ma50")), 0.8),
    Rule("structure_at_resistance", "structure", "bear",
         "السعر ملاصق لمقاومة (≤0.6×ATR)",
         lambda f: bool(f.get("at_resistance")), 1.2),
    Rule("structure_breakdown20", "structure", "bear",
         "كسر أدنى قاع من 20 جلسة",
         lambda f: bool(f.get("breakdown_20")), 1.1),
    Rule("pattern_bear", "pattern", "bear",
         "نمط شموع هابط (قوة ≥ 0.45)",
         lambda f: _num(f, "bear_pattern_strength") >= 0.45, 1.2),
    Rule("rsi_overbought", "oscillator", "bear",
         "RSI14 ≥ 70 (تشبع شرائي)",
         lambda f: (_num(f, "rsi", 0) >= 70), 1.0),
    Rule("rsi_falling_from_high", "oscillator", "bear",
         "RSI14 ينخفض من منطقة مرتفعة",
         lambda f: (_num(f, "rsi", 50) < 55) and not bool(f.get("rsi_recovering")), 0.8),
    Rule("macd_negative", "momentum", "bear",
         "MACD histogram < 0",
         lambda f: bool(f.get("macd_negative")), 1.0),
    Rule("macd_cross_down", "momentum", "bear",
         "تقاطع MACD هابط خلال 3 جلسات",
         lambda f: bool(f.get("macd_cross_down")), 1.0),
    Rule("volume_spike_down", "volume", "bear",
         "حجم ≥ 1.5× متوسط مع شمعة هابطة",
         lambda f: bool(f.get("vol_spike")) and bool(f.get("bear_pattern")), 0.8),
    Rule("obv_falling", "volume", "bear",
         "OBV هابط (توزيع فعلي)",
         lambda f: bool(f.get("obv_falling")), 0.7),
    Rule("wave_down", "wave", "bear",
         "بنية موجية هابطة (الموجة {elliott_phase})",
         lambda f: bool(f.get("elliott_down")), 0.8),
    Rule("forecast_p_down", "forecast", "bear",
         "احتمال هبوط الشمعة القادمة ≤ 0.45",
         lambda f: (_num(f, "p_up", 0.5) <= 0.45), 0.9),
]

# --------------------------------------------------------------------------- #
# قواعد الإلغاء (تُبطل الإشارة قبل التنفيذ)
# --------------------------------------------------------------------------- #
CANCEL_RULES: List[Rule] = [
    Rule("cancel_ma20_break", "structure", "bull",
         "إلغاء: الإغلاق < MA20 بأكثر من 0.5×ATR",
         lambda f: (not bool(f.get("above_ma20"))
                    and (f.get("ma20") is not None)
                    and _num(f, "close") < _num(f, "ma20") - 0.5 * _num(f, "atr")),
         1.0),
    Rule("cancel_rsi_collapse", "oscillator", "bull",
         "إلغاء: RSI14 < 30 ومن دون أي تعافٍ (لم يتحسّن)",
         lambda f: (_num(f, "rsi", 50) < 30) and not bool(f.get("rsi_recovering")), 1.0),
    Rule("cancel_weak_volume", "volume", "bull",
         "إلغاء: حجم اليوم < 0.7× متوسط 20 جلسة",
         lambda f: bool(f.get("vol_weak")), 0.7),
    Rule("cancel_bear_pattern", "pattern", "bull",
         "إلغاء: ظهور نمط هابط (ابتلاع هابط/نجمة هبوط/غطاء داكن)",
         lambda f: _num(f, "bear_pattern_strength") >= 0.45, 1.0),
    Rule("cancel_support_break", "structure", "bull",
         "إلغاء: كسر أقرب دعم بأكثر من 1×ATR",
         lambda f: (f.get("nearest_support") is not None
                    and _num(f, "close") < _num(f, "nearest_support") - 1.0 * _num(f, "atr")),
         1.2),
    Rule("cancel_stop_hit", "risk", "bull",
         "إلغاء: الوصول لوقف الخسارة",
         lambda f: bool(f.get("stop_hit")), 1.5),
]

# --------------------------------------------------------------------------- #
# قواعد الخروج (بعد تنفيذ الإشارة)
# --------------------------------------------------------------------------- #
EXIT_RULES: List[Rule] = [
    Rule("exit_tp1", "target", "bull", "الوصول لهدف ١", lambda f: bool(f.get("tp1_hit")), 1.0),
    Rule("exit_tp2", "target", "bull", "الوصول لهدف ٢", lambda f: bool(f.get("tp2_hit")), 1.0),
    Rule("exit_stop", "risk", "bull", "ضرب وقف الخسارة", lambda f: bool(f.get("stop_hit")), 1.5),
    Rule("exit_rsi_overbought", "oscillator", "bull",
         "RSI14 ≥ 72 (تشبع شرائي)",
         lambda f: (_num(f, "rsi", 0) >= 72), 0.9),
    Rule("exit_ma20_break", "trend", "bull",
         "إغلاق < MA20 بعد 3 جلسات من الدخول",
         lambda f: bool(f.get("ma20_break_after_entry")), 0.8),
    Rule("exit_time_stop", "time", "bull",
         "مدة زمنية: 10 جلسات بدون تحقيق هدف ١",
         lambda f: bool(f.get("time_stop")), 0.7),
    Rule("exit_trend_flip", "wave", "bull",
         "انعكاس البنية الموجية إلى هبوط",
         lambda f: bool(f.get("elliott_down")), 0.8),
]


def evaluate(
    feats: Features,
    rules: List[Rule],
    learner: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """يقيّم القواعد ويرجّع القواعد المتحققة + الدرجة."""
    learner = learner or {}
    satisfied: List[Dict[str, Any]] = []
    groups: set[str] = set()
    score = 0.0
    total = 0.0
    for rule in rules:
        try:
            ok = bool(rule.test(feats))
        except Exception:
            ok = False
        w = rule.weight * float(learner.get(rule.key, 1.0))
        total += rule.weight
        if ok:
            score += w
            groups.add(rule.group)
            satisfied.append({
                "key": rule.key, "group": rule.group, "label": rule.label,
                "weight": round(w, 3), "base_weight": rule.weight,
            })
    ratio = (score / total) if total else 0.0
    return {
        "satisfied": satisfied,
        "groups": sorted(groups),
        "n_tools": len(groups),
        "score": round(ratio, 4),
        "raw_score": round(score, 3),
    }


def rules_for(direction: str) -> List[Rule]:
    return ENTRY_RULES if direction == "bull" else ENTRY_RULES_BEAR


def format_labels(rules: List[Dict[str, Any]], feats: Features) -> List[str]:
    """يعبّأ الأرقام داخل نصوص القواعد."""
    out = []
    for r in rules:
        text = r["label"]
        try:
            text = text.format(
                close=_num(feats, "close"), ma20=_num(feats, "ma20"),
                ma50=_num(feats, "ma50"), rsi=_num(feats, "rsi"),
                atr=_num(feats, "atr"), elliott_phase=feats.get("elliott_phase", "؟"),
            )
        except Exception:
            pass
        out.append(text)
    return out
