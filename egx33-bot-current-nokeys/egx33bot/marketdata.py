"""Read-only market-data feed (quotes + recorded 1-minute bars) for outside consumers.
Own token (EGX33_MD_TOKEN), own rate limit, no access to account/orders/executor."""
from __future__ import annotations

import csv
import hmac
import io
import os
import sqlite3
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional
from zoneinfo import ZoneInfo

CAIRO = ZoneInfo("Africa/Cairo")
TOKEN_ENV = "EGX33_MD_TOKEN"
RATE_PER_MIN = 60

_rl_lock = threading.Lock()
_rl: Deque[float] = deque()


def configured() -> bool:
    return bool(os.environ.get(TOKEN_ENV, ""))


def token_ok(given: Optional[str]) -> bool:
    want = os.environ.get(TOKEN_ENV, "")
    if not want or not given:
        return False
    return hmac.compare_digest(str(given).encode(), want.encode())


def rate_ok() -> bool:
    now = time.time()
    with _rl_lock:
        while _rl and now - _rl[0] > 60:
            _rl.popleft()
        if len(_rl) >= RATE_PER_MIN:
            return False
        _rl.append(now)
        return True


def _minute(ts: float) -> str:
    return datetime.fromtimestamp(ts, CAIRO).strftime("%Y-%m-%d %H:%M")


class BarRecorder:
    def __init__(self, path: Optional[Path] = None):
        base = os.environ.get("EGX33_STATE_DIR") or "state"
        self.path = Path(path) if path else Path(base) / "marketdata.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._cur: Dict[str, Dict[str, Any]] = {}
        self._cum: Dict[str, float] = {}
        self._db = sqlite3.connect(str(self.path), check_same_thread=False)
        self._db.execute("CREATE TABLE IF NOT EXISTS bars(symbol TEXT, t TEXT, o REAL, h REAL, l REAL, c REAL, v REAL, "
                         "PRIMARY KEY(symbol,t))")
        self._db.commit()

    def on_tick(self, symbol: str, last: Optional[float], cum_vol: Optional[float], ts: Optional[float] = None) -> None:
        if not last or last <= 0:
            return
        ts = ts or time.time()
        m = _minute(ts)
        dv = 0.0
        if cum_vol is not None:
            prev = self._cum.get(symbol)
            if prev is not None and cum_vol >= prev:
                dv = cum_vol - prev
            self._cum[symbol] = cum_vol
        done = None
        with self._lock:
            b = self._cur.get(symbol)
            if b and b["t"] != m:
                done = b
                b = None
            if not b:
                b = {"t": m, "o": last, "h": last, "l": last, "c": last, "v": 0.0}
                self._cur[symbol] = b
            b["h"] = max(b["h"], last)
            b["l"] = min(b["l"], last)
            b["c"] = last
            b["v"] += dv
        if done:
            self._save(symbol, done)

    def _save(self, symbol: str, b: Dict[str, Any]) -> None:
        try:
            with self._lock:
                self._db.execute("INSERT OR REPLACE INTO bars VALUES(?,?,?,?,?,?,?)",
                                 (symbol, b["t"], b["o"], b["h"], b["l"], b["c"], b["v"]))
                self._db.commit()
        except Exception:
            pass

    def flush_stale(self) -> None:
        m = _minute(time.time())
        with self._lock:
            old = [(s, b) for s, b in self._cur.items() if b["t"] != m]
            for s, _ in old:
                self._cur.pop(s, None)
        for s, b in old:
            self._save(s, b)

    def bars(self, symbol: str, frm: str = "", to: str = "", limit: int = 5000) -> List[Dict[str, Any]]:
        self.flush_stale()
        symbol = symbol.upper()
        q = "SELECT t,o,h,l,c,v FROM bars WHERE symbol=?"
        a: List[Any] = [symbol]
        if frm:
            q += " AND t>=?"; a.append(frm)
        if to:
            q += " AND t<=?"; a.append(to)
        q += " ORDER BY t LIMIT ?"; a.append(max(1, min(int(limit), 50000)))
        with self._lock:
            rows = self._db.execute(q, a).fetchall()
            cur = self._cur.get(symbol)
        out = [{"datetime": r[0], "open": r[1], "high": r[2], "low": r[3], "close": r[4], "volume": r[5]} for r in rows]
        if cur and (not to or cur["t"] <= to) and (not frm or cur["t"] >= frm):
            out.append({"datetime": cur["t"], "open": cur["o"], "high": cur["h"], "low": cur["l"],
                        "close": cur["c"], "volume": cur["v"]})
        return out

    def symbols(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._db.execute("SELECT symbol,count(*),min(t),max(t) FROM bars GROUP BY symbol ORDER BY symbol").fetchall()
        return [{"symbol": r[0], "bars": r[1], "first": r[2], "last": r[3]} for r in rows]


def bars_csv(rows: List[Dict[str, Any]]) -> str:
    s = io.StringIO()
    w = csv.writer(s, lineterminator="\n")
    w.writerow(["datetime", "open", "high", "low", "close", "volume"])
    for r in rows:
        w.writerow([r["datetime"], r["open"], r["high"], r["low"], r["close"], r["volume"]])
    return s.getvalue()
