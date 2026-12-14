"""خادم محلي يقدّم واجهة الروبوت + واجهة الأندرويد (API + ملفات الويب)."""

from __future__ import annotations

import json
import mimetypes
import queue
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import parse_qs, urlparse

from . import auto as auto_state
from .alerts.formatter import DISCLAIMER
from .analysis.engine import analyze
from .approvals import ApprovalDesk
from .clock import now_cairo
from .execution import available_cash
from .learning.online import OnlineLearner
from .mainapi import MainApi
from . import executor as executor_mod
from . import remote as remote_mod
from . import alarms as alarms_mod
from .prices import PriceStream
from .report import signal_stats
from .runner import Bot
from .session import SessionGuard
from .store import Store
from .universe import load_universe
from . import pnl as pnl_mod
import hmac
import os
import threading


def num_or_none(value: Any) -> Optional[float]:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except Exception:
        return None


def _safe_exc(exc: BaseException) -> str:
    """ تعقيم رسائل الأخطاء العامة قبل إرسالها للعميل (بدون أسرار/توكنات). """
    text = f"{type(exc).__name__}"
    msg = re.sub(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]+", "Bearer ***", str(exc))
    msg = re.sub(r"(?i)(api[_-]?key|secret|token|password)\s*[=:]\s*\S+", r"\1=***", msg)
    return f"{text}: {msg[:300]}"


class Api:
    """منطق الـAPI منفصل عن طبقة HTTP لسهولة الاختبار."""

    def __init__(self, bot: Bot, cfg, prices: Optional[PriceStream] = None):
        self.bot = bot
        self.cfg = cfg
        self.guard = SessionGuard(cfg.data)
        self.desk = ApprovalDesk(bot.store, bot.logger, float(cfg.get("approval.auto_expire_hours", 8)))
        self.learner = bot.learner
        self.prices = prices

    # ------------------------------------------------------------------ #
    # كاش قصير لقراءات الواجهة: التطبيق بيعمل refresh كل 30 ثانية وكل endpoint
    # بيسأل الوسيط. الكاش بيقلل نداءات الوسيط من غير ما يلمس مسارات التنفيذ
    # (التنفيذ بيقرأ طازج من الوسيط بـ fresh=True).
    UI_TTL = 60.0

    def _cached_ui(self, key: str, fn, ttl: Optional[float] = None):
        ttl = self.UI_TTL if ttl is None else ttl
        cache = self.__dict__.setdefault("_ui_cache", {})
        now = time.time()
        ts, val = cache.get(key, (0.0, None))
        if val is not None and (now - ts) < ttl:
            return val
        val = fn()
        cache[key] = (now, val)
        return val

    def status(self) -> Dict[str, Any]:
        now = now_cairo()
        state = self.guard.state(now)
        stocks, info = load_universe(self.cfg)
        fresh = {}
        for st in stocks:
            last = self.bot.store.last_daily_date(st.ticker)
            fresh[st.ticker] = last
        dates = [d for d in fresh.values() if d]
        return {
            "app": "محترف تداول EGX33 - الشريعة",
            "version": self.cfg.get("meta.version", "1.0.0"),
            "now_cairo": now.strftime("%Y-%m-%d %H:%M:%S"),
            "weekday": now.strftime("%A"),
            "market_state": state,
            "market_state_ar": self.guard.state_ar(now),
            "session_progress": round(self.guard.progress(now), 3),
            "universe": {
                "index": info.index,
                "index_name_ar": info.index_name_ar,
                "count": info.count,
                "as_of": info.as_of,
                "stale_days": info.stale_days,
                "source": info.source,
                "warnings": info.warnings,
            },
            "telegram": self.bot.telegram.status(),
            "data": {
                "provider": self.bot.history.name,
                "configured_provider": self.cfg.get("data.provider", "yahoo"),
                "latest_bar": max(dates) if dates else None,
                "oldest_bar": min(dates) if dates else None,
                "per_ticker": fresh,
            },
            "counts": self.bot.store.stats(),
            "scan": self._scan_readiness(),
            "disclaimer": DISCLAIMER,
        }

    def _scan_readiness(self) -> Dict[str, Any]:
        """هل المسح جاهز؟ (لو مش جاهز، السبب يتشاف في /api/status كمان)"""
        try:
            from . import freshness as _frs
            return _frs.ready_for_scan(self.bot.store,
                                       holidays=(self.cfg.get("session.holidays") or ()))
        except Exception as exc:
            return {"ok": False, "reason": "تعذر فحص جاهزية البيانات: %s" % exc}

    def signals(self, status: Optional[str] = None, limit: int = 100) -> Dict[str, Any]:
        rows = self.bot.store.signals(status=status, limit=limit)
        for r in rows:
            for key in ("resistances", "supports", "tools"):
                if isinstance(r.get(key), str):
                    try:
                        r[key] = json.loads(r[key])
                    except Exception:
                        pass
        return {"signals": rows}

    def approve(self, signal_id: int, by: str = "app",
                confirm: Optional[str] = None) -> Dict[str, Any]:
        res = self.desk.approve(signal_id, by=by)
        if res.get("ok"):
            res["execution"] = self.bot.execute_signal(signal_id, confirm=confirm)
            res["signal"] = self.bot.store.get_signal(signal_id)
        return res

    def reject(self, signal_id: int, by: str = "app", note: str = "") -> Dict[str, Any]:
        return self.desk.reject(signal_id, by=by, note=note)

    # ------------------------------------------------------------------ #
    # التنفيذ التلقائي (مفتاح من التطبيق)
    # ------------------------------------------------------------------ #
    def auto_status(self) -> Dict[str, Any]:
        st = auto_state.load(self.cfg)
        live = bool(self.cfg.get("execution.live", False))
        return {
            "ok": True,
            "enabled": bool(st.get("enabled")),
            "enabled_at": st.get("enabled_at"),
            "enabled_by": st.get("enabled_by"),
            "last_run": st.get("last_run"),
            "live": live,
            "broker": self.cfg.get("execution.broker", "paper"),
            "require_phrase_to_enable": True,
            "max_order_value": float(self.cfg.get("execution.max_order_value", 25_000)),
            "max_daily_orders": int(self.cfg.get("execution.max_daily_orders", 5)),
            "max_daily_loss": float(self.cfg.get("execution.max_daily_loss", 5_000)),
            "kill_switch": self.bot.policy.killed(),
            "note_ar": (
                "التنفيذ التلقائي مفعّل — البوت يفحص المحفظة والسهم والسعر قبل كل أمر."
                if st.get("enabled") else
                "التنفيذ التلقائي مقفول — كل أمر لازم يجي للتطبيق للموافقة."
            ),
        }

    def set_auto(self, enabled: bool, confirm: Optional[str] = None,
                 by: str = "app") -> Dict[str, Any]:
        err = auto_state.phrase_error(enabled, confirm)
        if err:
            return {"ok": False, "error": err}
        if enabled and not self.bot.policy.live:
            return {"ok": False, "error": "execution.live=false — لازم تفعل التنفيذ الحي أولاً"}
        if enabled and self.bot.policy.killed():
            return {"ok": False, "error": "مفتاح الإيقاف الطارئ مفعّل — مش ممكن التفعيل"}
        st = auto_state.set_enabled(self.cfg, enabled, by=by)
        return {
            "ok": True,
            "enabled": bool(st.get("enabled")),
            "enabled_at": st.get("enabled_at"),
            "enabled_by": st.get("enabled_by"),
            "note_ar": ("تم تفعيل التنفيذ التلقائي." if enabled else
                        "تم إلغاء التنفيذ التلقائي — الأوامر ترجع للموافقة في التطبيق."),
        }

    def run_auto_now(self) -> Dict[str, Any]:
        return self.bot.run_auto()

    # ------------------------------------------------------------------ #
    # P&L / trade log
    # ------------------------------------------------------------------ #
    def pnl(self) -> Dict[str, Any]:
        try:
            pnl_mod.snapshot(self.bot.store, self.bot.broker)
        except Exception:
            pass
        return {
            "ok": True,
            "returns": pnl_mod.returns(self.bot.store),
            "stocks": pnl_mod.per_stock(self.bot.broker),
        }

    def trades(self, limit: int = 200) -> Dict[str, Any]:
        return {"ok": True, "trades": pnl_mod.trade_log(self.bot.store, limit),
                "broker": self.broker_orders()}

    # ------------------------------------------------------------------ #
    # أسهم التركيز / القرب من نقطة صفقة
    # ------------------------------------------------------------------ #
    def watchlist(self, limit: int = 50) -> Dict[str, Any]:
        """الأسهم اللي البوت مركّز عليها: إشارات مفتوحة + قرب الدخول/الوقف/الهدف."""
        rows = self.bot.store.signals(status=None, limit=150)
        price_map: Dict[str, Dict[str, Any]] = {}
        if self.prices is not None:
            try:
                for r in self.prices.snapshot(limit=600)["stocks"]:
                    price_map[str(r.get("symbol") or "").upper()] = r
            except Exception:
                price_map = {}

        out: List[Dict[str, Any]] = []
        for r in rows:
            status = str(r.get("status") or "").lower()
            if status not in ("pending", "approved"):
                continue
            ticker = str(r.get("ticker") or "").upper()
            entry = r.get("entry_ref")
            if entry is None:
                lo, hi = num_or_none(r.get("entry_low")), num_or_none(r.get("entry_high"))
                entry = ((lo + hi) / 2) if (lo is not None and hi is not None) else (lo or hi)
            last_row = price_map.get(ticker) or {}
            last = num_or_none(last_row.get("last"))
            if last is None:
                last = num_or_none(r.get("last_close"))
            if entry is None or last is None or not entry:
                continue
            dist = (float(last) / float(entry) - 1.0) * 100
            stop, target = num_or_none(r.get("stop")), num_or_none(r.get("target1"))
            near = "قرب الدخول" if abs(dist) <= 1.5 else (
                "فوق الدخول" if dist > 1.5 else "تحت الدخول")
            if stop is not None and abs(float(last) / float(stop) - 1.0) <= 0.01:
                near = "قرب الوقف"
            if target is not None and abs(float(last) / float(target) - 1.0) <= 0.01:
                near = "قرب الهدف"
            out.append({
                "id": r.get("id"),
                "ticker": ticker,
                "name_ar": r.get("name_ar"),
                "direction": str(r.get("direction") or "").upper(),
                "status": status,
                "score": num_or_none(r.get("score")),
                "entry": round(float(entry), 4),
                "entry_low": num_or_none(r.get("entry_low")),
                "entry_high": num_or_none(r.get("entry_high")),
                "stop": stop,
                "target1": target,
                "last": round(float(last), 4),
                "distance_pct": round(dist, 2),
                "near": near,
                "live": bool(last_row.get("last")),
            })
        out.sort(key=lambda x: (abs(x.get("distance_pct") or 999),
                                -(x.get("score") or 0)))
        return {
            "ok": True,
            "count": len(out[:max(1, min(int(limit), 150))]),
            "source": "signals+live-prices",
            "watchlist": out[:max(1, min(int(limit), 150))],
            "note_ar": "مرتّبة حسب قرب السعر من نقطة الدخول/الوقف/الهدف.",
        }

    def prices_snapshot(self, limit: int = 600, search: str = "") -> Dict[str, Any]:
        if self.prices is None:
            return {"ok": False, "error": "بث الأسعار غير متاح على هذا السيرفر"}
        return self.prices.snapshot(limit=limit, search=search)

    def chart(self, symbol: str, period: str = "day", days: int = 365) -> Dict[str, Any]:
        symbol = (symbol or "").strip().upper()
        if not symbol or not symbol.replace(".", "").replace("_", "").isalnum() or len(symbol) > 12:
            return {"ok": False, "error": "رمز السهم غير صالح"}
        period = period if period in ("day", "week", "month") else "day"
        try:
            days = max(30, min(int(days), 3650))
        except Exception:
            days = 365
        fn = getattr(self.bot.broker, "candles", None)
        if fn is None:
            return {"ok": False, "error": "الشموع متاحة فقط مع وسيط Younit"}
        key = "chart:%s:%s:%d" % (symbol, period, days)
        now = time.time()
        cache = getattr(self, "_chart_cache", None)
        if cache is None:
            cache = self._chart_cache = {}
        hit = cache.get(key)
        if hit and now - hit[0] < 300:
            return hit[1]
        from datetime import timedelta
        end = now_cairo()
        start = end - timedelta(days=days)
        res = fn(symbol, period, start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d"))
        if res.get("ok"):
            res = {"ok": True, "symbol": symbol, "period": period, "source": "Younit",
                   "candles": res.get("candles") or []}
            cache[key] = (now, res)
        return res

    def scan(self) -> Dict[str, Any]:
        state = self.guard.state()
        allow_anytime = bool(self.cfg.get("approval.allow_scan_anytime", False))
        if state != "open" and not allow_anytime:
            return {
                "ok": False,
                "market_state": state,
                "market_state_ar": self.guard.state_ar(),
                "allow_scan_anytime": allow_anytime,
                "error": f"السوق {self.guard.state_ar()} — المسح متاح أثناء الجلسة فقط "
                         "(يمكن تفعيل approval.allow_scan_anytime للمسح خارج الجلسة)",
            }
        res = self.bot.scan()
        return {"ok": True, "market_state": state, "allow_scan_anytime": allow_anytime, **res}

    def analyze_ticker(self, ticker: str) -> Dict[str, Any]:
        ticker = (ticker or "").strip().upper()
        if not ticker:
            return {"ok": False, "error": "أدخل رمز السهم (ticker)"}
        if not ticker.replace(".", "").isalnum():
            return {"ok": False, "ticker": ticker, "error": "رمز السهم غير صالح"}
        candles = self.bot.candles(ticker)
        if len(candles) < 60:
            return {"ok": False, "ticker": ticker,
                    "error": f"بيانات غير كافية لـ {ticker} (متاح {len(candles)} شمعة، المطلوب 60)"}
        stocks, _ = load_universe(self.cfg)
        name = next((s.name_ar for s in stocks if s.ticker == ticker), ticker)
        a = analyze(candles, ticker=ticker, name_ar=name, cfg=self.cfg.data)
        return {"ok": True, "ticker": ticker, "analysis": a.to_dict()}

    # ------------------------------------------------------------------ #
    # قراءة فقط: الحساب / المراكز / الأوامر
    # ------------------------------------------------------------------ #
    @staticmethod
    def _broker_name(broker: Any) -> str:
        if broker is None:
            return "none"
        return str(getattr(broker, "name", type(broker).__name__))

    def account(self) -> Dict[str, Any]:
        """ملخص الحساب من وسيط Younit (قراءة فقط) أو توضيح عدم التوفر."""
        broker = getattr(self.bot, "broker", None)
        broker_name = self._broker_name(broker)
        method = "younit.Client.portfolio"
        note = ("الرصيد/النقدية/حقوق الملكية متاحة فقط لو الوسيط Younit والـSDK مثبت "
                "وبيانات الاعتماد صحيحة. لا تُعاد أي مفاتيح أو توكنات.")
        unavailable: Dict[str, Any] = {
            "ok": False,
            "available": False,
            "mode": "unavailable",
            "broker": broker_name,
            "method": method,
            "account": {"name": None, "investor_code": None},
            "balance": {
                "cash": None, "holdings_value": None, "equity": None,
                "realized_pnl": None, "unrealized_pnl": None,
                "profit_or_loss": None, "unrealized_pnl_pct": None, "currency": None,
            },
            "warnings": [],
            "as_of": now_cairo().strftime("%Y-%m-%d %H:%M:%S"),
            "error": "",
            "note_ar": note,
        }
        fn = getattr(broker, "account_summary", None)
        if not callable(fn):
            unavailable["error"] = (
                f"الوسيط الحالي ({broker_name}) لا يدعم قراءة الحساب — "
                "استخدم execution.broker=younit مع younit-sdk."
            )
            return unavailable
        try:
            res = fn()
        except Exception as exc:
            unavailable["error"] = f"{type(exc).__name__}: تعذّر قراءة الحساب من الوسيط"
            return unavailable
        if not isinstance(res, dict):
            unavailable["error"] = "استجابة غير صالحة من وسيط الحساب"
            return unavailable
        if not res.get("ok"):
            unavailable["method"] = str(res.get("method") or method)
            unavailable["error"] = str(res.get("error") or "تعذّر قراءة الحساب من الوسيط")
            return unavailable
        return {
            "ok": True,
            "available": True,
            "mode": str(res.get("mode") or "read-only"),
            "broker": broker_name,
            "method": str(res.get("method") or method),
            "account": res.get("account") or unavailable["account"],
            "balance": res.get("balance") or unavailable["balance"],
            "warnings": res.get("warnings") or [],
            "as_of": now_cairo().strftime("%Y-%m-%d %H:%M:%S"),
            "error": None,
            "note_ar": note,
        }

    def portfolio(self) -> Dict[str, Any]:
        """المراكز/الحيازات من وسيط Younit (قراءة فقط) أو توضيح عدم التوفر."""
        broker = getattr(self.bot, "broker", None)
        broker_name = self._broker_name(broker)
        method = "younit.Client.positions"
        note = ("الحيازات متاحة فقط لو الوسيط Younit والـSDK مثبت وبيانات الاعتماد صحيحة. "
                "لا تُعاد أي مفاتيح أو توكنات.")
        unavailable: Dict[str, Any] = {
            "ok": False,
            "available": False,
            "mode": "unavailable",
            "broker": broker_name,
            "method": method,
            "count": 0,
            "total_value": None,
            "positions": [],
            "as_of": now_cairo().strftime("%Y-%m-%d %H:%M:%S"),
            "error": "",
            "note_ar": note,
        }
        fn = getattr(broker, "holdings", None)
        if not callable(fn):
            unavailable["error"] = (
                f"الوسيط الحالي ({broker_name}) لا يدعم قراءة المراكز — "
                "استخدم execution.broker=younit مع younit-sdk."
            )
            return unavailable
        try:
            res = fn()
        except Exception as exc:
            unavailable["error"] = f"{type(exc).__name__}: تعذّر قراءة المراكز من الوسيط"
            return unavailable
        if not isinstance(res, dict):
            unavailable["error"] = "استجابة غير صالحة من وسيط المراكز"
            return unavailable
        if not res.get("ok"):
            unavailable["method"] = str(res.get("method") or method)
            unavailable["error"] = str(res.get("error") or "تعذّر قراءة المراكز من الوسيط")
            return unavailable
        return {
            "ok": True,
            "available": True,
            "mode": str(res.get("mode") or "read-only"),
            "broker": broker_name,
            "method": str(res.get("method") or method),
            "count": int(res.get("count") or 0),
            "total_value": res.get("total_value"),
            "positions": res.get("positions") or [],
            "as_of": now_cairo().strftime("%Y-%m-%d %H:%M:%S"),
            "error": None,
            "note_ar": note,
        }

    def funds(self) -> Dict[str, Any]:
        """صناديق الحساب (قراءة فقط)."""
        fn = getattr(getattr(self.bot, "broker", None), "funds", None)
        out: Dict[str, Any] = {"ok": False, "available": False, "positions": [], "orders": [],
                               "count": 0, "total_value": None, "error": "الوسيط لا يدعم الصناديق",
                               "as_of": now_cairo().strftime("%Y-%m-%d %H:%M:%S")}
        if not callable(fn):
            return out
        try:
            res = fn()
        except Exception as exc:
            out["error"] = f"{type(exc).__name__}: تعذّر قراءة الصناديق"
            return out
        if not isinstance(res, dict):
            return out
        res = dict(res)
        res["available"] = bool(res.get("ok"))
        res["as_of"] = out["as_of"]
        return res

    def broker_orders(self) -> Dict[str, Any]:
        """أوامر الوسيط الحالية — استعلام قراءة فقط، لا إرسال."""
        broker = getattr(self.bot, "broker", None)
        broker_name = self._broker_name(broker)
        method = "younit.Client.list_orders"
        note = ("استعلام قراءة فقط لأوامر الوسيط (list_orders) — لا يتم إرسال أي أمر. "
                "متاح فقط لو الوسيط Younit والـSDK مثبت.")
        unavailable: Dict[str, Any] = {
            "ok": False,
            "available": False,
            "mode": "unavailable",
            "broker": broker_name,
            "method": method,
            "count": 0,
            "orders": [],
            "as_of": now_cairo().strftime("%Y-%m-%d %H:%M:%S"),
            "error": "",
            "note_ar": note,
        }
        fn = getattr(broker, "orders", None)
        if not callable(fn):
            unavailable["error"] = (
                f"الوسيط الحالي ({broker_name}) لا يدعم قراءة الأوامر — "
                "استخدم execution.broker=younit مع younit-sdk."
            )
            return unavailable
        try:
            res = fn()
        except Exception as exc:
            unavailable["error"] = f"{type(exc).__name__}: تعذّر قراءة أوامر الوسيط"
            return unavailable
        if not isinstance(res, dict):
            unavailable["error"] = "استجابة غير صالحة من وسيط الأوامر"
            return unavailable
        if not res.get("ok"):
            unavailable["method"] = str(res.get("method") or method)
            unavailable["error"] = str(res.get("error") or "تعذّر قراءة أوامر الوسيط")
            return unavailable
        return {
            "ok": True,
            "available": True,
            "mode": str(res.get("mode") or "read-only"),
            "broker": broker_name,
            "method": str(res.get("method") or method),
            "count": int(res.get("count") or 0),
            "orders": res.get("orders") or [],
            "as_of": now_cairo().strftime("%Y-%m-%d %H:%M:%S"),
            "error": None,
            "note_ar": note,
        }

    def _outbox_recent(self, limit: int = 5) -> list[Dict[str, Any]]:
        """أحدث ملفات outbox (أسماء/أحجام فقط — بدون محتوى)."""
        out: list[Dict[str, Any]] = []
        try:
            folder = self.cfg.path_for("outbox_dir")
            files = sorted(
                (p for p in folder.glob("outbox-*.txt") if p.is_file()),
                key=lambda p: p.stat().st_mtime, reverse=True,
            )[:max(1, limit)]
            for p in files:
                st = p.stat()
                out.append({
                    "file": p.name,
                    "size": st.st_size,
                    "mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)),
                })
        except Exception:
            pass
        return out

    def _execution_log(self, limit: int = 20) -> list[Dict[str, Any]]:
        """سجل محاولات التنفيذ (نجح/فشل) — للعلامات ✅/❌ في التطبيق."""
        try:
            rows = self.bot.store.conn.execute(
                "SELECT id, timestamp, signal_id, ticker, direction, qty, price, value, "
                "order_id, status, error, reason FROM orders ORDER BY id DESC LIMIT ?",
                (max(1, min(int(limit), 50)),),
            ).fetchall()
            return [dict(r) for r in rows]
        except Exception:
            return []

    def intended_orders(self, limit: int = 200) -> Dict[str, Any]:
        """الأوامر التي يريد البوت تنفيذها من جدول signals المحلي (بدون إرسال)."""
        try:
            limit = int(limit)
        except Exception:
            limit = 200
        limit = max(1, min(limit, 500))
        # نجيب الحالتين باستعلامين منفصلين عشان ما نضيّعش أوامر قديمة
        # بسبب إشارات مرفوضة/منفّذة أحدث.
        rows: list[Dict[str, Any]] = []
        seen_ids: set[Any] = set()
        for status_filter in ("pending", "approved"):
            for r in self.bot.store.signals(status=status_filter, limit=limit):
                if r.get("id") in seen_ids:
                    continue
                seen_ids.add(r.get("id"))
                rows.append(r)
        from .ranking import rank as _rank, allocate as _alloc
        rows = [r for r in rows if str(r.get("status") or "").lower() in ("pending", "approved")]
        # (c) pending signals from a previous trading day are stale (limit price is from an older session)
        try:
            _today = now_cairo().strftime("%Y-%m-%d")
            _keep = []
            for r in rows:
                if (str(r.get("status") or "").lower() in ("pending", "approved")
                        and str(r.get("created_at") or "")[:10] and str(r.get("created_at"))[:10] < _today):
                    try:
                        self.bot.store.update_signal(
                            r.get("id"), status="expired",
                            reject_reason="إشارة من يوم سابق - انتهت تلقائياً")
                    except Exception:
                        pass
                    continue
                _keep.append(r)
            rows = _keep
        except Exception:
            pass
        # (a) SELL for a stock not held is information only (no approve/reject, no short selling on EGX)
        held_map: Dict[str, int] = {}
        held_ok = False
        try:
            _h = self.bot.broker.holdings()
            if isinstance(_h, dict) and _h.get("ok"):
                held_ok = True
                for _p in _h.get("positions") or []:
                    _t = str(_p.get("ticker") or _p.get("symbol") or "").upper()
                    held_map[_t] = held_map.get(_t, 0) + int(float(_p.get("sellable_qty") or _p.get("quantity") or 0))
        except Exception:
            held_ok = False
        rows = _rank(rows)
        cash_now = None
        try:
            _a = self.bot.broker.account_summary()
            if _a.get("ok") and _a.get("available"):
                cash_now = available_cash(_a.get("balance") or {})
        except Exception:
            cash_now = None
        plan = _alloc(rows, cash_now, self.bot.policy)
        orders: list[Dict[str, Any]] = []
        for r in rows:
            status = str(r.get("status") or "").lower()
            if status not in ("pending", "approved"):
                continue
            payload: Dict[str, Any] = {}
            raw = r.get("payload")
            if isinstance(raw, dict):
                payload = raw
            elif isinstance(raw, str) and raw:
                try:
                    parsed = json.loads(raw)
                    payload = parsed if isinstance(parsed, dict) else {}
                except Exception:
                    payload = {}
            pos = payload.get("position") if isinstance(payload.get("position"), dict) else {}
            entry = payload.get("entry_ref") or r.get("entry_high") or r.get("entry_low")
            direction = str(r.get("direction") or "").upper()
            side = ("buy" if direction == "BUY" else
                    "sell" if direction == "SELL" else direction.lower())
            # (b) show the size that will actually be sent (caps / cash / holdings)
            _shares = pos.get("shares")
            _value = pos.get("value")
            _note = (plan.get(int(r.get("id") or 0)) or {}).get("note")
            try:
                _px = float(entry or 0)
                _want = int(float(_shares or 0))
                if _px > 0 and _want > 0:
                    if direction == "SELL":
                        _n = min(_want, held_map.get(str(r.get("ticker") or "").upper(), 0))
                        _note = "بيع من حيازتك فقط (الكمية = المتاح للبيع)"
                        if _n < 1:
                            _n = _want  # info only: show the raw signal size
                            _note = "إشارة فقط (السهم مش في المحفظة)"
                    else:
                        _caps = [_want]
                        _mv = float(getattr(self.bot.policy, "max_order_value", 0) or 0)
                        if _mv > 0:
                            _caps.append(int(_mv // _px))
                        if cash_now is not None:
                            _caps.append(int(cash_now // _px))
                            _caps.append(int(cash_now * float(getattr(self.bot.policy, "max_position_pct", 100) or 100) / 100.0 // _px))
                        _n = max(0, min(_caps))
                    if _n != _want:
                        _shares, _value = _n, round(_n * _px, 2)
            except Exception:
                pass
            _info_only = bool(direction == "SELL"
                              and (not held_ok or held_map.get(str(r.get("ticker") or "").upper(), 0) < 1))
            if _info_only:
                _note = "إشارة فقط (السهم مش في المحفظة)"
            orders.append({
                "info_only": _info_only,
                "id": r.get("id"),
                "ticker": r.get("ticker"),
                "name_ar": r.get("name_ar"),
                "side": side,
                "direction": direction,
                "entry": entry,
                "entry_low": r.get("entry_low"),
                "entry_high": r.get("entry_high"),
                "stop": r.get("stop"),
                "target": r.get("target1"),
                "target1": r.get("target1"),
                "target2": r.get("target2"),
                "score": r.get("score"),
                "status": status,
                "rr": r.get("rr"),
                "shares": _shares,
                "value": _value,
                "created_at": r.get("created_at"),
                "session": r.get("session"),
                "note": r.get("note"),
                "rank": r.get("rank"),
                "liquidity": (r.get("rank_info") or {}).get("adtv"),
                "fund": (plan.get(int(r.get("id") or 0)) or {}).get("fund"),
                "fund_shares": (plan.get(int(r.get("id") or 0)) or {}).get("shares"),
                "rank_note_ar": _note,
            })
        pending = sum(1 for o in orders if o["status"] == "pending")
        approved = sum(1 for o in orders if o["status"] == "approved")
        live = bool(self.cfg.get("execution.live", False))
        require_confirm = bool(self.cfg.get("execution.require_live_confirm", True))
        if live:
            note = ("وضع حي: الموافقة تُرسل أمراً حقيقياً إلى الوسيط "
                    "(مطلوب تأكيد بكلمة LIVE).")
        else:
            note = "عرض فقط — الإرسال الحقيقي مقفول (execution.live=false)."
        return {
            "ok": True,
            "source": "signals+outbox",
            "count": len(orders),
            "counts": {"pending": pending, "approved": approved},
            "orders": orders,
            "execution": {
                "live": live,
                "broker": self.cfg.get("execution.broker", "paper"),
                "dry_run": not live,
                "can_submit": live,
                "require_live_confirm": require_confirm,
                "note_ar": note,
            },
            "execution_log": self._execution_log(limit=20),
            "outbox_recent": self._outbox_recent(),
            "note_ar": ("الأوامر مستخرجة من جدول signals المحلي (نفس مصدر ملفات outbox). "
                        + ("تُنفَّذ فقط بعد موافقتك وتأكيد LIVE." if live else "لم يُرسل أي أمر.")),
        }

    def universe(self) -> Dict[str, Any]:
        stocks, info = load_universe(self.cfg)
        return {
            "as_of": info.as_of,
            "source": info.source,
            "count": len(stocks),
            "stocks": [
                {"ticker": s.ticker, "name_ar": s.name_ar, "name_en": s.name_en,
                 "sector": s.sector_ar, "isin": s.isin,
                 "last_bar": self.bot.store.last_daily_date(s.ticker)}
                for s in stocks
            ],
        }

    def performance(self) -> Dict[str, Any]:
        stats = signal_stats(self.bot.store)
        return {
            "signals": stats,
            "learning": self.learner.report(),
            "session": self.guard.state_ar(),
        }


def local_ips() -> list[str]:
    """عناوين IP المحلية للجهاز — انسخ واحد منها في التطبيق."""
    ips: set[str] = set()
    try:
        import socket
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ips.add(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    try:
        import subprocess
        out = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=3).stdout
        for ip in out.split():
            if ip.count(".") == 3 and not ip.startswith("127."):
                ips.add(ip)
    except Exception:
        pass
    ips.add("127.0.0.1")
    return sorted(ips)


def make_handler(api: Api, web_dir: Path):
    main_api = MainApi(api)

    class Handler(BaseHTTPRequestHandler):
        server_version = "EGX33Bot/1.0"

        def log_message(self, fmt, *args):  # quieter logs
            if api.bot.logger:
                api.bot.logger.debug("HTTP %s", fmt % args)

        # ---------------------------------------------------------------- #
        # أمان CORS: ما نسمحش لموقع على الإنترنت يطلب الـAPI المحلي
        # (ممكن يوافق على إشارة ويشغّل أمر حقيقي). المسموح:
        #   · نفس الأصل (الواجهة اللي بيقدّمها السيرفر نفسه)
        #   · localhost / 127.0.0.1
        #   · null (صفحة ملف محلي — زي فايل HTML مفتوح من الديسك)
        #   · بدون Origin أصلاً (تطبيق أندرويد / سطر الأوامر)
        # ---------------------------------------------------------------- #
        def _origin_state(self) -> str:
            """يرجع: allowed | none | blocked"""
            origin = (self.headers.get("Origin") or "").strip()
            if not origin:
                return "none"
            if origin.lower() == "null":
                return "allowed"
            host = (self.headers.get("Host") or "").strip()
            try:
                netloc = urlparse(origin).netloc
            except Exception:
                return "blocked"
            if netloc and netloc == host:
                return "allowed"
            try:
                hostname = (urlparse(origin).hostname or "").lower()
            except Exception:
                hostname = ""
            if hostname in ("127.0.0.1", "localhost", "::1"):
                return "allowed"
            return "blocked"

        def _cors_headers(self, state: str) -> None:
            origin = (self.headers.get("Origin") or "").strip()
            if state == "allowed" and origin and origin.lower() != "null":
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
            elif state == "allowed" and origin.lower() == "null":
                self.send_header("Access-Control-Allow-Origin", "null")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-API-Token")
            self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")

        def _authorized(self) -> bool:
            tok = os.environ.get("EGX33_API_TOKEN", "")
            if not tok:
                return False
            given = self.headers.get("X-API-Token", "")
            return hmac.compare_digest(given.encode("utf-8"), tok.encode("utf-8"))

        def _gate(self, path: str) -> bool:
            """True when the request may continue. Everything under /api needs the token
            except /api/health. If the server has no token configured it refuses (fail closed)."""
            if not path.startswith("/api/") or path == "/api/health":
                return True
            if path.startswith("/api/executor"):
                from . import executor as _ex
                if path == "/api/executor/status":
                    if self._authorized() or _ex.token_ok(self.headers.get("X-Executor-Token", "")):
                        return True
                    self._json({"ok": False, "error": "unauthorized"}, 401)
                    return False
                if not _ex.configured():
                    self._json({"ok": False, "error": "executor endpoint not configured"}, 503)
                    return False
                if not _ex.token_ok(self.headers.get("X-Executor-Token", "")):
                    self._json({"ok": False, "error": "unauthorized"}, 401)
                    return False
                return True
            if path.startswith("/api/remote"):
                from . import remote as _rm
                if path == "/api/remote/status":
                    if self._authorized() or _rm.token_ok(self.headers.get("X-Remote-Token", "")):
                        return True
                    self._json({"ok": False, "error": "unauthorized"}, 401)
                    return False
                if not _rm.configured():
                    self._json({"ok": False, "error": "remote endpoint not configured"}, 503)
                    return False
                if path == "/api/remote/enqueue":
                    # الطابور بيتكتب بالتوكن بتاع التطبيق، مش بتوكن الجهاز
                    if not self._authorized():
                        self._json({"ok": False, "error": "unauthorized"}, 401)
                        return False
                    return True
                if not _rm.token_ok(self.headers.get("X-Remote-Token", "")):
                    self._json({"ok": False, "error": "unauthorized"}, 401)
                    return False
                return True
            if path.startswith("/api/alarms"):
                if not alarms_mod.configured():
                    self._json({"ok": False, "error": "alarm endpoint not configured"}, 503)
                    return False
                given = self.headers.get("X-Alarm-Token", "")
                if not given:
                    ah = self.headers.get("Authorization", "")
                    given = ah[7:] if ah.lower().startswith("bearer ") else ""
                if not alarms_mod.token_ok(given):
                    self._json({"ok": False, "error": "unauthorized"}, 401)
                    return False
                if not alarms_mod.rate_ok():
                    self._json({"ok": False, "error": "rate limited"}, 429)
                    return False
                return True
            if path.startswith("/api/md/") or path == "/api/md":
                from . import marketdata as _md
                if not _md.configured():
                    self._json({"ok": False, "error": "market data not configured"}, 503)
                    return False
                given = self.headers.get("X-MD-Token", "")
                if not given:
                    ah = self.headers.get("Authorization", "")
                    given = ah[7:] if ah.lower().startswith("bearer ") else ""
                if not _md.token_ok(given):
                    self._json({"ok": False, "error": "unauthorized"}, 401)
                    return False
                if not _md.rate_ok():
                    self._json({"ok": False, "error": "rate limited (60/min)"}, 429)
                    return False
                return True
            if path.startswith("/api/main/") or path == "/api/main":
                # separate secret, valid only here (the app token does not open this)
                mt = os.environ.get("EGX33_MAIN_TOKEN", "")
                if not mt:
                    self._json({"ok": False, "error": "main endpoint not configured"}, 503)
                    return False
                given = self.headers.get("X-Main-Token", "")
                if not hmac.compare_digest(given.encode("utf-8"), mt.encode("utf-8")):
                    self._json({"ok": False, "error": "unauthorized"}, 401)
                    return False
                if not main_api.rate_ok():
                    self._json({"ok": False, "error": "rate limited"}, 429)
                    return False
                return True
            if not os.environ.get("EGX33_API_TOKEN", ""):
                self._json({"ok": False, "error": "server token not configured"}, 503)
                return False
            if not self._authorized():
                self._json({"ok": False, "error": "unauthorized"}, 401)
                return False
            return True

        # ---------------------------------------------------------------- #
        def _json(self, payload: Dict[str, Any], code: int = 200) -> None:
            body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
            state = self._origin_state()
            if state == "blocked":
                code = 403 if code == 200 else code
                body = json.dumps(
                    {"ok": False, "error": "طلب من مصدر خارجي غير مسموح (CORS) — "
                                          "شغّل الواجهة من السيرفر نفسه: http://127.0.0.1:%d/"
                                          % int(self.server.server_address[1])},
                    ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self._cors_headers(state)
            self.end_headers()
            self.wfile.write(body)

        def _sse(self, api: "Api") -> None:
            """اتصال مفتوح (SSE) للأسعار اللحظية — حدث snapshot ثم تحديثات."""
            sid, q = api.prices.subscribe()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-store")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self._cors_headers(self._origin_state())
            self.end_headers()

            def send(event: str, payload: Any) -> bool:
                try:
                    chunk = (f"event: {event}\ndata: "
                             + json.dumps(payload, ensure_ascii=False, default=str)
                             + "\n\n").encode("utf-8")
                    self.wfile.write(chunk)
                    self.wfile.flush()
                    return True
                except Exception:
                    return False

            try:
                snap = api.prices.snapshot(limit=600)
                if not send("snapshot", {"stocks": snap.get("stocks", []),
                                         "connected": snap.get("connected"),
                                         "total": snap.get("total")}):
                    return
                while True:
                    try:
                        event = q.get(timeout=15)
                        if not send("price", event):
                            break
                    except queue.Empty:
                        try:
                            self.wfile.write(b": ping\n\n")
                            self.wfile.flush()
                        except Exception:
                            break
            except Exception:
                pass
            finally:
                api.prices.unsubscribe(sid)
                self.close_connection = True

        def _md(self, api, sub, q) -> None:
            from . import marketdata as _md
            rec = getattr(api.prices, "recorder", None) if api.prices else None
            if api.prices is None or rec is None:
                return self._json({"ok": False, "error": "market data unavailable"}, 503)
            if sub == "quotes":
                syms = [x.strip().upper() for x in (q.get("symbols") or [""])[0].split(",") if x.strip()]
                snap = api.prices.snapshot(limit=600)
                keep = ("symbol", "name", "last", "bid", "ask", "change_pct", "volume", "open", "high", "low", "ref", "updated")
                rows = [{k: r.get(k) for k in keep} for r in snap.get("stocks", [])
                        if not syms or str(r.get("symbol", "")).upper() in syms]
                return self._json({"ok": True, "connected": snap.get("connected"), "count": len(rows),
                                   "time_cairo": now_cairo().strftime("%Y-%m-%d %H:%M:%S"), "quotes": rows})
            if sub == "symbols":
                return self._json({"ok": True, "symbols": rec.symbols()})
            if sub == "bars":
                sym = (q.get("symbol") or [""])[0].strip().upper()
                if not sym:
                    return self._json({"ok": False, "error": "symbol required"}, 400)
                rows = rec.bars(sym, (q.get("from") or [""])[0], (q.get("to") or [""])[0],
                                int((q.get("limit") or [5000])[0]))
                if (q.get("format") or ["json"])[0].lower() == "csv":
                    body = _md.bars_csv(rows).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/csv; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                return self._json({"ok": True, "symbol": sym, "tz": "Africa/Cairo", "count": len(rows), "bars": rows})
            if sub == "history":
                sym = (q.get("symbol") or [""])[0].strip().upper()
                if not sym or not sym.replace(".", "").replace("_", "").isalnum() or len(sym) > 12:
                    return self._json({"ok": False, "error": "symbol required"}, 400)
                per = (q.get("period") or ["day"])[0].lower()
                if per not in ("day", "week", "month", "year"):
                    return self._json({"ok": False, "error": "period: day|week|month|year"}, 400)
                frm = (q.get("from") or ["2000-01-01"])[0]
                to = (q.get("to") or [now_cairo().strftime("%Y-%m-%d")])[0]
                fn = getattr(api.bot.broker, "candles", None)
                if fn is None:
                    return self._json({"ok": False, "error": "history unavailable"}, 503)
                res = fn(sym, per.capitalize(), frm, to)
                if not res.get("ok"):
                    return self._json({"ok": False, "error": "history read failed"}, 502)
                rows = [{"datetime": c["t"], "open": c["o"], "high": c["h"], "low": c["l"],
                         "close": c["c"], "volume": c["v"]} for c in res.get("candles") or []]
                if (q.get("format") or ["json"])[0].lower() == "csv":
                    body = _md.bars_csv(rows).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/csv; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                return self._json({"ok": True, "symbol": sym, "period": per, "source": "Younit",
                                   "count": len(rows), "bars": rows})
            return self._json({"ok": False, "error": "not found"}, 404)

        def _state_db(self) -> None:
            """Consistent copy of the state database, for off-host backups.
            GET /api/main/state-db with X-Main-Token. Read-only."""
            import sqlite3
            import tempfile
            base = os.environ.get("EGX33_STATE_DIR") or "state"
            src = Path(base) / "egx33.db"
            if not src.exists():
                return self._json({"ok": False, "error": "no state db"}, 404)
            fd, tmpname = tempfile.mkstemp(suffix=".db")
            os.close(fd)
            tmp = Path(tmpname)
            try:
                con = sqlite3.connect("file:%s?mode=ro" % src, uri=True)
                try:
                    dst = sqlite3.connect(str(tmp))
                    try:
                        con.backup(dst)
                    finally:
                        dst.close()
                finally:
                    con.close()
                data = tmp.read_bytes()
            finally:
                try:
                    tmp.unlink()
                except Exception:
                    pass
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Disposition", 'attachment; filename="egx33.db"')
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _app_version(self, web_dir) -> None:
            vf = (web_dir.parent / "dist" / "version.json")
            if not vf.exists():
                return self._json({"ok": False, "error": "no app build published"}, 404)
            info = json.loads(vf.read_text(encoding="utf-8"))
            info["ok"] = True
            return self._json(info)

        def _app_apk(self, web_dir) -> None:
            apk = (web_dir.parent / "dist" / "egx33-app.apk")
            if not apk.exists():
                return self._json({"ok": False, "error": "no app build published"}, 404)
            size = apk.stat().st_size
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.android.package-archive")
            self.send_header("Content-Length", str(size))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            with apk.open("rb") as fh:
                while True:
                    chunk = fh.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)

        def _static(self, rel: str) -> None:
            path = (web_dir / rel).resolve()
            if not str(path).startswith(str(web_dir.resolve())) or not path.exists():
                self.send_error(404)
                return
            ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
            body = path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        # ---------------------------------------------------------------- #
        def do_OPTIONS(self):
            if self._origin_state() == "blocked":
                self._json({"ok": False, "error": "مصدر الطلب غير مسموح"}, 403)
                return
            self._json({})

        def do_GET(self):
            parsed = urlparse(self.path)
            q = parse_qs(parsed.query)
            path = parsed.path
            if not self._gate(path):
                return
            try:
                if path.startswith("/api/md/"):
                    return self._md(api, path[len("/api/md/"):].strip("/"), q)
                if path.startswith("/api/main/"):
                    sub = path[len("/api/main/"):].strip("/")
                    if sub == "state-db":
                        return self._state_db()
                    main_api._audit("read", {"path": sub})
                    return self._json(main_api.read(sub, q))
                if path == "/api/health":
                    return self._json({"ok": True, "time": now_cairo().strftime("%Y-%m-%d %H:%M:%S")})
                if path == "/api/executor/pending":
                    return self._json(executor_mod.pending(api.cfg, api.bot))
                if path == "/api/executor/status":
                    return self._json(executor_mod.executor_view(api.bot))
                if path == "/api/remote/pending":
                    return self._json(remote_mod.pending(api.cfg))
                if path == "/api/remote/uploads":
                    return self._json({"ok": True, "files": remote_mod.uploads()})
                if path == "/api/remote/download":
                    nm = (q.get("name") or [""])[0]
                    fp = remote_mod.upload_path(nm)
                    if not fp:
                        return self._json({"ok": False, "error": "الملف مش موجود"}, 404)
                    data = open(fp, "rb").read()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Content-Disposition",
                                     "attachment; filename=%s" % remote_mod.safe_name(nm))
                    self.end_headers()
                    self.wfile.write(data)
                    return None
                if path == "/api/remote/status":
                    try:
                        rl = int((q.get("limit") or [10])[0])
                    except Exception:
                        rl = 10
                    return self._json(remote_mod.status(api.cfg, limit=rl))
                if path == "/api/alarms":
                    return self._json(alarms_mod.list_alarms(api.cfg))
                if path == "/api/pnl":
                    return self._json(api._cached_ui("pnl", api.pnl))
                if path == "/api/trades":
                    return self._json(api.trades())
                if path == "/api/status":
                    return self._json(api.status())
                if path == "/api/signals":
                    return self._json(api.signals(status=(q.get("status") or [None])[0],
                                                  limit=int((q.get("limit") or [100])[0])))
                if path == "/api/universe":
                    return self._json(api.universe())
                if path == "/api/performance":
                    return self._json(api.performance())
                if path == "/api/account":
                    return self._json(api._cached_ui("account", api.account))
                if path == "/api/portfolio":
                    return self._json(api._cached_ui("portfolio", api.portfolio))
                if path == "/api/funds":
                    return self._json(api._cached_ui("funds", api.funds))
                if path == "/api/orders/intended":
                    try:
                        limit = int((q.get("limit") or [200])[0])
                    except Exception:
                        limit = 200
                    return self._json(api._cached_ui(
                        "intended:%d" % limit, lambda: api.intended_orders(limit=limit)))
                if path == "/api/orders/broker":
                    return self._json(api._cached_ui("orders_broker", api.broker_orders))
                if path == "/api/analyze":
                    return self._json(api.analyze_ticker((q.get("ticker") or [""])[0]))
                if path == "/api/auto":
                    return self._json(api.auto_status())
                if path == "/api/watchlist":
                    try:
                        limit = int((q.get("limit") or [50])[0])
                    except Exception:
                        limit = 50
                    return self._json(api.watchlist(limit=limit))
                if path == "/api/prices":
                    try:
                        limit = int((q.get("limit") or [600])[0])
                    except Exception:
                        limit = 600
                    return self._json(api.prices_snapshot(
                        limit=limit, search=(q.get("search") or [""])[0]))
                if path == "/api/prices/stream":
                    if api.prices is None:
                        return self._json({"ok": False, "error": "بث الأسعار غير متاح"}, 503)
                    return self._sse(api)
                if path == "/api/chart":
                    return self._json(api.chart((q.get("symbol") or [""])[0],
                                                (q.get("period") or ["day"])[0],
                                                (q.get("days") or [365])[0]))
                if path == "/api/scan":
                    return self._json(api.scan())
                if path == "/api/freshness":
                    from . import freshness as _frm
                    return self._json(_frm.status_view(api.bot.store,
                                                       [s.ticker for s in api.bot.stocks],
                                                       holidays=(api.cfg.get("session.holidays") or ())))
                if path == "/api/app/version":
                    return self._app_version(web_dir)
                if path == "/api/app/apk":
                    return self._app_apk(web_dir)
                if path in ("/", "/index.html"):
                    return self._static("index.html")
                if path.startswith("/static/"):
                    return self._static(path[len("/static/"):])
                self.send_error(404)
            except Exception as exc:
                api.bot.store.log_error("api", f"{path}: {exc}")
                self._json({"ok": False, "error": _safe_exc(exc)}, 500)

        def do_POST(self):
            parsed = urlparse(self.path)
            path = parsed.path
            state = self._origin_state()
            if state == "blocked":
                # موقع خارجي بيحاول يوافق على إشارة — نرفض قبل تنفيذ أي حاجة
                self._json({"ok": False, "error": "مصدر الطلب غير مسموح"}, 403)
                return
            if not self._gate(path):
                return
            length = int(self.headers.get("Content-Length") or 0)
            if path == "/api/remote/upload":
                qs = parse_qs(parsed.query)
                nm = (qs.get("name") or ["upload.bin"])[0]
                return self._json(remote_mod.save_upload_stream(api.cfg, nm, self.rfile, length))
            raw = self.rfile.read(length) if length else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8") or "{}")
            except Exception:
                payload = {}
            try:
                if path == "/api/main/propose":
                    return self._json(main_api.propose(payload if isinstance(payload, dict) else {}))
                _mm = {"/api/main/reject": main_api.reject_pending, "/api/main/params": main_api.edit_params,
                       "/api/main/veto": main_api.edit_veto, "/api/main/regime": main_api.edit_regime,
                       "/api/main/sell": main_api.sell}
                if path in _mm:
                    return self._json(_mm[path](payload if isinstance(payload, dict) else {}))
                if path.startswith("/api/main/"):
                    return self._json({"ok": False, "error": "unknown main endpoint action"}, 405)
                if path == "/api/executor/claim":
                    return self._json(executor_mod.claim(api.cfg, payload if isinstance(payload, dict) else {}))
                if path == "/api/executor/report":
                    return self._json(executor_mod.report(api.cfg, api.bot,
                                                          payload if isinstance(payload, dict) else {}))
                if path == "/api/executor/heartbeat":
                    hb = executor_mod.heartbeat_put(api.cfg, payload if isinstance(payload, dict) else {})
                    return self._json({"ok": True, "heartbeat": hb})
                if path == "/api/remote/enqueue":
                    body = payload if isinstance(payload, dict) else {}
                    if body.get("fetch_path"):
                        # نوع أمر تاني: رفع ملف من مسار حرفي على جهاز المستخدم
                        return self._json(remote_mod.enqueue_fetch(api.cfg, body.get("fetch_path"),
                                                                   by=body.get("by") or "agent"))
                    return self._json(remote_mod.enqueue(api.cfg, body.get("command"),
                                                         by=body.get("by") or "agent"))
                if path == "/api/alarms":
                    return self._json(alarms_mod.create(api.cfg, payload if isinstance(payload, dict) else {}))
                if path == "/api/alarms/delete":
                    return self._json(alarms_mod.delete(api.cfg, payload if isinstance(payload, dict) else {}))
                if path == "/api/remote/result":
                    return self._json(remote_mod.result(api.cfg, payload if isinstance(payload, dict) else {}))
                if path == "/api/remote/heartbeat":
                    hb = remote_mod.heartbeat(api.cfg, payload if isinstance(payload, dict) else {})
                    return self._json({"ok": True, "heartbeat": hb})
                if path == "/api/approve":
                    sid = int(payload.get("id"))
                    return self._json(api.approve(sid, by=payload.get("by", "app"),
                                                  confirm=payload.get("confirm")))
                if path == "/api/reject":
                    sid = int(payload.get("id"))
                    return self._json(api.reject(sid, by=payload.get("by", "app"),
                                                 note=payload.get("note", "")))
                if path == "/api/auto":
                    enabled = bool(payload.get("enabled", False))
                    return self._json(api.set_auto(enabled,
                                                   confirm=payload.get("confirm"),
                                                   by=payload.get("by", "app")))
                if path == "/api/auto/run":
                    return self._json(api.run_auto_now())
                if path == "/api/kill":
                    kf = Path(api.bot.policy.kill_switch_file)
                    if payload.get("on"):
                        kf.parent.mkdir(parents=True, exist_ok=True)
                        kf.write_text("1")
                        auto_state.set_enabled(api.cfg, False, by="kill")
                    else:
                        if payload.get("confirm") != "RESUME":
                            return self._json({"ok": False, "error": "type RESUME to lift the kill switch"})
                        if kf.exists():
                            kf.unlink()
                    return self._json({"ok": True, "kill_switch": api.bot.policy.killed()})
                if path == "/api/scan":
                    return self._json(api.scan())
                self.send_error(404)
            except Exception as exc:
                api.bot.store.log_error("api", f"POST {path}: {exc}")
                self._json({"ok": False, "error": _safe_exc(exc)}, 500)

    return Handler


def serve(cfg, bot: Optional[Bot] = None, block: bool = True,
          scan: bool = True, interval: int = 300) -> ThreadingHTTPServer:
    """يشغّل خادم الويب/الـAPI.

    scan=True (الافتراضي): يبدأ كمان حلقة المسح المستمر في thread منفصل،
    عشان نسخة الكمبيوتر تشتغل بضغطة واحدة (ماسح + واجهة + API).
    """
    import threading

    bot = bot or Bot(cfg)
    bot.load_universe()
    prices = PriceStream(bot.logger)
    try:
        from .marketdata import BarRecorder
        prices.recorder = BarRecorder()
    except Exception:
        pass
    api = Api(bot, cfg, prices=prices)
    web_dir = cfg.root / "web"
    host = cfg.get("approval.server_host", "0.0.0.0")
    port = int(cfg.get("approval.server_port", 8765))
    httpd = ThreadingHTTPServer((host, port), make_handler(api, web_dir))
    prices.start()

    def _snap_loop():
        while True:
            try:
                pnl_mod.snapshot(bot.store, bot.broker)
            except Exception:
                pass
            time.sleep(300)
    threading.Thread(target=_snap_loop, daemon=True, name="egx33-equity").start()
    def _daily_refresh_loop():
        """تحديث التاريخ اليومي داخل التطبيق: 09:15 القاهرة كل يوم."""
        import datetime as _dt
        from zoneinfo import ZoneInfo
        cairo = ZoneInfo("Africa/Cairo")
        logp = Path(cfg.path_for("state_dir")) / "refresh.log"
        while True:
            try:
                now = _dt.datetime.now(cairo)
                nxt = now.replace(hour=9, minute=15, second=0, microsecond=0)
                if nxt <= now:
                    nxt = nxt + _dt.timedelta(days=1)
                time.sleep(max(30.0, (nxt - now).total_seconds()))
                t0 = _dt.datetime.now(cairo)
                res = bot.refresh_history(record=False)
                today = _dt.datetime.now(cairo).date().isoformat()
                cur = bot.store.conn.execute("DELETE FROM candles_daily WHERE date >= ?", (today,))
                bot.store.conn.commit()
                from . import freshness as _fr
                _fres = _fr.record_refresh(bot.store, [s.ticker for s in bot.stocks],
                                           source="daily_timer",
                                           holidays=(cfg.get("session.holidays") or ()))
                line = "%s refresh_history=%s deleted_today_bars=%s freshness=%s\n" % (
                    t0.strftime("%Y-%m-%d %H:%M:%S"), res, cur.rowcount, _fres)
                try:
                    logp.parent.mkdir(parents=True, exist_ok=True)
                    with open(logp, "a", encoding="utf-8") as fh:
                        fh.write(line)
                except Exception:
                    pass
                if bot.logger:
                    bot.logger.info("daily refresh: %s", line.strip())
            except Exception as exc:
                try:
                    with open(logp, "a", encoding="utf-8") as fh:
                        fh.write("error: %r\n" % (exc,))
                except Exception:
                    pass
                time.sleep(300)
    threading.Thread(target=_daily_refresh_loop, daemon=True, name="egx33-daily-refresh").start()
    if scan:
        t = threading.Thread(target=bot.run, kwargs={"interval_seconds": int(interval)},
                             daemon=True, name="egx33-scan")
        t.start()
    else:
        # على السيرفر (بدون ماسح تقليدي): حلقة خفيفة تعمل مسح + تنفيذ تلقائي
        # فقط لما المستخدم يفعّل التنفيذ التلقائي من التطبيق.
        t = threading.Thread(target=bot.run_auto_loop,
                             kwargs={"interval_seconds": int(interval)},
                             daemon=True, name="egx33-auto")
        t.start()
    if bot.logger:
        bot.logger.info("الخادم يعمل على http://%s:%d", host, port)
        if scan:
            bot.logger.info("  ➜ الماسح المستمر شغّال (كل %d ثانية)", int(interval))
        for ip in local_ips():
            bot.logger.info("  ➜ افتح في التليفون (نفس الشبكة): http://%s:%d", ip, port)
        bot.logger.info("  ➜ في التطبيق: الإعدادات ← العنوان: http://<IP-فوق>:%d", port)
    if block:
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            httpd.server_close()
    else:
        import threading
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
    return httpd
