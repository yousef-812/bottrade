"""محرك التحليل: شموع + مؤشرات + مستويات + موجة إليوت + سيولة + تنبؤ."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from . import elliott as elliott_mod
from . import forecast as forecast_mod
from . import indicators as ind
from . import levels as levels_mod
from . import liquidity as liquidity_mod
from . import patterns as patterns_mod


@dataclass
class Analysis:
    ticker: str
    name_ar: str
    date: str
    close: float
    bars: int
    ind: Dict[str, Optional[float]] = field(default_factory=dict)
    ind_series: Dict[str, List[Optional[float]]] = field(default_factory=dict)
    patterns: Dict[str, List[Any]] = field(default_factory=dict)
    levels: Dict[str, Any] = field(default_factory=dict)
    elliott: Dict[str, Any] = field(default_factory=dict)
    liquidity: Dict[str, Any] = field(default_factory=dict)
    forecast: Dict[str, Any] = field(default_factory=dict)
    features: Dict[str, Any] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ticker": self.ticker,
            "name_ar": self.name_ar,
            "date": self.date,
            "close": self.close,
            "bars": self.bars,
            "ind": {k: (round(v, 4) if isinstance(v, (int, float)) else v) for k, v in self.ind.items()},
            "patterns": {k: [p.to_dict() for p in v] for k, v in self.patterns.items()},
            "levels": self.levels,
            "elliott": self.elliott,
            "liquidity": self.liquidity,
            "forecast": self.forecast,
            "features": self.features,
            "warnings": self.warnings,
        }


def _last(series: Sequence[Optional[float]], offset: int = 0) -> Optional[float]:
    return ind.last(series, offset)


def analyze(
    candles: Sequence[Dict[str, Any]],
    ticker: str = "",
    name_ar: str = "",
    cfg: Optional[Dict[str, Any]] = None,
    market_cap: Optional[float] = None,
) -> Analysis:
    """يحلل سلسلة شموع يومية ويعيد كائن Analysis كامل."""
    cfg = cfg or {}
    warnings: List[str] = []
    if len(candles) < 60:
        warnings.append("أقل من 60 شمعة — بعض المؤشرات غير مكتملة")

    opens = [c.get("open") for c in candles]
    highs = [c.get("high") for c in candles]
    lows = [c.get("low") for c in candles]
    closes = [c.get("close") for c in candles]
    volumes = [c.get("volume") for c in candles]

    inds = ind.compute_all(opens, highs, lows, closes, volumes, cfg)
    i = len(candles) - 1
    close = closes[i] or 0.0
    atr_v = _last(inds["atr"]) or (close * 0.02)

    ma20 = _last(inds["ma20"])
    ma50 = _last(inds["ma50"])
    ma200 = _last(inds["ma200"])
    rsi14 = _last(inds["rsi14"])
    macd_h = _last(inds["macd_hist"])
    vol_ma = _last(inds["vol_ma"])
    adx_v = _last(inds["adx"])
    bb_up = _last(inds["bb_upper"])
    bb_lo = _last(inds["bb_lower"])

    pats = patterns_mod.detect(candles, atr_v, ma20)

    struct_cfg = cfg.get("structure", {}) if isinstance(cfg, dict) else {}
    lv = levels_mod.compute_levels(
        candles,
        atr_v,
        close,
        pivot_lookback=int(struct_cfg.get("pivot_lookback", 2)),
        sr_cluster_atr_mult=float(struct_cfg.get("sr_cluster_atr_mult", 0.5)),
        trendline_min_touches=int(struct_cfg.get("trendline_min_touches", 3)),
        trendline_window=int(struct_cfg.get("trendline_window", 60)),
        min_touches=int(struct_cfg.get("sr_min_touches", 2)),
    )

    elli = elliott_mod.classify(candles, atr_v, cfg.get("elliott", {}))

    liq = liquidity_mod.compute(candles, market_cap, cfg)

    fc = forecast_mod.forecast(candles, inds, pats, atr_v, cfg)

    # ------------------------- السمات (Features) ------------------------- #
    feats: Dict[str, Any] = {}
    feats["close"] = close
    feats["atr"] = atr_v
    feats["atr_pct"] = (atr_v / close * 100.0) if close else 0.0
    feats["above_ma20"] = bool(ma20 is not None and close > ma20)
    feats["above_ma50"] = bool(ma50 is not None and close > ma50)
    feats["above_ma200"] = bool(ma200 is not None and close > ma200)
    ma20_series = inds["ma20"]
    feats["ma20_rising"] = bool(
        len(ma20_series) > 4 and ma20_series[-1] is not None and ma20_series[-4] is not None
        and ma20_series[-1] > ma20_series[-4]
    )
    feats["ma50_rising"] = bool(
        len(inds["ma50"]) > 4 and inds["ma50"][-1] is not None and inds["ma50"][-4] is not None
        and inds["ma50"][-1] > inds["ma50"][-4]
    )
    feats["ma20_below_ma50"] = bool(ma20 is not None and ma50 is not None and ma20 < ma50)
    feats["ma50_below_ma200"] = bool(ma50 is not None and ma200 is not None and ma50 < ma200)

    feats["rsi"] = rsi14
    feats["rsi_oversold"] = bool(rsi14 is not None and rsi14 < 30)
    feats["rsi_oversold_deep"] = bool(rsi14 is not None and rsi14 < 25)
    feats["rsi_overbought"] = bool(rsi14 is not None and rsi14 > 70)
    rsi_prev = _last(inds["rsi14"], 1)
    feats["rsi_recovering"] = bool(rsi14 is not None and rsi_prev is not None and rsi14 > rsi_prev)
    feats["rsi_buy_zone"] = bool(rsi14 is not None and 40 <= rsi14 <= 58)
    feats["rsi_exit_buy"] = bool(rsi14 is not None and rsi14 > 68)

    feats["macd_positive"] = bool(macd_h is not None and macd_h > 0)
    feats["macd_negative"] = bool(macd_h is not None and macd_h < 0)
    feats["macd_cross_up"] = ind.crossed_above(inds["macd"], inds["macd_signal"], 3)
    feats["macd_cross_down"] = ind.crossed_below(inds["macd"], inds["macd_signal"], 3)

    vol = candles[i].get("volume") or 0
    feats["volume"] = vol
    feats["vol_ma"] = vol_ma
    feats["vol_spike"] = bool(vol_ma and vol >= 1.5 * vol_ma)
    feats["vol_weak"] = bool(vol_ma and vol <= 0.7 * vol_ma)
    obv_series = inds["obv"]
    feats["obv_rising"] = bool(len(obv_series) > 5 and obv_series[-1] > obv_series[-6])
    feats["obv_falling"] = bool(len(obv_series) > 5 and obv_series[-1] < obv_series[-6])
    feats["adx"] = adx_v
    feats["adx_strong"] = bool(adx_v is not None and adx_v >= 25)

    feats["bull_pattern"] = bool(pats.get("bullish"))
    feats["bear_pattern"] = bool(pats.get("bearish"))
    feats["bull_pattern_strength"] = max([p.strength for p in pats.get("bullish", [])], default=0.0)
    feats["bear_pattern_strength"] = max([p.strength for p in pats.get("bearish", [])], default=0.0)
    feats["bull_pattern_name"] = pats["bullish"][0].name_ar if pats.get("bullish") else ""
    feats["bear_pattern_name"] = pats["bearish"][0].name_ar if pats.get("bearish") else ""

    ns = lv.get("nearest_support")
    nr = lv.get("nearest_resistance")
    feats["nearest_support"] = ns["price"] if ns else None
    feats["nearest_resistance"] = nr["price"] if nr else None
    feats["dist_to_support_pct"] = ((close - ns["price"]) / close * 100.0) if ns and close else None
    feats["dist_to_resistance_pct"] = ((nr["price"] - close) / close * 100.0) if nr and close else None
    feats["at_support"] = bool(ns and atr_v and abs(close - ns["price"]) <= 0.6 * atr_v)
    feats["at_resistance"] = bool(nr and atr_v and abs(nr["price"] - close) <= 0.6 * atr_v)

    high20 = max((c["high"] for c in candles[-21:-1]), default=None) if len(candles) > 21 else None
    feats["breakout_20"] = bool(high20 and close > high20)
    low20 = min((c["low"] for c in candles[-21:-1]), default=None) if len(candles) > 21 else None
    feats["breakdown_20"] = bool(low20 and close < low20)
    high52 = max((c["high"] for c in candles[-252:]), default=None)
    feats["drawdown_from_52w_pct"] = ((close / high52 - 1.0) * 100.0) if high52 else None

    feats["elliott_phase"] = elli.phase
    feats["elliott_direction"] = elli.direction
    feats["elliott_up"] = elli.direction == "up"
    feats["elliott_down"] = elli.direction == "down"
    feats["elliott_target"] = elli.target

    feats["bb_upper"] = bb_up
    feats["bb_lower"] = bb_lo
    feats["below_bb_lower"] = bool(bb_lo and close < bb_lo)
    feats["above_bb_upper"] = bool(bb_up and close > bb_up)

    feats["p_up"] = fc.get("p_up")
    feats["expected_move_pct"] = fc.get("expected_move_pct")

    return Analysis(
        ticker=ticker,
        name_ar=name_ar,
        date=str(candles[-1].get("date", "")),
        close=close,
        bars=len(candles),
        ind={
            "ma20": ma20, "ma50": ma50, "ma200": ma200,
            "rsi14": rsi14, "macd_hist": macd_h,
            "atr": atr_v, "vol_ma": vol_ma, "adx": adx_v,
            "bb_upper": bb_up, "bb_lower": bb_lo,
            "close": close,
        },
        ind_series=inds,
        patterns=pats,
        levels=lv,
        elliott=elli.to_dict(),
        liquidity=liq,
        forecast=fc,
        features=feats,
        warnings=warnings,
    )
