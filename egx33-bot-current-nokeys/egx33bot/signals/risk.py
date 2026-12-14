"""إدارة المخاطر: منطقة الدخول، وقف الخسارة، الأهداف، نسبة العائد/المخاطرة، حجم المركز."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from ..analysis.engine import Analysis


def _fmt(x: Optional[float]) -> Optional[float]:
    return round(x, 4) if isinstance(x, (int, float)) else None


def build_plan(
    analysis: Analysis,
    direction: str = "bull",
    cfg: Optional[Dict[str, Any]] = None,
    account_size: Optional[float] = None,
) -> Dict[str, Any]:
    """يبني خطة الصفقة: دخول / وقف / أهداف / RR / حجم."""
    cfg = cfg or {}
    sc = cfg.get("signals", {}) if isinstance(cfg, dict) else {}
    rk = cfg.get("risk", {}) if isinstance(cfg, dict) else {}

    max_stop_pct = float(sc.get("max_stop_pct", 8.0))
    min_rr = float(sc.get("min_rr", 2.0))
    entry_buffer = float(sc.get("entry_buffer_atr", 0.25))
    stop_buffer = float(sc.get("stop_buffer_atr", 0.25))
    risk_pct = float(rk.get("risk_pct_per_trade", 1.0))
    max_pos_pct = float(rk.get("max_position_pct", 15.0))
    max_order_value = float(rk.get("max_order_value", 0) or 0)
    min_shares = int(rk.get("min_shares", 100))

    close = analysis.close
    atr = analysis.ind.get("atr") or close * 0.02
    levels = analysis.levels or {}
    supports = levels.get("supports") or []
    resistances = levels.get("resistances") or []
    ns = analysis.features.get("nearest_support")
    nr = analysis.features.get("nearest_resistance")

    if direction == "bull":
        # منطقة الدخول: حول الدعم القريب أو تحت السعر مباشرة
        if ns and abs(close - ns) <= 1.0 * atr:
            entry_low = ns - 0.15 * atr
            entry_high = ns + 0.55 * atr
        else:
            entry_low = close - 0.35 * atr
            entry_high = close + 0.10 * atr
        entry_ref = (entry_low + entry_high) / 2

        sl_candidates: List[float] = []
        if ns:
            sl_candidates.append(ns - stop_buffer * atr)
        sl_candidates.append(entry_ref * (1 - max_stop_pct / 100.0))
        sl_candidates.append(close - 1.6 * atr)
        stop = max(sl_candidates)          # أقرب وقف (أصغر مخاطرة) يبقى تحت السعر
        stop = min(stop, entry_ref * (1 - 0.005))
        if stop <= 0:
            stop = entry_ref * (1 - max_stop_pct / 100.0)

        above = [r for r in resistances if r["price"] > entry_high]
        tp1 = above[0]["price"] if above else entry_high + 1.2 * atr
        tp2_options = [tp1 + 1.0 * atr]
        if len(above) > 1:
            tp2_options.append(above[1]["price"])
        wave_target = analysis.features.get("elliott_target")
        if isinstance(wave_target, (int, float)) and tp1 < wave_target <= close * 1.25:
            tp2_options.append(float(wave_target))
        tp2 = max(tp2_options)
        risk = entry_ref - stop
        reward = tp2 - entry_ref
    else:
        if nr and abs(close - nr) <= 1.0 * atr:
            entry_low = nr - 0.55 * atr
            entry_high = nr + 0.15 * atr
        else:
            entry_low = close - 0.10 * atr
            entry_high = close + 0.35 * atr
        entry_ref = (entry_low + entry_high) / 2

        sl_candidates = []
        if nr:
            sl_candidates.append(nr + stop_buffer * atr)
        sl_candidates.append(entry_ref * (1 + max_stop_pct / 100.0))
        sl_candidates.append(close + 1.6 * atr)
        stop = min(sl_candidates)
        stop = max(stop, entry_ref * (1 + 0.005))

        below = [s for s in supports if s["price"] < entry_low]
        tp1 = below[0]["price"] if below else entry_low - 1.2 * atr
        tp2_options = [tp1 - 1.0 * atr]
        if len(below) > 1:
            tp2_options.append(below[1]["price"])
        wave_target = analysis.features.get("elliott_target")
        if isinstance(wave_target, (int, float)) and tp1 > wave_target >= close * 0.75:
            tp2_options.append(float(wave_target))
        tp2 = min(tp2_options)
        risk = stop - entry_ref
        reward = entry_ref - tp2

    rr = (reward / risk) if risk > 0 else 0.0
    stop_pct = abs(entry_ref - stop) / entry_ref * 100.0 if entry_ref else 0.0

    # حجم المركز: نسبة المخاطرة من الحساب ÷ المخاطرة للسهم، مع سقف تركيز
    size_info: Dict[str, Any] = {"shares": 0, "value": 0.0, "risk_amount": 0.0}
    if account_size:
        risk_amount = account_size * risk_pct / 100.0
        shares = int(risk_amount / risk) if risk > 0 else 0
        max_value = account_size * max_pos_pct / 100.0
        cap_shares = int(max_value / entry_ref) if entry_ref > 0 else 0
        shares = max(0, min(shares, cap_shares))
        if max_order_value > 0:
            shares = max(0, min(shares, int(max_order_value / entry_ref)))
        if shares < min_shares:
            shares = 0
        size_info = {
            "shares": shares,
            "value": round(shares * entry_ref, 2),
            "risk_amount": round(shares * risk, 2),
            "account_size": account_size,
            "risk_pct": risk_pct,
        }

    rejects: List[str] = []
    if rr < min_rr:
        rejects.append(f"نسبة العائد/المخاطرة {rr:.2f} < {min_rr}")
    if stop_pct > max_stop_pct:
        rejects.append(f"وقف الخسارة {stop_pct:.1f}% يتجاوز الحد {max_stop_pct}%")

    return {
        "direction": "BUY" if direction == "bull" else "SELL",
        "entry_low": _fmt(entry_low),
        "entry_high": _fmt(entry_high),
        "entry_ref": _fmt(entry_ref),
        "stop": _fmt(stop),
        "stop_pct": round(stop_pct, 2),
        "target1": _fmt(tp1),
        "target2": _fmt(tp2),
        "rr": round(rr, 2),
        "risk_per_share": _fmt(risk),
        "position": size_info,
        "rejects": rejects,
        "supports": [s["price"] for s in supports[:3]],
        "resistances": [r["price"] for r in resistances[:3]],
    }
