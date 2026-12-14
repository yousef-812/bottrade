"""Equity snapshots, trade log and return calculations.

Returns are computed from equity snapshots of the broker account taken by the
server (every few minutes while it runs). They start from the first snapshot,
so history before the first snapshot is unknown. Deposits and withdrawals are
not separated from trading profit.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

DDL = """
CREATE TABLE IF NOT EXISTS equity_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  day TEXT NOT NULL,
  cash REAL,
  equity REAL,
  realized REAL
);
CREATE INDEX IF NOT EXISTS ix_equity_day ON equity_log(day);
"""


def ensure(store) -> None:
    store.conn.executescript(DDL)
    store.conn.commit()


def snapshot(store, broker) -> Optional[Dict[str, Any]]:
    fn = getattr(broker, "account_summary", None)
    if not callable(fn):
        return None
    ensure(store)
    res = fn()
    if not res or not res.get("ok"):
        return None
    b = res.get("balance") or {}
    # النقدية الحقيقية = قوة الشراء (الوسيط خصم منها المشتريات وأوامر الصناديق).
    # total_cash ما بيخصمش الصناديق وخصم غير المسوّاة منه يدويًا كان بيحسبها مرتين.
    cash = b.get("buying_power")
    if cash is None:
        return None
    cash = float(cash)
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    equity = float(b.get("equity") or 0)
    # الإجمالي = نقد + أسهم + صناديق (محسوبين من الأجزاء عشان ما نحسبش الصندوق مرتين
    # ولا نعتبر شراء صندوق خسارة). لو قراءة الصناديق أو الأسهم فشلت/ناقصة: ما نسجّلش
    # لقطة بدل ما نسجّل رقم ناقص يبان كخسارة ويقفل حد الخسارة اليومي.
    funds_fn = getattr(broker, "funds", None)
    hold_fn = getattr(broker, "holdings", None)
    if callable(funds_fn) and callable(hold_fn):
        try:
            f = funds_fn()
            h = hold_fn()
        except Exception:
            return None
        if not (isinstance(f, dict) and f.get("ok") and not f.get("warnings")
                and isinstance(h, dict) and h.get("ok")):
            return None
        equity = cash + float(h.get("total_value") or 0) + float(f.get("total_value") or 0)
    row = (now, now[:10], cash, equity,
           float(b.get("realized_pnl") or 0))
    store.conn.execute("INSERT INTO equity_log (ts, day, cash, equity, realized) VALUES (?,?,?,?,?)", row)
    store.conn.commit()
    return {"ts": now, "cash": row[2], "equity": row[3], "realized": row[4]}


def _first_on_or_after(store, day: str):
    return store.conn.execute(
        "SELECT * FROM equity_log WHERE day>=? ORDER BY id ASC LIMIT 1", (day,)).fetchone()


def _last(store):
    return store.conn.execute("SELECT * FROM equity_log ORDER BY id DESC LIMIT 1").fetchone()


def daily_loss(store) -> float:
    """Drop in equity since the first snapshot today (positive number = loss)."""
    ensure(store)
    today = time.strftime("%Y-%m-%d")
    first = _first_on_or_after(store, today)
    last = _last(store)
    if not first or not last or last["day"] != today:
        return 0.0
    return max(0.0, float(first["equity"]) - float(last["equity"]))


def returns(store) -> Dict[str, Any]:
    ensure(store)
    last = _last(store)
    if not last:
        return {"available": False, "note": "no snapshots yet"}
    today = datetime.strptime(last["day"], "%Y-%m-%d")
    starts = {
        "daily": today,
        "weekly": today - timedelta(days=today.weekday()),
        "monthly": today.replace(day=1),
        "yearly": today.replace(month=1, day=1),
        "total": datetime(2000, 1, 1),
    }
    out: Dict[str, Any] = {"available": True, "as_of": last["ts"], "equity": last["equity"], "periods": {}}
    for name, start in starts.items():
        base = _first_on_or_after(store, start.strftime("%Y-%m-%d"))
        if not base:
            continue
        b, c = float(base["equity"]), float(last["equity"])
        out["periods"][name] = {
            "since": base["ts"],
            "start_equity": b,
            "end_equity": c,
            "change": round(c - b, 2),
            "return_pct": round((c - b) / b * 100.0, 3) if b > 0 else None,
        }
    out["note"] = ("Based on account equity snapshots taken by this server; "
                   "deposits and withdrawals are not separated from trading results.")
    return out


def trade_log(store, limit: int = 200) -> List[Dict[str, Any]]:
    rows = store.conn.execute(
        "SELECT id, timestamp, signal_id, ticker, direction, qty, price, value, order_id, status, error "
        "FROM orders ORDER BY id DESC LIMIT ?", (max(1, min(int(limit), 500)),)).fetchall()
    return [dict(r) for r in rows]


def per_stock(broker) -> Dict[str, Any]:
    fn = getattr(broker, "holdings", None)
    if not callable(fn):
        return {"ok": False, "stocks": []}
    res = fn()
    if not res.get("ok"):
        return {"ok": False, "stocks": [], "error": res.get("error")}
    rows = []
    for p in res.get("positions") or []:
        rows.append({
            "ticker": p.get("ticker"), "quantity": p.get("quantity"),
            "avg_price": p.get("avg_price"), "last_price": p.get("last_price"),
            "market_value": p.get("market_value"),
            "unrealized_pnl": p.get("unrealized_pnl"),
            "unrealized_pnl_pct": p.get("unrealized_pnl_pct"),
            "realized_pnl": p.get("realized_pnl"),
        })
    return {"ok": True, "stocks": rows}
