"""قاعدة البيانات: الشموع، الإشارات، الموافقات، النتائج، وأوزان التعلم.

SQLite محلية بالكامل (لا تحتاج خادم). الجداول:
  candles_daily     شموع يومية لكل سهم
  candles_intraday  شموع لحظية (5m) لكل سهم
  signals           كل إشارة (مع بصمة منع التكرار) وحالتها ونتيجتها
  approvals         سجل الموافقات/الرفض (من التطبيق أو CLI)
  weights           أوزان المتعلم الذاتي
  universe_log      تاريخ تغيّر قائمة المكونات
  errors            سجل الأخطاء
  scans             لقطات المسح اليومي
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS candles_daily (
  ticker TEXT NOT NULL,
  date   TEXT NOT NULL,
  open   REAL, high REAL, low REAL, close REAL, volume REAL,
  source TEXT,
  PRIMARY KEY (ticker, date)
);

CREATE TABLE IF NOT EXISTS candles_intraday (
  ticker TEXT NOT NULL,
  ts     TEXT NOT NULL,
  open   REAL, high REAL, low REAL, close REAL, volume REAL,
  source TEXT,
  PRIMARY KEY (ticker, ts)
);

CREATE TABLE IF NOT EXISTS signals (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at   TEXT NOT NULL,
  session      TEXT,             -- جلسة الإشارة (التاريخ)
  ticker       TEXT NOT NULL,
  isin         TEXT,
  name_ar      TEXT,
  name_en      TEXT,
  direction    TEXT NOT NULL,    -- BUY | SELL
  status       TEXT NOT NULL,    -- pending | approved | rejected | executed | expired | cancelled
  entry_low    REAL, entry_high  REAL,
  target1      REAL, target2 REAL, stop REAL,
  rr           REAL,
  resistances  TEXT, supports   TEXT,
  note         TEXT,
  message      TEXT,
  score        REAL,
  tools        TEXT,
  fingerprint  TEXT UNIQUE,
  approved_at  TEXT, approved_by TEXT,
  rejected_at  TEXT, rejected_by TEXT, reject_reason TEXT,
  outcome      TEXT,             -- win | loss | expired | pending
  outcome_at   TEXT,
  exit_price   REAL, ret_pct REAL, bars_held INTEGER,
  input_bar_date TEXT,           -- تاريخ آخر شمعة استُخدمت فعلياً في التحليل
  fresh_block  TEXT,             -- سبب حجب الإشارة (بيانات قديمة) — NULL = سليمة
  fresh_override TEXT,           -- موافقة يدوية صريحة على تجاوز الحجب
  payload      TEXT
);
CREATE INDEX IF NOT EXISTS ix_signals_session ON signals(session);
CREATE INDEX IF NOT EXISTS ix_signals_status ON signals(status);

CREATE TABLE IF NOT EXISTS approvals (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  signal_id INTEGER NOT NULL,
  action    TEXT NOT NULL,        -- approve | reject
  by        TEXT,
  note      TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS weights (
  scope   TEXT NOT NULL,
  key     TEXT NOT NULL,
  weight  REAL NOT NULL,
  samples INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT,
  PRIMARY KEY (scope, key)
);

CREATE TABLE IF NOT EXISTS universe_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ticker TEXT NOT NULL,
  isin   TEXT,
  action TEXT NOT NULL,           -- added | removed | updated
  as_of  TEXT,
  source TEXT,
  created_at TEXT
);

CREATE TABLE IF NOT EXISTS errors (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  scope TEXT,
  message TEXT
);

CREATE TABLE IF NOT EXISTS orders (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  timestamp TEXT NOT NULL,
  signal_id INTEGER,
  ticker TEXT,
  direction TEXT,
  qty INTEGER,
  price REAL,
  value REAL,
  order_id TEXT,
  status TEXT,              -- submitted | rejected | filled | cancelled
  error TEXT,
  reason TEXT,
  realised_pnl REAL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_orders_ts ON orders(timestamp);

CREATE TABLE IF NOT EXISTS refresh_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  started_at    TEXT NOT NULL,
  completed_at  TEXT NOT NULL,
  session_date  TEXT,            -- آخر جلسة موجودة فعلاً في الشموع
  expected_session TEXT,         -- آخر جلسة متوقعة (أحد → خميس)
  complete      INTEGER NOT NULL DEFAULT 0,
  reason        TEXT,
  per_ticker    TEXT,            -- JSON: آخر شمعة لكل سهم
  source        TEXT
);

CREATE TABLE IF NOT EXISTS scans (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  scope TEXT,
  payload TEXT
);
"""


class Store:
    def __init__(self, path: Path | str):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()
        self._migrate()

    def _migrate(self) -> None:
        """ترقية قاعدة موجودة: إضافة أعمدة فحص الحداثة لو مش موجودة."""
        try:
            cols = {r[1] for r in self.conn.execute("PRAGMA table_info(signals)")}
            for name in ("input_bar_date", "fresh_block", "fresh_override"):
                if name not in cols:
                    self.conn.execute(f"ALTER TABLE signals ADD COLUMN {name} TEXT")
            self.conn.commit()
        except Exception:
            pass

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass

    # ------------------------------------------------------------------ #
    # الشموع
    # ------------------------------------------------------------------ #
    def upsert_daily(self, ticker: str, rows: Iterable[Sequence[Any]], source: str = "") -> int:
        cur = self.conn.cursor()
        data = [
            (ticker, str(r[0]), r[1], r[2], r[3], r[4], r[5], source)
            for r in rows
            if r[4] is not None
        ]
        cur.executemany(
            """INSERT INTO candles_daily (ticker,date,open,high,low,close,volume,source)
               VALUES (?,?,?,?,?,?,?,?)
               ON CONFLICT(ticker,date) DO UPDATE SET
                 open=excluded.open, high=excluded.high, low=excluded.low,
                 close=excluded.close, volume=excluded.volume, source=excluded.source""",
            data,
        )
        self.conn.commit()
        return len(data)

    def delete_daily_except_source(self, ticker: str, source: str) -> int:
        """يمسح شموع سهم جاية من مصدر قديم عشان يفضل مصدر واحد بس."""
        cur = self.conn.execute(
            "DELETE FROM candles_daily WHERE ticker=? AND source<>?", (ticker, source)
        )
        self.conn.commit()
        return cur.rowcount

    def upsert_intraday(self, ticker: str, rows: Iterable[Sequence[Any]], source: str = "") -> int:
        cur = self.conn.cursor()
        data = [
            (ticker, str(r[0]), r[1], r[2], r[3], r[4], r[5], source)
            for r in rows
            if r[4] is not None
        ]
        cur.executemany(
            """INSERT INTO candles_intraday (ticker,ts,open,high,low,close,volume,source)
               VALUES (?,?,?,?,?,?,?,?)
               ON CONFLICT(ticker,ts) DO UPDATE SET
                 open=excluded.open, high=excluded.high, low=excluded.low,
                 close=excluded.close, volume=excluded.volume, source=excluded.source""",
            data,
        )
        self.conn.commit()
        return len(data)

    def daily(self, ticker: str, limit: int = 400) -> List[Dict[str, Any]]:
        cur = self.conn.execute(
            "SELECT date,open,high,low,close,volume FROM candles_daily WHERE ticker=? "
            "ORDER BY date DESC LIMIT ?",
            (ticker, limit),
        )
        return [dict(r) for r in reversed(cur.fetchall())]

    def intraday(self, ticker: str, limit: int = 500) -> List[Dict[str, Any]]:
        cur = self.conn.execute(
            "SELECT ts,open,high,low,close,volume FROM candles_intraday WHERE ticker=? "
            "ORDER BY ts DESC LIMIT ?",
            (ticker, limit),
        )
        return [dict(r) for r in reversed(cur.fetchall())]

    def last_daily_date(self, ticker: str) -> Optional[str]:
        cur = self.conn.execute(
            "SELECT date FROM candles_daily WHERE ticker=? ORDER BY date DESC LIMIT 1", (ticker,)
        )
        row = cur.fetchone()
        return row["date"] if row else None

    # ------------------------------------------------------------------ #
    # الإشارات
    # ------------------------------------------------------------------ #
    def insert_signal(self, sig: Dict[str, Any]) -> Optional[int]:
        cols = [
            "created_at", "session", "ticker", "isin", "name_ar", "name_en", "direction",
            "status", "entry_low", "entry_high", "target1", "target2", "stop", "rr",
            "resistances", "supports", "note", "message", "score", "tools", "fingerprint",
            "outcome", "input_bar_date", "fresh_block", "fresh_override", "payload",
        ]
        vals = []
        for c in cols:
            v = sig.get(c)
            if isinstance(v, (list, dict)):
                v = json.dumps(v, ensure_ascii=False)
            vals.append(v)
        try:
            cur = self.conn.execute(
                f"INSERT INTO signals ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                vals,
            )
            self.conn.commit()
            return int(cur.lastrowid)
        except sqlite3.IntegrityError:
            return None  # بصمة مكررة

    def update_signal(self, signal_id: int, **fields) -> None:
        if not fields:
            return
        for k, v in fields.items():
            if isinstance(v, (list, dict)):
                v = json.dumps(v, ensure_ascii=False)
        sets = ", ".join(f"{k}=?" for k in fields)
        self.conn.execute(f"UPDATE signals SET {sets} WHERE id=?", list(fields.values()) + [signal_id])
        self.conn.commit()

    def get_signal(self, signal_id: int) -> Optional[Dict[str, Any]]:
        cur = self.conn.execute("SELECT * FROM signals WHERE id=?", (signal_id,))
        row = cur.fetchone()
        return dict(row) if row else None

    def signals(
        self,
        status: Optional[str] = None,
        ticker: Optional[str] = None,
        since: Optional[str] = None,
        session: Optional[str] = None,
        limit: int = 200,
    ) -> List[Dict[str, Any]]:
        q = "SELECT * FROM signals WHERE 1=1"
        args: List[Any] = []
        if status:
            q += " AND status=?"
            args.append(status)
        if ticker:
            q += " AND ticker=?"
            args.append(ticker)
        if since:
            q += " AND session>=?"
            args.append(since)
        if session:
            q += " AND session=?"
            args.append(session)
        q += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        return [dict(r) for r in self.conn.execute(q, args).fetchall()]

    def pending_signals(self) -> List[Dict[str, Any]]:
        return self.signals(status="pending")

    def record_approval(self, signal_id: int, action: str, by: str = "user", note: str = "") -> None:
        self.conn.execute(
            "INSERT INTO approvals (signal_id,action,by,note,created_at) VALUES (?,?,?,?,?)",
            (signal_id, action, by, note, time.strftime("%Y-%m-%d %H:%M:%S")),
        )
        self.conn.commit()

    # ------------------------------------------------------------------ #
    # الأوزان (المتعلم الذاتي)
    # ------------------------------------------------------------------ #
    def get_weights(self, scope: str) -> Dict[str, Dict[str, Any]]:
        cur = self.conn.execute("SELECT key,weight,samples FROM weights WHERE scope=?", (scope,))
        return {r["key"]: {"weight": r["weight"], "samples": r["samples"]} for r in cur.fetchall()}

    def set_weight(self, scope: str, key: str, weight: float, samples: int) -> None:
        self.conn.execute(
            """INSERT INTO weights (scope,key,weight,samples,updated_at) VALUES (?,?,?,?,?)
               ON CONFLICT(scope,key) DO UPDATE SET weight=excluded.weight,
               samples=excluded.samples, updated_at=excluded.updated_at""",
            (scope, key, weight, samples, time.strftime("%Y-%m-%d %H:%M:%S")),
        )
        self.conn.commit()

    # ------------------------------------------------------------------ #
    # أخطاء وسجلات
    # ------------------------------------------------------------------ #
    def log_error(self, scope: str, message: str) -> None:
        self.conn.execute(
            "INSERT INTO errors (ts,scope,message) VALUES (?,?,?)",
            (time.strftime("%Y-%m-%d %H:%M:%S"), scope, message[:2000]),
        )
        self.conn.commit()

    def log_universe(self, rows: Iterable[Dict[str, Any]], as_of: str, source: str) -> None:
        self.conn.executemany(
            "INSERT INTO universe_log (ticker,isin,action,as_of,source,created_at) VALUES (?,?,?,?,?,?)",
            [
                (r["ticker"], r.get("isin", ""), r.get("action", "updated"), as_of, source,
                 time.strftime("%Y-%m-%d %H:%M:%S"))
                for r in rows
            ],
        )
        self.conn.commit()

    def log_scan(self, scope: str, payload: Any) -> None:
        self.conn.execute(
            "INSERT INTO scans (ts,scope,payload) VALUES (?,?,?)",
            (time.strftime("%Y-%m-%d %H:%M:%S"), scope,
             json.dumps(payload, ensure_ascii=False)[:200000]),
        )
        self.conn.commit()

    # ------------------------------------------------------------------ #
    def stats(self) -> Dict[str, Any]:
        q = lambda sql: self.conn.execute(sql).fetchone()[0]  # noqa: E731
        total = q("SELECT COUNT(*) FROM signals")
        closed = q("SELECT COUNT(*) FROM signals WHERE outcome IN ('win','loss')")
        wins = q("SELECT COUNT(*) FROM signals WHERE outcome='win'")
        return {
            "total_signals": total,
            "closed": closed,
            "wins": wins,
            "win_rate": (wins / closed) if closed else None,
            "pending": q("SELECT COUNT(*) FROM signals WHERE status='pending'"),
            "approved": q("SELECT COUNT(*) FROM signals WHERE status IN ('approved','executed')"),
            "rejected": q("SELECT COUNT(*) FROM signals WHERE status='rejected'"),
        }
