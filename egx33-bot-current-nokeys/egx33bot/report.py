"""تقارير الأداء: إشارات، نتائج، أداء حسب.Symbol/الشهر، وملخص التعلّم."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .learning.online import OnlineLearner
from .store import Store


def signal_stats(store: Store) -> Dict[str, Any]:
    rows = store.signals(limit=100000)
    closed = [r for r in rows if r.get("outcome") in ("win", "loss")]
    wins = [r for r in closed if r["outcome"] == "win"]
    rets = [float(r.get("ret_pct") or 0) for r in closed]
    losses = [r for r in closed if r["outcome"] == "loss"]
    streak = best = 0
    for r in closed:
        if r["outcome"] == "loss":
            streak += 1
            best = max(best, streak)
        else:
            streak = 0
    equity = [100.0]
    for r in rets:
        equity.append(equity[-1] * (1 + r / 100.0))
    peak, worst = -1e18, 0.0
    for v in equity:
        peak = max(peak, v)
        worst = min(worst, v / peak - 1.0)
    by_ticker: Dict[str, Dict[str, Any]] = {}
    for r in closed:
        b = by_ticker.setdefault(r["ticker"], {"trades": 0, "wins": 0, "sum": 0.0})
        b["trades"] += 1
        b["sum"] += float(r.get("ret_pct") or 0)
        if r["outcome"] == "win":
            b["wins"] += 1
    for tk, b in by_ticker.items():
        b["win_rate"] = round(b["wins"] / b["trades"], 4)
        b["avg_ret"] = round(b["sum"] / b["trades"], 3)
        b.pop("sum", None)
    return {
        "total_signals": len(rows),
        "closed": len(closed),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(len(wins) / len(closed), 4) if closed else None,
        "avg_ret": round(sum(rets) / len(rets), 3) if rets else None,
        "total_ret": round(sum(rets), 2),
        "avg_rr": round(sum(float(r.get("rr") or 0) for r in rows) / len(rows), 2) if rows else None,
        "max_consecutive_losses": best,
        "max_drawdown_pct": round(worst * 100, 2),
        "pending": len([r for r in rows if r["status"] == "pending"]),
        "approved": len([r for r in rows if r["status"] in ("approved", "executed")]),
        "rejected": len([r for r in rows if r["status"] == "rejected"]),
        "by_ticker": by_ticker,
        "recent": [
            {k: r.get(k) for k in ("id", "session", "ticker", "name_ar", "direction", "status",
                                   "entry_low", "entry_high", "target1", "target2", "stop",
                                   "rr", "score", "outcome", "ret_pct")}
            for r in rows[:50]
        ],
    }


def write_report(cfg, store: Store, learner: Optional[OnlineLearner] = None,
                 extra: Optional[Dict[str, Any]] = None) -> Path:
    """يكتب تقرير الأداء الدوري (Markdown + JSON)."""
    reports = cfg.path_for("reports_dir")
    reports.mkdir(parents=True, exist_ok=True)
    stats = signal_stats(store)
    payload = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "signals": stats,
        "learning": learner.report() if learner else {},
        "telegram": {},
    }
    if extra:
        payload.update(extra)
    stamp = time.strftime("%Y-%Y%m%d-%H%M")
    jpath = reports / f"performance-{stamp}.json"
    jpath.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")

    lines = [
        "# تقرير أداء — محترف تداول EGX33 - الشريعة",
        f"\n_أُنشئ في {payload['generated_at']}_\n",
        "## الإشارات",
        f"- إجمالي الإشارات: **{stats['total_signals']}**",
        f"- مغلقة: **{stats['closed']}** (ناجحة {stats['wins']} / فاشلة {stats['losses']})",
        f"- نسبة النجاح: **{stats['win_rate'] if stats['win_rate'] is not None else '—'}**",
        f"- متوسط العائد: **{stats['avg_ret'] if stats['avg_ret'] is not None else '—'}%**",
        f"- أقصى سلسلة خسائر متتالية: **{stats['max_consecutive_losses']}**",
        f"- أقصى تراجع: **{stats['max_drawdown_pct']}%**",
        f"- بانتظار الموافقة: **{stats['pending']}** | موافَق عليها: **{stats['approved']}** | مرفوضة: **{stats['rejected']}**",
    ]
    if stats["by_ticker"]:
        lines += ["", "### حسب السهم", "| السهم | صفقات | نجاح | متوسط عائد |", "|---|---|---|---|"]
        for tk, b in sorted(stats["by_ticker"].items(), key=lambda kv: -kv[1]["trades"]):
            lines.append(f"| {tk} | {b['trades']} | {b['win_rate']} | {b['avg_ret']}% |")
    mpath = reports / f"performance-{stamp}.md"
    mpath.write_text("\n".join(lines), encoding="utf-8")
    return mpath
