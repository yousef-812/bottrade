"""محاكاة محفظة واقعية: حجم مركز محدود + نقد + مقارنة بالمؤشر.

تستخدم نفس صفقات الاختبار التاريخي لكن تحاكي زمنياً حقيقياً:
- كل صفقة تستهلك رأس مال بنسبة المخاطرة (1% من الحساب) عند الدخول.
- عدد المراكز المفتوحة في نفس الوقت محدود.
- الباقي نقد (لا يُستثمر)، فالمقارنة عادلة مع Buy & Hold.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from egx33bot.config import load_config


def simulate_portfolio(
    trades: List[Dict[str, Any]],
    account: float = 653280.0,
    risk_pct: float = 1.0,
    max_positions: int = 5,
    max_pos_pct: float = 15.0,
) -> Dict[str, Any]:
    """محاكاة متسلسلة زمنياً (الأقدم أولًا)."""
    ts = sorted(trades, key=lambda t: (t["date"], t["ticker"]))
    cash = account
    open_pos: Dict[str, Dict[str, Any]] = {}
    equity_curve: List[Dict[str, Any]] = []
    realised = 0.0
    wins = losses = 0
    fees = 0.0
    fee_rate = 0.001  # عمولةBrokerage تقريبية 0.1% للطرف الواحد × 2

    for t in ts:
        # إغلاق المراكز التي انتهت (نقدها ضمن التكلفة)
        for key in list(open_pos.keys()):
            pos = open_pos[key]
            if t["date"] >= pos["exit_date"]:
                pnl = pos["pnl"]
                cash += pos["cash_back"]
                realised += pnl
                wins += 1 if pnl > 0 else 0
                losses += 0 if pnl > 0 else 1
                open_pos.pop(key)

        # فتح مركز جديد
        if len(open_pos) < max_positions:
            risk_amount = account * risk_pct / 100.0
            per_share_risk = abs(t["entry"] - t["stop"]) if t.get("stop") else 0
            if per_share_risk > 0:
                shares = int(risk_amount / per_share_risk)
                max_value = account * max_pos_pct / 100.0
                shares = min(shares, int(max_value / t["entry"]))
                if shares >= 100:
                    value = shares * t["entry"]
                    if value <= cash:
                        cost = value * (1 + fee_rate)
                        cash -= cost
                        pnl = shares * (t["exit"] - t["entry"]) * (1 if t["direction"] == "BUY" else -1)
                        pnl -= cost * fee_rate
                        fees += cost * fee_rate
                        open_pos[f"{t['ticker']}@{t['date']}"] = {
                            "cash_back": cost + pnl,
                            "pnl": pnl,
                            "exit_date": t["exit_date"],
                        }

        # قيمة المحفظة: النقد + قيمة المراكز المفتوحة بسعر الخروج المتوقع
        holdings = sum(p["cash_back"] for p in open_pos.values())
        equity = cash + holdings
        equity_curve.append({"date": t["date"], "equity": equity, "open": len(open_pos)})

    final = cash + sum(p["cash_back"] for p in open_pos.values())
    values = [e["equity"] for e in equity_curve]
    peak = -1e18
    max_dd = 0.0
    for v in values:
        peak = max(peak, v)
        max_dd = min(max_dd, v / peak - 1.0)
    total_ret = (final / account - 1.0) * 100.0
    years = 5.0
    cagr = ((final / account) ** (1 / years) - 1.0) * 100.0 if final > 0 else None
    return {
        "start": account,
        "end": round(final, 2),
        "total_ret_pct": round(total_ret, 2),
        "cagr_pct": round(cagr, 2) if cagr is not None else None,
        "max_drawdown_pct": round(max_dd * 100, 2),
        "realised_pnl": round(realised, 2),
        "fees": round(fees, 2),
        "wins": wins,
        "losses": losses,
        "win_rate": round(wins / (wins + losses), 4) if (wins + losses) else None,
        "equity_curve": equity_curve,
    }


def main() -> int:
    cfg = load_config("config/settings.json")
    reports = cfg.path_for("reports_dir")
    path = reports / "backtest_full.json"
    if not path.exists():
        print("❌ شغّل scripts/run_backtest.py أولًا")
        return 1
    data = json.loads(path.read_text(encoding="utf-8"))
    trades = data["trades"]

    # إضافة تاريخ الخروج لكل صفقة (من الشموع المخزّنة إن لم يكن موجودًا)
    from egx33bot.store import Store
    store = Store(cfg.path_for("db"))
    cache: Dict[str, List[Dict[str, Any]]] = {}
    for t in trades:
        if t.get("exit_date"):
            continue
        tk = t["ticker"]
        if tk not in cache:
            cache[tk] = store.daily(tk, limit=1500)
        rows = cache[tk]
        idx = next((i for i, c in enumerate(rows) if c["date"] == t.get("entry_date")), None)
        if idx is None:
            t["exit_date"] = t.get("entry_date") or t["date"]
            continue
        j = min(idx + max(1, int(t.get("bars", 1))) - 1, len(rows) - 1)
        t["exit_date"] = rows[j]["date"]

    pf = simulate_portfolio(
        trades,
        account=float(cfg.get("risk.account_size", 653280)),
        risk_pct=float(cfg.get("risk.risk_pct_per_trade", 1.0)),
        max_positions=int(cfg.get("signals.max_open_positions", 5)),
        max_pos_pct=float(cfg.get("risk.max_position_pct", 15.0)),
    )

    print("=" * 66)
    max_pos = int(cfg.get("signals.max_open_positions", 5))
    risk_p = float(cfg.get("risk.risk_pct_per_trade", 1.0))
    print(f"محاكاة المحفظة (اقتناص {max_pos} مراكز كحد أقصى، مخاطرة {risk_p}% لكل صفقة)")
    print("=" * 66)
    print(f"رأس المال        : {pf['start']:,.0f} ج")
    print(f"النهاية         : {pf['end']:,.0f} ج")
    print(f"العائد الكلي    : {pf['total_ret_pct']}%")
    print(f"المعدل السنوي    : {pf['cagr_pct']}%")
    print(f"أقصى تراجع      : {pf['max_drawdown_pct']}%")
    print(f"نسبة النجاح     : {pf['win_rate']}")
    print(f"عمولات تقريبية  : {pf['fees']:,.0f} ج")
    print(f"Buy & Hold (EGX33 متساوي): {data['benchmark']['total_ret_pct']}%")
    print(f"مؤشر الشريعة الرسمي (50 جلسة): {data.get('official_index',{}).get('total_ret_pct')}%")

    out = reports / "portfolio_sim.json"
    out.write_text(json.dumps(pf, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\nالتقرير: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
