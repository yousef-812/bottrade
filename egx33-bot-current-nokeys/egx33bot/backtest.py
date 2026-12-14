"""الاختبار التاريخي (Backtest) — نفس محرك القواعد على بيانات سنوات.

منهجية:
  * لكل سهم: نحاكي القرار على كل جلسة (walk-forward) بدون تسريب مستقبلي.
  * الدخول تنفيذ عند افتتاح الجلسة التالية (وليس الإغلاق) — واقعي.
  * داخل الجلسة: الوقف يُفحص أولًا (الأ pessimist)، ثم هدف ١ ثم هدف ٢.
  * إن لم يتحقق خروج خلال 10 جلسات → إغلاق بسعر آخر جلسة.  * المقارنة: محفظة متساوية الوزن لمكونات EGX33 + مؤشر الشريعة الرسمي.
"""

from __future__ import annotations

import json
import math
import statistics
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .analysis.engine import analyze
from .signals import generator as gen
from .signals import risk as risk_mod


def _slice(candles: Sequence[Dict[str, Any]], i: int, window: int = 280) -> List[Dict[str, Any]]:
    start = max(0, i - window + 1)
    return list(candles[start:i + 1])


def simulate_trade(
    candles: Sequence[Dict[str, Any]],
    entry_index: int,
    plan: Dict[str, Any],
    direction: str,
    max_days: int = 10,
) -> Optional[Dict[str, Any]]:
    """يحاكاة صفقة من لحظة الدخول حتى الخروج."""
    if entry_index >= len(candles):
        return None
    entry = candles[entry_index].get("open") or candles[entry_index].get("close")
    if not entry:
        return None
    stop = plan.get("stop")
    tp1 = plan.get("target1")
    tp2 = plan.get("target2")
    sign = 1 if direction == "BUY" else -1
    exit_price = None
    reason = None
    bars = 0
    exit_date = None
    for k in range(entry_index, min(entry_index + max_days, len(candles))):
        c = candles[k]
        bars = k - entry_index + 1
        exit_date = c.get("date")
        low, high = c.get("low"), c.get("high")
        if stop and low is not None and high is not None:
            hit_stop = low <= stop if sign > 0 else high >= stop
            hit_tp1 = high >= tp1 if sign > 0 else low <= tp1
            hit_tp2 = tp2 and (high >= tp2 if sign > 0 else low <= tp2)
            if hit_stop:
                exit_price, reason = stop, "stop"
                break
            if hit_tp2:
                exit_price, reason = tp2, "tp2"
                break
            if hit_tp1:
                exit_price, reason = tp1, "tp1"
                break
    if exit_price is None:
        last = candles[min(entry_index + max_days - 1, len(candles) - 1)]
        exit_price = last.get("close")
        reason = "time"
        exit_date = last.get("date")
    if exit_price is None:
        return None
    ret = ((exit_price - entry) / entry * 100.0) * sign
    return {
        "entry": entry,
        "exit": exit_price,
        "ret_pct": round(ret, 3),
        "bars": bars,
        "reason": reason,
        "win": ret > 0,
        "exit_date": exit_date,
    }


def backtest_symbol(
    candles: Sequence[Dict[str, Any]],
    ticker: str,
    name_ar: str,
    cfg: Dict[str, Any],
    start_index: int = 210,
    step: int = 1,
    learner: Optional[Dict[str, float]] = None,
) -> List[Dict[str, Any]]:
    """يمشي على كل جلسة ويجمع الصفقات المتحققة."""
    trades: List[Dict[str, Any]] = []
    account = float(cfg.get("risk", {}).get("account_size", 0) or 0)
    n = len(candles)
    for i in range(start_index, n - 1, step):
        window = _slice(candles, i)
        if len(window) < 120:
            continue
        try:
            analysis = analyze(window, ticker=ticker, name_ar=name_ar, cfg=cfg)
        except Exception:
            continue
        feats = analysis.features
        direction = "bull"
        if feats.get("p_up") is not None and feats["p_up"] < 0.45:
            direction = "bear"
        res = gen.generate(
            analysis, ticker, name_ar, cfg, learner=learner or {},
            session=str(candles[i]["date"]), account_size=account, direction=direction,
        )
        if not res.get("ok"):
            continue
        sim = simulate_trade(candles, i + 1, res, res["direction"],
                             max_days=int(cfg.get("signals", {}).get("max_holding_days", 10)))
        if not sim:
            continue
        sim.update({
            "ticker": ticker,
            "name_ar": name_ar,
            "date": candles[i]["date"],
            "entry_date": candles[i + 1]["date"],
            "direction": res["direction"],
            "score": res.get("score"),
            "tools": res.get("tools"),
            "rr": res.get("rr"),
            "target1": res.get("target1"),
            "target2": res.get("target2"),
            "stop": res.get("stop"),
            "entry_low": res.get("entry_low"),
            "entry_high": res.get("entry_high"),
            "rules": [r.get("key") for r in (res.get("satisfied") or [])],
            "expected_move_pct": (res.get("forecast") or {}).get("expected_move_pct"),
        })
        trades.append(sim)
    return trades


def _max_consecutive_losses(trades: Sequence[Dict[str, Any]]) -> int:
    best = cur = 0
    for t in trades:
        if t["ret_pct"] <= 0:
            cur += 1
            best = max(best, cur)
        else:
            cur = 0
    return best


def _drawdown(equity: Sequence[float]) -> float:
    peak = -1e18
    worst = 0.0
    for v in equity:
        peak = max(peak, v)
        if peak > 0:
            worst = min(worst, (v / peak - 1.0))
    return worst * 100.0


def summarize(trades: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    if not trades:
        return {
            "trades": 0, "win_rate": None, "avg_ret": None, "median_ret": None,
            "profit_factor": None, "max_consecutive_losses": 0, "max_drawdown_pct": None,
            "avg_bars": None, "total_ret": 0.0, "expectancy": None,
            "by_year": {}, "by_ticker": {}, "by_reason": {},
        }
    rets = [t["ret_pct"] for t in trades]
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r <= 0]
    equity = [100.0]
    for r in rets:
        equity.append(equity[-1] * (1 + r / 100.0))
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    by_year: Dict[str, Dict[str, Any]] = {}
    for t in trades:
        y = t["date"][:4]
        b = by_year.setdefault(y, {"trades": 0, "wins": 0, "sum": 0.0})
        b["trades"] += 1
        b["sum"] += t["ret_pct"]
        if t["ret_pct"] > 0:
            b["wins"] += 1
    for y, b in by_year.items():
        b["win_rate"] = round(b["wins"] / b["trades"], 4)
        b["avg_ret"] = round(b["sum"] / b["trades"], 3)
        b.pop("sum", None)
    by_ticker: Dict[str, Dict[str, Any]] = {}
    for t in trades:
        b = by_ticker.setdefault(t["ticker"], {"trades": 0, "wins": 0, "sum": 0.0})
        b["trades"] += 1
        b["sum"] += t["ret_pct"]
        if t["ret_pct"] > 0:
            b["wins"] += 1
    for tk, b in by_ticker.items():
        b["win_rate"] = round(b["wins"] / b["trades"], 4)
        b["avg_ret"] = round(b["sum"] / b["trades"], 3)
        b.pop("sum", None)
    by_reason: Dict[str, int] = {}
    for t in trades:
        by_reason[t["reason"]] = by_reason.get(t["reason"], 0) + 1
    return {
        "trades": len(trades),
        "win_rate": round(len(wins) / len(trades), 4),
        "avg_ret": round(sum(rets) / len(rets), 3),
        "median_ret": round(statistics.median(rets), 3),
        "profit_factor": round(gross_win / gross_loss, 3) if gross_loss > 0 else None,
        "max_consecutive_losses": _max_consecutive_losses(trades),
        "max_drawdown_pct": round(_drawdown(equity), 2),
        "avg_bars": round(sum(t["bars"] for t in trades) / len(trades), 2),
        "total_ret": round(sum(rets), 2),
        "expectancy": round(sum(rets) / len(trades), 3),
        "best": round(max(rets), 2),
        "worst": round(min(rets), 2),
        "by_year": by_year,
        "by_ticker": by_ticker,
        "by_reason": by_reason,
    }


def equal_weight_benchmark(
    histories: Dict[str, List[Dict[str, Any]]],
) -> Dict[str, Any]:
    """محفظة متساوية الوزن لمكونات EGX33 (شراء and hold) على نفس الفترة."""
    if not histories:
        return {}
    tickers = list(histories.keys())
    all_dates = sorted({c["date"] for t in tickers for c in histories[t]})
    if not all_dates:
        return {}
    first, last = all_dates[0], all_dates[-1]
    start_val = 0.0
    end_val = 0.0
    for tk in tickers:
        rows = {c["date"]: c for c in histories[tk]}
        s = rows.get(first)
        e = rows.get(last)
        if not s or not e or not s["close"]:
            continue
        start_val += 1.0
        end_val += e["close"] / s["close"]
    if start_val == 0:
        return {}
    ret = (end_val / start_val - 1.0) * 100.0
    return {
        "from": first, "to": last, "symbols": int(start_val),
        "total_ret_pct": round(ret, 2),
    }


def run_backtest(
    histories: Dict[str, List[Dict[str, Any]]],
    names: Dict[str, str],
    cfg: Dict[str, Any],
    step: int = 1,
    progress=None,
    learner: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """يشغّل الاختبار على كل الأسهم ويعيد التقرير الكامل."""
    all_trades: List[Dict[str, Any]] = []
    per_symbol: Dict[str, Any] = {}
    t0 = time.time()
    for i, (ticker, candles) in enumerate(histories.items()):
        if len(candles) < 220:
            continue
        trades = backtest_symbol(candles, ticker, names.get(ticker, ticker), cfg, step=step,
                                learner=learner or {})
        all_trades.extend(trades)
        per_symbol[ticker] = summarize(trades)
        if progress:
            progress(i + 1, len(histories), ticker, len(trades))
    summary = summarize(all_trades)
    bench = equal_weight_benchmark(histories)
    return {
        "summary": summary,
        "per_symbol": per_symbol,
        "benchmark": bench,
        "trades": all_trades,
        "elapsed_sec": round(time.time() - t0, 1),
        "universe_size": len(histories),
    }
