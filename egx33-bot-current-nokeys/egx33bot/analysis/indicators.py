"""مؤشرات فنية محسوبة بقوائم بايثون صرفة (سهلة التطابق 1:1 مع نسخة JavaScript)."""

from __future__ import annotations

import math
from typing import Dict, List, Optional, Sequence, Tuple

Num = Optional[float]


def sma(values: Sequence[Num], period: int) -> List[Num]:
    out: List[Num] = [None] * len(values)
    if period <= 0:
        return out
    total = 0.0
    for i, v in enumerate(values):
        if v is None:
            total = 0.0
            continue
        total += v
        if i >= period:
            old = values[i - period]
            if old is not None:
                total -= old
        if i >= period - 1:
            out[i] = total / period
    return out


def ema(values: Sequence[Num], period: int) -> List[Num]:
    """EMA مع تهيئة عند أول `period` قيمة متاحة (مهم لسلاسل MACD المتderivative)."""
    out: List[Num] = [None] * len(values)
    if not values or period <= 0:
        return out
    k = 2.0 / (period + 1)
    prev: Num = None
    seed: List[float] = []
    for i, v in enumerate(values):
        if v is None:
            continue
        if prev is None:
            seed.append(v)
            if len(seed) == period:
                prev = sum(seed) / period
                out[i] = prev
            continue
        prev = v * k + prev * (1 - k)
        out[i] = prev
    return out


def wilder_rma(values: Sequence[Num], period: int) -> List[Num]:
    out: List[Num] = [None] * len(values)
    if not values:
        return out
    prev: Num = None
    seed: List[float] = []
    for i, v in enumerate(values):
        if v is None:
            continue
        if prev is None:
            seed.append(v)
            if len(seed) == period:
                prev = sum(seed) / period
                out[i] = prev
            continue
        prev = (prev * (period - 1) + v) / period
        out[i] = prev
    return out


def rsi(closes: Sequence[Num], period: int = 14) -> List[Num]:
    out: List[Num] = [None] * len(closes)
    if len(closes) <= period:
        return out
    gains: List[Num] = [None] * len(closes)
    losses: List[Num] = [None] * len(closes)
    for i in range(1, len(closes)):
        c0, c1 = closes[i - 1], closes[i]
        if c0 is None or c1 is None:
            continue
        diff = c1 - c0
        gains[i] = max(diff, 0.0)
        losses[i] = max(-diff, 0.0)
    ag = wilder_rma(gains, period)
    al = wilder_rma(losses, period)
    for i in range(len(closes)):
        if ag[i] is None or al[i] is None:
            continue
        if al[i] == 0:
            out[i] = 100.0
        else:
            rs = ag[i] / al[i]
            out[i] = 100.0 - (100.0 / (1.0 + rs))
    return out


def macd(
    closes: Sequence[Num], fast: int = 12, slow: int = 26, signal: int = 9
) -> Tuple[List[Num], List[Num], List[Num]]:
    ef = ema(closes, fast)
    es = ema(closes, slow)
    line: List[Num] = [
        (ef[i] - es[i]) if (ef[i] is not None and es[i] is not None) else None
        for i in range(len(closes))
    ]
    sig = ema(line, signal)
    hist: List[Num] = [
        (line[i] - sig[i]) if (line[i] is not None and sig[i] is not None) else None
        for i in range(len(closes))
    ]
    return line, sig, hist


def true_range(highs: Sequence[Num], lows: Sequence[Num], closes: Sequence[Num]) -> List[Num]:
    out: List[Num] = [None] * len(closes)
    for i in range(len(closes)):
        if i == 0 or closes[i] is None or highs[i] is None or lows[i] is None:
            continue
        pc = closes[i - 1]
        if pc is None:
            continue
        out[i] = max(
            highs[i] - lows[i],
            abs(highs[i] - pc),
            abs(lows[i] - pc),
        )
    return out


def atr(
    highs: Sequence[Num], lows: Sequence[Num], closes: Sequence[Num], period: int = 14
) -> List[Num]:
    return wilder_rma(true_range(highs, lows, closes), period)


def stdev(values: Sequence[float], period: int) -> List[Num]:
    out: List[Num] = [None] * len(values)
    for i in range(period - 1, len(values)):
        window = values[i - period + 1: i + 1]
        mean = sum(window) / period
        var = sum((x - mean) ** 2 for x in window) / period
        out[i] = math.sqrt(var)
    return out


def bollinger(
    closes: Sequence[Num], period: int = 20, mult: float = 2.0
) -> Tuple[List[Num], List[Num], List[Num], List[Num]]:
    mid = sma(closes, period)
    sd = stdev([c if c is not None else 0.0 for c in closes], period)
    upper: List[Num] = []
    lower: List[Num] = []
    width: List[Num] = []
    for i in range(len(closes)):
        if mid[i] is None or sd[i] is None or closes[i] is None:
            upper.append(None)
            lower.append(None)
            width.append(None)
            continue
        upper.append(mid[i] + mult * sd[i])
        lower.append(mid[i] - mult * sd[i])
        width.append(((upper[-1] - lower[-1]) / mid[i] * 100.0) if mid[i] else None)
    return mid, upper, lower, width


def obv(closes: Sequence[Num], volumes: Sequence[Num]) -> List[float]:
    out: List[float] = []
    total = 0.0
    for i in range(len(closes)):
        if i == 0 or closes[i] is None or closes[i - 1] is None or volumes[i] is None:
            out.append(total)
            continue
        if closes[i] > closes[i - 1]:
            total += volumes[i]
        elif closes[i] < closes[i - 1]:
            total -= volumes[i]
        out.append(total)
    return out


def adx(
    highs: Sequence[Num], lows: Sequence[Num], closes: Sequence[Num], period: int = 14
) -> List[Num]:
    """ADX تقريبي (لا يحتاج confirmation bar منفصل)."""
    n = len(closes)
    tr = true_range(highs, lows, closes)
    plus_dm: List[Num] = [None] * n
    minus_dm: List[Num] = [None] * n
    for i in range(1, n):
        if None in (highs[i], lows[i], highs[i - 1], lows[i - 1]):
            continue
        up = highs[i] - highs[i - 1]
        down = lows[i - 1] - lows[i]
        plus_dm[i] = up if (up > down and up > 0) else 0.0
        minus_dm[i] = down if (down > up and down > 0) else 0.0
    atr_ = wilder_rma(tr, period)
    pdm = wilder_rma(plus_dm, period)
    mdm = wilder_rma(minus_dm, period)
    dx: List[Num] = [None] * n
    for i in range(n):
        if atr_[i] in (None, 0) or pdm[i] is None or mdm[i] is None:
            continue
        pdi = 100.0 * pdm[i] / atr_[i]
        mdi = 100.0 * mdm[i] / atr_[i]
        s = pdi + mdi
        dx[i] = 0.0 if s == 0 else 100.0 * abs(pdi - mdi) / s
    return wilder_rma(dx, period)


def slope_pct(values: Sequence[Num], period: int) -> Optional[float]:
    """ميل خط الانحدار على آخر period قيمة (نسبة مئوية لكل شمعة)."""
    window = [v for v in values[-period:] if v is not None]
    if len(window) < max(3, period // 2):
        return None
    x = list(range(len(window)))
    y = window
    n = len(x)
    mean_x = sum(x) / n
    mean_y = sum(y) / n
    num = sum((xi - mean_x) * (yi - mean_y) for xi, yi in zip(x, y))
    den = sum((xi - mean_x) ** 2 for xi in x)
    if den == 0 or mean_y == 0:
        return None
    return (num / den) / mean_y * 100.0


def highest(values: Sequence[Num], period: int) -> Optional[float]:
    window = [v for v in values[-period:] if v is not None]
    return max(window) if window else None


def lowest(values: Sequence[Num], period: int) -> Optional[float]:
    window = [v for v in values[-period:] if v is not None]
    return min(window) if window else None


def last(values: Sequence[Num], offset: int = 0) -> Optional[float]:
    """آخر قيمة غير None (مع إزاحة للخلف)."""
    seen = 0
    for v in reversed(values):
        if v is None:
            continue
        if seen == offset:
            return v
        seen += 1
    return None


def crossed_above(a: Sequence[Num], b: Sequence[Num], lookback: int = 3) -> bool:
    """هل تقاطع a فوق b خلال آخر lookback شمعة؟"""
    n = min(len(a), len(b))
    for i in range(n - 1, max(n - 1 - lookback, 0) - 1, -1):
        if a[i] is None or b[i] is None or a[i - 1] is None or b[i - 1] is None:
            continue
        if a[i - 1] <= b[i - 1] and a[i] > b[i]:
            return True
    return False


def crossed_below(a: Sequence[Num], b: Sequence[Num], lookback: int = 3) -> bool:
    n = min(len(a), len(b))
    for i in range(n - 1, max(n - 1 - lookback, 0) - 1, -1):
        if a[i] is None or b[i] is None or a[i - 1] is None or b[i - 1] is None:
            continue
        if a[i - 1] >= b[i - 1] and a[i] < b[i]:
            return True
    return False


def compute_all(
    opens: Sequence[Num],
    highs: Sequence[Num],
    lows: Sequence[Num],
    closes: Sequence[Num],
    volumes: Sequence[Num],
    cfg: Dict[str, float],
) -> Dict[str, List[Num]]:
    """يحسب كل المؤشرات مرة واحدة."""
    ind = cfg.get("indicators", {}) if isinstance(cfg, dict) else {}
    rsi_p = int(ind.get("rsi_period", 14))
    macd_f = int(ind.get("macd_fast", 12))
    macd_s = int(ind.get("macd_slow", 26))
    macd_sig = int(ind.get("macd_signal", 9))
    atr_p = int(ind.get("atr_period", 14))
    bb_p = int(ind.get("bb_period", 20))
    bb_k = float(ind.get("bb_std", 2.0))
    vol_ma = int(ind.get("volume_ma", 20))

    bb_mid, bb_up, bb_lo, bb_w = bollinger(closes, bb_p, bb_k)
    macd_line, macd_sig_line, macd_hist = macd(closes, macd_f, macd_s, macd_sig)
    return {
        "ma5": sma(closes, 5),
        "ma10": sma(closes, 10),
        "ma20": sma(closes, 20),
        "ma50": sma(closes, 50),
        "ma200": sma(closes, 200),
        "ema20": ema(closes, 20),
        "ema50": ema(closes, 50),
        "rsi14": rsi(closes, rsi_p),
        "macd": macd_line,
        "macd_signal": macd_sig_line,
        "macd_hist": macd_hist,
        "atr": atr(highs, lows, closes, atr_p),
        "bb_mid": bb_mid,
        "bb_upper": bb_up,
        "bb_lower": bb_lo,
        "bb_width": bb_w,
        "vol_ma": sma(volumes, vol_ma),
        "obv": obv(closes, volumes),
        "adx": adx(highs, lows, closes, atr_p),
    }
