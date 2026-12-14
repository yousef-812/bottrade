"""أنماط الشموع اليابانية — تعريفات رقمية صريحة (لا وصف عام).

كل نمط له شروط رقمية قابلة للاختبار، و«قوة» (0..1) مشتقة من النسب،
وموضع بالتخطيط الزمني (الشمعة الأخيرة أو الثلاث الأخيرة).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence


@dataclass
class Pattern:
    key: str
    name_ar: str
    direction: str          # bull | bear
    strength: float         # 0..1
    group: str = "candlestick"
    note: str = ""
    metrics: Dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "key": self.key,
            "name_ar": self.name_ar,
            "direction": self.direction,
            "strength": round(self.strength, 3),
            "group": self.group,
            "note": self.note,
            "metrics": {k: round(v, 4) for k, v in self.metrics.items()},
        }


def _candle_metrics(c: Dict[str, float]) -> Dict[str, float]:
    o, h, l, cl = c["open"], c["high"], c["low"], c["close"]
    rng = max(h - l, 1e-9)
    body = abs(cl - o)
    upper = h - max(o, cl)
    lower = min(o, cl) - l
    return {
        "body": body,
        "range": rng,
        "upper": upper,
        "lower": lower,
        "body_ratio": body / rng,
        "upper_ratio": upper / rng,
        "lower_ratio": lower / rng,
        "bull": 1.0 if cl > o else 0.0,
        "bear": 1.0 if cl < o else 0.0,
        "close_pos": (cl - l) / rng,
    }


def detect(
    candles: Sequence[Dict[str, float]],
    atr_value: Optional[float] = None,
    ma20_value: Optional[float] = None,
    avg_body: Optional[float] = None,
) -> Dict[str, List[Pattern]]:
    """يكتشف الأنماط على آخر 3 شموع."""
    out: Dict[str, List[Pattern]] = {"bullish": [], "bearish": []}
    if len(candles) < 3:
        return out
    c1 = candles[-1]
    c2 = candles[-2]
    c3 = candles[-3]
    m1, m2, m3 = _candle_metrics(c1), _candle_metrics(c2), _candle_metrics(c3)
    atr_v = atr_value or max(m1["range"], 1e-6)
    bodies = [_candle_metrics(c)["body"] for c in candles[-20:]] or [m1["body"]]
    ab = avg_body or (sum(bodies) / len(bodies))
    ab = ab if ab > 0 else 1e-6
    close = c1["close"]
    in_downtrend = ma20_value is not None and close < ma20_value
    in_uptrend = ma20_value is not None and close > ma20_value

    def add(p: Pattern) -> None:
        out["bullish" if p.direction == "bull" else "bearish"].append(p)

    # ---------------- انعكاسية صاعدة ----------------
    if m1["lower"] >= 2 * m1["body"] and m1["upper"] <= 0.5 * m1["body"] and m1["body_ratio"] >= 0.05 \
            and m1["close_pos"] >= 0.6 and in_downtrend:
        add(Pattern("hammer", "مطرقة", "bull", min(1.0, 0.45 + m1["lower_ratio"] * 0.9),
                    note="ظل سفلي ≥ 2× الجسم في اتجاه هابط",
                    metrics={"lower_ratio": m1["lower_ratio"], "body_ratio": m1["body_ratio"]}))

    if m1["upper"] >= 2 * m1["body"] and m1["lower"] <= 0.5 * m1["body"] and m1["body_ratio"] >= 0.05 \
            and m1["close_pos"] <= 0.4 and in_downtrend:
        add(Pattern("inverted_hammer", "مطرقة مقلوبة", "bull", min(1.0, 0.40 + m1["upper_ratio"] * 0.9),
                    note="ظل علوي ≥ 2× الجسم في اتجاه هابط",
                    metrics={"upper_ratio": m1["upper_ratio"]}))

    if m2["bear"] and m1["bull"] and m1["body"] > m2["body"] * 1.05 \
            and c1["open"] <= c2["close"] and c1["close"] >= c2["open"]:
        add(Pattern("bullish_engulfing", "ابتلاع صاعد", "bull",
                    min(1.0, 0.5 + (m1["body"] / max(m2["body"], 1e-9) - 1) * 0.4),
                    note="شمعة صاعدة تبتلع جسم الشمعة الهابطة السابقة",
                    metrics={"ratio": m1["body"] / max(m2["body"], 1e-9)}))

    if m2["bear"] and m2["body"] >= 1.2 * ab and m1["bull"] and c1["open"] < c2["close"] \
            and c1["close"] > c2["open"] and c1["close"] >= (c2["open"] + c2["close"]) / 2:
        add(Pattern("piercing_line", "خط الاختراق", "bull", min(1.0, 0.45 + m2["body"] / ab * 0.2),
                    note="اختراق نصف جسم الشمعة الهابطة السابقة"))

    if m3["bear"] and m3["body"] >= 1.2 * ab and m2["body_ratio"] <= 0.45 and m2["body"] <= 0.6 * m3["body"] \
            and m1["bull"] and c1["close"] > (c3["open"] + c3["close"]) / 2:
        add(Pattern("morning_star", "نجمة الصباح", "bull", min(1.0, 0.55 + m1["body"] / max(m3["body"], 1e-9) * 0.25),
                    note="قاع ثلاثي + إغلاق فوق منتصف الشمعة الأولى"))

    if (len(candles) >= 3 and m1["bull"] and m2["bull"] and m3["bull"]
            and c1["close"] > c2["close"] > c3["close"]
            and c1["open"] >= c2["open"] and c2["open"] >= c3["open"]):
        add(Pattern("three_white_soldiers", "ثلاثة جنود بيض", "bull", 0.7,
                    note="ثلاث شموع صاعدة متتالية"))

    if m2["bear"] and m2["body"] >= 1.2 * ab and m1["bull"] and m1["body"] <= 0.5 * m2["body"] \
            and c1["open"] > c2["close"] and c1["close"] < c2["open"]:
        add(Pattern("bullish_harami", "هارامي صاعد", "bull", 0.55,
                    note="شمعة صغيرة داخل جسم شمعة هابطة"))

    if abs(c1["low"] - c2["low"]) <= 0.15 * atr_v and m1["bull"] and m2["bear"]:
        add(Pattern("tweezer_bottom", "قاع الملقط", "bull", 0.5,
                    note="قاعان متساويان (±0.15 ATR) مع شمعة صاعدة"))

    if m1["body_ratio"] <= 0.1 and m1["lower"] >= 2.5 * ab and m1["upper"] <= ab:
        add(Pattern("dragonfly_doji", "دوجي العنكبوت", "bull", 0.5,
                    note="جسم شبه معدوم + ظل سفلي طويل"))

    # ---------------- انعكاسية هابطة ----------------
    if m1["upper"] >= 2 * m1["body"] and m1["lower"] <= 0.5 * m1["body"] and m1["body_ratio"] >= 0.05 \
            and m1["close_pos"] <= 0.4 and in_uptrend:
        add(Pattern("shooting_star", "نجمة الهبوط", "bear", min(1.0, 0.45 + m1["upper_ratio"] * 0.9),
                    note="ظل علوي ≥ 2× الجسم في اتجاه صاعد",
                    metrics={"upper_ratio": m1["upper_ratio"]}))

    if m1["lower"] >= 2 * m1["body"] and m1["upper"] <= 0.5 * m1["body"] and in_uptrend:
        add(Pattern("hanging_man", "الرجل المعلّق", "bear", 0.45,
                    note="شكل مطرقة داخل اتجاه صاعد"))

    if m2["bull"] and m1["bear"] and m1["body"] > m2["body"] * 1.05 \
            and c1["open"] >= c2["close"] and c1["close"] <= c2["open"]:
        add(Pattern("bearish_engulfing", "ابتلاع هابط", "bear",
                    min(1.0, 0.5 + (m1["body"] / max(m2["body"], 1e-9) - 1) * 0.4),
                    note="شمعة هابطة تبتلع جسم الشمعة الصاعدة السابقة",
                    metrics={"ratio": m1["body"] / max(m2["body"], 1e-9)}))

    if m2["bull"] and m2["body"] >= 1.2 * ab and m1["bear"] and c1["open"] > c2["close"] \
            and c1["close"] < c2["open"] and c1["close"] <= (c2["open"] + c2["close"]) / 2:
        add(Pattern("dark_cloud_cover", "الغطاء الداكن", "bear", 0.6,
                    note="اختراق نصف جسم الشمعة الصاعدة السابقة"))

    if m3["bull"] and m3["body"] >= 1.2 * ab and m2["body_ratio"] <= 0.45 and m2["body"] <= 0.6 * m3["body"] \
            and m1["bear"] and c1["close"] < (c3["open"] + c3["close"]) / 2:
        add(Pattern("evening_star", "نجمة المساء", "bear", 0.65,
                    note="قمّة ثلاثية + إغلاق تحت منتصف الشمعة الأولى"))

    if m1["bear"] and m2["bear"] and m3["bear"] and c1["close"] < c2["close"] < c3["close"]:
        add(Pattern("three_black_crows", "ثلاثة غربان سوداء", "bear", 0.7,
                    note="ثلاث شموع هابطة متتالية"))

    if m2["bull"] and m2["body"] >= 1.2 * ab and m1["bear"] and m1["body"] <= 0.5 * m2["body"] \
            and c1["open"] < c2["close"] and c1["close"] > c2["open"]:
        add(Pattern("bearish_harami", "هارامي هابط", "bear", 0.55,
                    note="شمعة صغيرة داخل جسم شمعة صاعدة"))

    if abs(c1["high"] - c2["high"]) <= 0.15 * atr_v and m1["bear"] and m2["bull"]:
        add(Pattern("tweezer_top", "قمة الملقط", "bear", 0.5,
                    note="قمّتان متساويتان (±0.15 ATR) مع شمعة هابطة"))

    if m1["body_ratio"] <= 0.1 and m1["upper"] >= 2.5 * ab and m1["lower"] <= ab:
        add(Pattern("gravestone_doji", "دوجي القبر", "bear", 0.5,
                    note="جسم شبه معدوم + ظل علوي طويل"))

    # Continuation
    if m1["bull"] and m1["body_ratio"] >= 0.6 and m1["upper"] <= 0.2 * m1["range"] and in_uptrend:
        add(Pattern("bullish_marubozu", "ماروبوزو صاعد", "bull", 0.45,
                    note="جسم كبير بلا ظل علوي داخل اتجاه صاعد", group="continuation"))
    if m1["bear"] and m1["body_ratio"] >= 0.6 and m1["upper"] <= 0.2 * m1["range"] and in_downtrend:
        add(Pattern("bearish_marubozu", "ماروبوزو هابط", "bear", 0.45,
                    note="جسم كبير بلا ظل علوي داخل اتجاه هابط", group="continuation"))

    for key in out:
        out[key].sort(key=lambda p: -p.strength)
    return out
