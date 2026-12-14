"""وسيط Younit الرسمي من EFG Hermes.

المرجع: https://github.com/efg-hermes-younit/younit-python  (SDK رسمي)
المصادقة: POST https://tradingapis.efghermesone.com/api/public-keys/token
           بالـJSON {"tradingId": "...", "secret": "..."} → Bearer token.
البيئ��ة: TRADING_ID + API_KEY (أو YOUNIT_TRADING_ID + YOUNIT_API_KEY).

**شرط: لازم الـSDK مثبّت** — `pip install younit-sdk` — لأن مسارات الأوامر
داخلية فيه، وما بنخمّنش endpoints. لو الـSDK مش موجود بيدي رسالة واضحة.

قواعد أمان مدمجة في هذا المحول:
  * أوامر **limit فقط** (مفيش market order) — زي ما Younit نفسه بيفرض.
  * `confirm=True` → بيتأكد من حالة الأمر بعد الإرسال.
  * `expire="day"` → الأمر بيلغي لوحده نهاية اليوم.
  * البيع بـ `settlement="t2"` (تسوية يومين) زي ديفولت Younit.
"""

from __future__ import annotations

import os
import re
import threading
import time
from typing import Any, Dict, List, Optional

from ..execution import BrokerAdapter, _with_position


class YounitError(RuntimeError):
    pass


# --------------------------------------------------------------------------- #
# حماية من حظر البوابة (WAF): لما البوابة ترد بصفحة HTML "Request Rejected"
# بدل JSON، بنوقف نداءات الوسيط لفترة قصيرة بدل ما نفضل نخبط في IP محظور
# ونطوّل الحظر. الرسالة بتوضّح إن ده حظر مؤقت من البوابة.
_WAF_LOCK = threading.Lock()
_WAF_BLOCK_UNTIL = 0.0
_WAF_COOLDOWN = 300.0  # 5 دقائق


def _looks_like_waf(exc: BaseException) -> bool:
    t = f"{type(exc).__name__}: {exc}".lower()
    return ("html page" in t) or ("request rejected" in t) or ("support id" in t)


def _waf_blocked_seconds() -> float:
    left = _WAF_BLOCK_UNTIL - time.time()
    return left if left > 0 else 0.0


def _note_waf(exc: BaseException) -> bool:
    """لو الرد حظر بوابة: نسجّل بداية فترة تهدئة ونرجّع True."""
    global _WAF_BLOCK_UNTIL
    if not _looks_like_waf(exc):
        return False
    with _WAF_LOCK:
        until = time.time() + _WAF_COOLDOWN
        if until > _WAF_BLOCK_UNTIL:
            _WAF_BLOCK_UNTIL = until
    return True


def waf_status() -> Dict[str, Any]:
    """للعرض في حالة الوسيط: هل إحنا في فترة تهدئة وكم باقي."""
    left = _waf_blocked_seconds()
    return {"blocked": left > 0, "seconds_left": round(left, 1),
            "cooldown_seconds": int(_WAF_COOLDOWN)}


class YounitBroker(BrokerAdapter):
    name = "younit"

    def __init__(self, trading_id: str = "", api_key: str = "", dry_run: bool = True,
                 timeout: float = 15.0):
        self.trading_id = (trading_id or os.environ.get("YOUNIT_TRADING_ID")
                           or os.environ.get("TRADING_ID") or "")
        self.api_key = (api_key or os.environ.get("YOUNIT_API_KEY")
                        or os.environ.get("API_KEY") or "")
        self.dry_run = dry_run
        self.timeout = timeout
        self.last_error: Optional[str] = None
        self._client = None
        self._client_lock = threading.Lock()
        self._read_error_until = 0.0
        self._read_error = ""
        self._relogin_at = 0.0

    # ------------------------------------------------------------------ #
    @property
    def configured(self) -> bool:
        return bool(self.trading_id and self.api_key)

    def sdk_available(self) -> bool:
        try:
            import younit  # noqa: F401
            return True
        except Exception:
            return False

    def _get_client(self):
        if self._client is not None:
            return self._client
        with self._client_lock:
            if self._client is not None:
                return self._client
            if not self.configured:
                raise YounitError(
                    "بيانات Younit ناقصة: حط TRADING_ID و API_KEY في متغيرات البيئة "
                    "(أو YOUNIT_TRADING_ID و YOUNIT_API_KEY)."
                )
            try:
                from .. import younit_session
                younit_session.install()
                from younit import Client
            except Exception:
                raise YounitError(
                    "الـSDK الرسمي مش مثبّت. سطر واحد: pip install younit-sdk "
                    "(هو اللي فيه مسارات الأوامر — ما بنخمّنش endpoints)."
                )
            # lazy_symbols=True: قراءة الحساب/المراكز لا تحتاج تحميل قائمة الرموز،
            # والـSDK بيحمّلها تلقائياً عند أول أمر يحتاجها.
            self._client = Client(
                trading_id=self.trading_id,
                api_key=self.api_key,
                timeout_seconds=self.timeout,
                lazy_symbols=True,
            )
            return self._client

    def _safe_error(self, exc: BaseException) -> str:
        """رسالة خطأ آمنة للعرض — من غير مفاتيح أو توكنات."""
        if not isinstance(exc, YounitError):
            # drop a possibly broken session so the next call logs in again
            self._client = None
        if isinstance(exc, YounitError):
            text = str(exc)
        else:
            text = f"{type(exc).__name__}: {exc}"
        for secret in (self.trading_id, self.api_key):
            if secret:
                text = text.replace(secret, "***")
        text = re.sub(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]+", "Bearer ***", text)
        text = re.sub(r"(?i)(api[_-]?key|secret|token)\s*[=:]\s*\S+", r"\1=***", text)
        return text[:500]

    def _read_client(self):
        """عميل القراءة فقط — مع تهدئة قصيرة بعد فشل المصادقة (429/WAF)."""
        if self._client is None and time.time() < self._read_error_until:
            raise YounitError(
                self._read_error or "تعذّر الاتصال بـYounit مؤقتاً — أعد المحاولة بعد قليل."
            )
        try:
            return self._get_client()
        except Exception as exc:
            # كاش قصير لأي فشل في إنشاء العميل (مصادقة/429/WAF) عشان
            # استعلامات الأندرويد المتكررة ما تضربش الـtoken endpoint.
            self._read_error = self._safe_error(exc)
            self._read_error_until = time.time() + 30.0
            raise

    def _relogin_fresh(self) -> bool:
        """مسح التوكن المحفوظ وتصفير العميل عشان النداء الجاي يسجّل دخول جديد.

        التوكن المحفوظ ممكن يكون اتبطل (تسجيل دخول من جهاز تاني) والبوابة
        بترد HTML بدل 401، فمنعرفش غير من شكل الرد. مرة واحدة كل 60 ثانية
        بالكتير عشان منولّعش حظر البوابة. يرجع False لو لسه في التهدئة.
        """
        if time.time() - getattr(self, "_relogin_at", 0) < 60:
            return False
        self._relogin_at = time.time()
        try:
            from .. import younit_session
            d = younit_session._read()
            d.pop("token", None)
            younit_session._write(d)
        except Exception:
            pass
        with self._client_lock:
            self._client = None
        return True

    def _read_with_relogin(self, fn):
        """نداء قراءة ``fn(client)`` مع دخول جديد واحد لو التوكن اتبطل."""
        try:
            return fn(self._read_client())
        except Exception as exc:
            if not _looks_like_waf(exc) or not self._relogin_fresh():
                raise
            return fn(self._read_client())

    # ------------------------------------------------------------------ #
    def submit_order(self, signal: Dict[str, Any]) -> Dict[str, Any]:
        signal = _with_position(signal)
        pos = signal.get("position") or {}
        shares = int(pos.get("shares") or 0)
        price = signal.get("entry_ref") or signal.get("entry_high") or signal.get("entry_low")
        symbol = (signal.get("ticker") or "").upper()
        if not symbol or not shares or not price:
            return {"ok": False, "error": "بيانات الأمر ناقصة (سهم/كمية/سعر)"}
        order = {
            "symbol": symbol,
            "qty": shares,
            "limit": round(float(price), 4),
            "expire": "day",
            "side": "buy" if signal.get("direction", "BUY") == "BUY" else "sell",
        }
        if self.dry_run:
            return {"ok": True, "order_id": f"YOUNIT-DRY-{signal.get('id')}", "mode": "dryrun", "order": order}

        try:
            client = self._get_client()
            # FIX: refuse a limit price outside the exchange's allowed band for today
            try:
                q = client.quote(symbol)
                lo = getattr(q, "min_price", None)
                hi = getattr(q, "max_price", None)
                px = float(order["limit"])
                if (lo is not None and px < float(lo)) or (hi is not None and px > float(hi)):
                    return {"ok": False, "error": f"السعر {px} خارج نطاق الأمر المسموح ({lo}-{hi})", "order": order}
            except Exception as qexc:
                return {"ok": False, "error": "تعذّر التحقق من نطاق السعر: " + self._safe_error(qexc), "order": order}
            if order["side"] == "buy":
                res = client.buy(symbol=order["symbol"], qty=order["qty"],
                                 limit=order["limit"], expire="day", confirm=True)
            else:
                res = client.sell(symbol=order["symbol"], qty=order["qty"],
                                  limit=order["limit"], expire="day", confirm=True)
            order_id = getattr(res, "order_id", None) or getattr(res, "orderId", None)
            status = getattr(res, "status", None) or getattr(res, "order_status", None)
            return {"ok": True, "order_id": order_id, "mode": "live", "order": order,
                    "status": status}
        except Exception as exc:
            self.last_error = self._safe_error(exc)
            return {"ok": False, "error": self.last_error, "order": order}

    # ------------------------------------------------------------------ #
    def cancel_order(self, order_id: str) -> Dict[str, Any]:
        if self.dry_run:
            return {"ok": True, "mode": "dryrun", "cancelled": order_id}
        try:
            client = self._get_client()
            res = client.cancel_order(order_id)
            return {"ok": True, "mode": "live", "result": str(res)}
        except Exception as exc:
            self.last_error = self._safe_error(exc)
            return {"ok": False, "error": self.last_error}

    # ------------------------------------------------------------------ #
    # قراءة فقط (لا ترسل أي أمر — تعمل حتى مع dry_run/live=false)
    # ------------------------------------------------------------------ #
    # كاش قصير لقراءة الحساب: كل قراءة = 3 نداءات للوسيط (portfolio + buying_power
    # + account_info)، والتطبيق بيعمل refresh كتير، فده اللي بيولّع حظر البوابة.
    # التنفيذ دايمًا بيقرأ طازج بـ fresh=True.
    _acct_cache = (0.0, None)
    _ACCOUNT_TTL = 25.0
    _info_cache = (0.0, None)
    _INFO_TTL = 600.0

    def _cached_summary(self) -> Optional[Dict[str, Any]]:
        ts, val = self._acct_cache
        if val is not None and (time.time() - ts) < self._ACCOUNT_TTL:
            out = dict(val)
            out["cached"] = True
            out["cache_age_s"] = round(time.time() - ts, 1)
            return out
        return None

    def _account_info_cached(self, client) -> Dict[str, Any]:
        ts, val = self._info_cache
        if val is not None and (time.time() - ts) < self._INFO_TTL:
            return dict(val)
        info = client.account_info()
        out = {
            "name": getattr(info, "client_name", None) or getattr(info, "name", None),
            "investor_code": getattr(info, "investor_code", None),
        }
        self._info_cache = (time.time(), out)
        return dict(out)

    def account_summary(self, fresh: bool = False) -> Dict[str, Any]:
        """ملخص الحساب: نقدية/قيمة أسهم/إجمالي + اسم العميل وكود المستثمر.

        SDK: ``Client.portfolio()`` و ``Client.account_info()``.
        بيانات الاتصال (email/mobile) **لا** تُعاد.

        ``fresh=False`` (الافتراضي) بيستخدم كاش 25 ثانية — للواجهة والتطبيق.
        ``fresh=True`` بيقرأ من الوسيط على طول — مسارات التنفيذ.
        """
        method = "younit.Client.portfolio + younit.Client.account_info"
        left = _waf_blocked_seconds()
        if left > 0:
            return {"ok": False, "mode": "unavailable", "method": method,
                    "error": (f"البوابة رافضة الطلبات من السيرفر (حظر مؤقت) — "
                              f"مش بنبعت طلبات لحد ما يعدي {int(left)} ثانية"),
                    "waf_blocked": True, "waf_seconds_left": round(left, 1)}
        if not fresh:
            hit = self._cached_summary()
            if hit is not None:
                return hit
        try:
            client = self._read_client()
        except Exception as exc:
            self.last_error = self._safe_error(exc)
            _note_waf(exc)
            return {"ok": False, "mode": "unavailable", "method": method,
                    "error": self.last_error}

        try:
            pf = self._read_with_relogin(lambda c: c.portfolio())
            client = self._get_client()  # العميل الحالي بعد أي إعادة دخول
        except Exception as exc:
            self.last_error = self._safe_error(exc)
            _note_waf(exc)
            return {"ok": False, "mode": "unavailable",
                    "method": "younit.Client.portfolio", "error": self.last_error}

        balance = {
            "cash": getattr(pf, "total_cash", None),
            "holdings_value": getattr(pf, "total_stocks", None),
            "equity": getattr(pf, "total_balance", None),
            "realized_pnl": getattr(pf, "realized_profit", None),
            "unrealized_pnl": getattr(pf, "unrealized_profit", None),
            "profit_or_loss": getattr(pf, "profit_or_loss", None),
            "unrealized_pnl_pct": getattr(pf, "unrealized_profit_pct", None),
            "currency": getattr(pf, "currency", None),
        }
        account = {"name": None, "investor_code": None}
        warnings: List[str] = []
        # FIX: GetPortfolioSummary can return 0 cash for a freshly funded account
        # (the SDK silently defaults missing fields to 0.0). The trading buying power
        # (the number orders are actually checked against) is the reliable cash figure.
        balance["buying_power"] = None
        balance["cash_source"] = "portfolio.total_cash"
        try:
            bp = client.buying_power("COMI")
            raw_bp = getattr(bp, "buying_power", None)
            if raw_bp is None:
                raise ValueError("buying_power field missing")
            bpv = float(raw_bp)
            balance["buying_power"] = bpv
            # قوة الشراء هي النقدية الحقيقية: الوسيط خصم منها المشتريات (المسوّاة
            # وغير المسوّاة) وأوامر الصناديق. total_cash ما بيخصمش أوامر الصناديق،
            # وخصم غير المسوّاة منه يدويًا كان بيحسبها مرتين (فانطoms ~123 جنيه).
            balance["cash"] = bpv
            balance["cash_source"] = "trading.buying_power"
        except Exception as exc:
            _note_waf(exc)
            warnings.append("buying_power: " + self._safe_error(exc))
        try:
            account = self._account_info_cached(client)
        except Exception as exc:
            _note_waf(exc)
            warnings.append("account_info: " + self._safe_error(exc))

        # تصحيح غير المسوّى: استعلام ملخص المحفظة بيتجاهل المراكز غير المسوّاة
        # تماماً (total_stocks=0 وربح غير محقق=0 رغم وجود حيازة، زي مشتريات النهارده).
        # نقرأ المراكز (تشمل غير المسوّاة) وقيمة الصناديق ونبني منهم الأرقام.
        pos_value = 0.0
        pos_unreal = 0.0
        unsettled_cost = 0.0
        pos_count = 0
        try:
            prows = self._read_with_relogin(lambda c: c.positions()) or []
            client = self._get_client()
            fids = self._fund_ids(client)
            for p0 in prows:
                if fids and getattr(p0, "stock_id", None) in fids:
                    continue
                pos_count += 1
                pos_value += float(getattr(p0, "market_value", 0) or 0)
                pos_unreal += float(getattr(p0, "unrealized_pnl", 0) or 0)
                uq = float(getattr(p0, "unsettled_qty", 0) or 0)
                if uq > 0:
                    # متوسط السعر شامل العمولة — مطابق لخصم قوة الشراء
                    unsettled_cost += uq * float(getattr(p0, "average_price", 0) or 0)
        except Exception as exc:
            _note_waf(exc)
            warnings.append("positions: " + self._safe_error(exc)[:120])

        funds_value = 0.0
        try:
            for fp in client.fund_positions() or []:
                funds_value += float(getattr(fp, "market_value", None)
                                     or getattr(fp, "total_value", None) or 0)
        except Exception as exc:
            warnings.append("fund_positions: " + self._safe_error(exc)[:120])

        if pos_count:
            if pos_value > float(balance.get("holdings_value") or 0.0):
                balance["holdings_value"] = round(pos_value, 2)
            balance["unrealized_pnl"] = round(pos_unreal, 2)
            # النقدية المعروضة: لو جاية من total_cash فقط (ما خصمش مشتريات غير مسوّاة)
            # نخصمها عشان الإجمالي ما يحسبش نفس الفلوس مرتين. قوة الشراء مخصومة
            # أصلاً فما نخصمش تاني.
            if unsettled_cost > 0 and balance.get("cash_source") == "portfolio.total_cash" \
                    and balance.get("cash") is not None:
                balance["cash"] = round(max(0.0, float(balance["cash"]) - unsettled_cost), 2)
                balance["cash_source"] = "portfolio.total_cash-unsettled_buys"
            balance["equity"] = round(float(balance.get("cash") or 0.0)
                                      + float(balance.get("holdings_value") or 0.0)
                                      + funds_value, 2)
            balance["funds_value"] = round(funds_value, 2)
            balance["reconciled"] = "positions+funds(incl.unsettled)"

        out = {
            "ok": True,
            "available": True,  # FIX: runner.execute_signal/auto_context require this key
            "mode": "read-only",
            "method": method,
            "balance": balance,
            "account": account,
            "warnings": warnings,
            "error": None,
        }
        self._acct_cache = (time.time(), out)
        return dict(out)

    _fund_ids_cache = (0.0, frozenset())

    def _fund_ids(self, client) -> frozenset:
        ts, ids = self._fund_ids_cache
        if ids and time.time() - ts < 600:
            return ids
        try:
            ids = frozenset(f.fund_id for f in client.list_funds() if getattr(f, "fund_id", None) is not None)
            self._fund_ids_cache = (time.time(), ids)
        except Exception:
            pass
        return ids

    def funds(self) -> Dict[str, Any]:
        """حيازات الصناديق + أوامر الصناديق — قراءة فقط (لا buy_fund ولا sell_fund)."""
        method = "younit.Client.fund_positions + positions_split + fund_order_history"
        try:
            client = self._read_client()
        except Exception as exc:
            self.last_error = self._safe_error(exc)
            return {"ok": False, "mode": "unavailable", "method": method, "positions": [],
                    "orders": [], "count": 0, "total_value": None, "error": self.last_error}
        warnings: List[str] = []
        found: Dict[Any, Dict[str, Any]] = {}

        def add(p: Any, src: str) -> None:
            fid = getattr(p, "fund_id", None)
            if fid is None:
                fid = getattr(p, "stock_id", None)
            key = fid if fid is not None else (getattr(p, "name", None), src)
            qty = getattr(p, "quantity", 0) or 0
            row = {
                "fund_id": fid,
                "name_ar": getattr(p, "name_ar", None),
                "name_en": getattr(p, "name", None),
                "fund_type": getattr(p, "fund_type", None),
                "units": qty,
                "sellable_units": getattr(p, "qty_valid_for_sale", None),
                "unsettled_units": getattr(p, "unsettled_qty", None),
                "frozen_units": getattr(p, "frozen_qty", None),
                "avg_price": getattr(p, "average_price", None),
                "price": getattr(p, "market_price", None),
                "market_value": getattr(p, "market_value", None),
                "total_value": getattr(p, "total_value", None),
                "unrealized_pnl": getattr(p, "unrealized_pnl", None),
                "unrealized_pnl_pct": getattr(p, "unrealized_pnl_pct", None),
                "currency": getattr(p, "currency", None),
                "source": src,
            }
            old = found.get(key)
            if old is None or (not old.get("market_value") and row.get("market_value")):
                found[key] = row

        try:
            for p in self._read_with_relogin(lambda c: c.fund_positions()) or []:
                add(p, "fund_positions")
            client = self._get_client()
        except Exception as exc:
            warnings.append("fund_positions: " + self._safe_error(exc)[:120])
        try:
            fids = self._fund_ids(client)
            if fids:
                for p in client.positions() or []:
                    if getattr(p, "stock_id", None) in fids:
                        add(p, "positions_split")
        except Exception as exc:
            warnings.append("positions_split: " + self._safe_error(exc)[:120])

        orders: List[Dict[str, Any]] = []
        try:
            for o in client.fund_order_history() or []:
                od = getattr(o, "order_date", None)
                orders.append({
                    "order_id": getattr(o, "order_id", None),
                    "fund_name": getattr(o, "fund_name", None),
                    "type": getattr(o, "order_type", None),
                    "status": getattr(o, "status", None),
                    "quantity": getattr(o, "quantity", None),
                    "executed_quantity": getattr(o, "executed_quantity", None),
                    "amount": getattr(o, "order_amount", None),
                    "price": getattr(o, "price", None),
                    "fees": getattr(o, "fees", None),
                    "currency": getattr(o, "currency", None),
                    "date": od.strftime("%Y-%m-%d %H:%M") if hasattr(od, "strftime") else (str(od) if od else None),
                })
            orders.sort(key=lambda r: r.get("date") or "", reverse=True)
        except Exception as exc:
            warnings.append("fund_order_history: " + self._safe_error(exc)[:120])

        rows = list(found.values())
        total = 0.0
        for r in rows:
            v = r.get("market_value") or r.get("total_value") or 0
            try:
                total += float(v)
            except Exception:
                pass
        return {"ok": True, "mode": "read-only", "method": method, "positions": rows,
                "count": len(rows), "total_value": round(total, 2), "orders": orders[:20],
                "warnings": warnings, "error": None}

    def holdings(self) -> Dict[str, Any]:
        """المراكز/الحيازات الحالية — SDK: ``Client.positions()``."""
        method = "younit.Client.positions"
        left = _waf_blocked_seconds()
        if left > 0:
            return {"ok": False, "mode": "unavailable", "method": method,
                    "error": (f"البوابة رافضة الطلبات من السيرفر (حظر مؤقت) — "
                              f"مش بنبعت طلبات لحد ما يعدي {int(left)} ثانية"),
                    "waf_blocked": True, "waf_seconds_left": round(left, 1)}
        try:
            client = self._read_client()
            rows = self._read_with_relogin(lambda c: c.positions())
            client = self._get_client()
            # الصناديق ممكن ترجع ضمن positions() بعلامة is_fund غلط: نفصلها
            # بمطابقة fund_id مع قائمة الصناديق (مخزّنة 10 دقايق). لو فشلت القائمة
            # نكمل زي الأول (من غير فصل) بدل ما نوقف القراءة.
            fids = self._fund_ids(client)
            if fids:
                rows = [r for r in (rows or []) if getattr(r, "stock_id", None) not in fids]
        except Exception as exc:
            self.last_error = self._safe_error(exc)
            _note_waf(exc)
            return {"ok": False, "mode": "unavailable", "method": method,
                    "positions": [], "count": 0, "error": self.last_error}

        out: List[Dict[str, Any]] = []
        for p in rows or []:
            out.append({
                "ticker": getattr(p, "symbol", None),
                "name_ar": getattr(p, "name_ar", None),
                "name_en": getattr(p, "name", None),
                "quantity": getattr(p, "quantity", 0),
                "sellable_qty": getattr(p, "qty_valid_for_sale", 0),
                "unsettled_qty": getattr(p, "unsettled_qty", 0),
                "frozen_qty": getattr(p, "frozen_qty", 0),
                "avg_price": getattr(p, "average_price", None),
                "last_price": getattr(p, "market_price", None),
                "market_value": getattr(p, "market_value", None),
                "total_value": getattr(p, "total_value", None),
                "unrealized_pnl": getattr(p, "unrealized_pnl", None),
                "unrealized_pnl_pct": getattr(p, "unrealized_pnl_pct", None),
                "realized_pnl": getattr(p, "realized_pnl", None),
                "currency": getattr(p, "currency", None),
                "is_suspended": getattr(p, "is_suspended", None),
            })
        total = sum(float(x.get("market_value") or 0) for x in out)
        return {
            "ok": True,
            "mode": "read-only",
            "method": method,
            "positions": out,
            "count": len(out),
            "total_value": round(total, 2),
            "error": None,
        }

    def orders(self) -> Dict[str, Any]:
        """أوامر الوسيط الحالية (استعلام قراءة فقط) — ``Client.list_orders()``.

        ملاحظة: SDK بيستخدم ``POST /core-services/Orders`` كاستعلام بحث،
        مش إنشاء أمر. لا نرسل أي أمر شراء/بيع من هنا.
        """
        method = "younit.Client.list_orders"
        try:
            client = self._read_client()
            rows = self._read_with_relogin(lambda c: c.list_orders())
        except Exception as exc:
            self.last_error = self._safe_error(exc)
            return {"ok": False, "mode": "unavailable", "method": method,
                    "orders": [], "count": 0, "error": self.last_error}

        def pick(row: Dict[str, Any], *keys: str) -> Any:
            for key in keys:
                if key in row and row[key] is not None:
                    return row[key]
            return None

        out: List[Dict[str, Any]] = []
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            out.append({
                "order_id": pick(row, "OrderId", "orderId", "orderID", "OrderID"),
                "stock_id": pick(row, "StockId", "stockId", "securityID"),
                "ticker": pick(row, "Symbol", "symbol", "ReuterID", "reuterID"),
                "side": pick(row, "OperationType", "operationType", "Side", "side",
                             "TransactionType", "transactionType"),
                "quantity": pick(row, "Quantity", "quantity"),
                "price": pick(row, "Price", "price"),
                "filled_quantity": pick(row, "FilledQuantity", "filledQuantity"),
                "status": pick(row, "Status", "status"),
                "status_text": pick(row, "StatusText", "statusText"),
                "order_date": pick(row, "OrderDate", "orderDate", "Date", "date"),
                "is_market_price": pick(row, "IsMarketPrice", "isMarketPrice"),
            })
        return {
            "ok": True,
            "mode": "read-only",
            "method": method,
            "orders": out,
            "count": len(out),
            "error": None,
        }

    # واجهة BrokerAdapter القديمة — تُعيد نفس البيانات الآمنة (قراءة فقط).
    def positions(self) -> Dict[str, Any]:
        return self.holdings()

    def account(self) -> Dict[str, Any]:
        return self.account_summary()

    def quote(self, symbol: str) -> Dict[str, Any]:
        """آخر سعر متداول من Younit — قراءة فقط حتى في الوضع التجريبي.

        ملاحظة: `min_price`/`max_price` هما حدود السعر للأمر، مش high/low،
        و`intraday` معناها دعم التداول داخل اليوم (T+0)، مش معناها إن السعر لحظي.
        """
        try:
            q = self._read_with_relogin(lambda c: c.quote(symbol.upper()))
            return {"ok": True, "mode": "read-only", "quote": {
                "last": getattr(q, "last", None),
                "min_price": getattr(q, "min_price", None),
                "max_price": getattr(q, "max_price", None),
                "intraday": getattr(q, "is_intraday", None),
                "tplus1": getattr(q, "is_tplus1", None),
            }}
        except Exception as exc:
            self.last_error = self._safe_error(exc)
            return {"ok": False, "error": self.last_error}

    def candles(self, symbol: str, period: str = "day", date_from: str = "", date_to: str = "") -> Dict[str, Any]:
        """شموع تاريخية OHLCV من Younit — قراءة فقط."""
        try:
            rows = self._read_with_relogin(
                lambda c: c.historical_prices(
                    symbol.upper(), period=period,
                    date_from=date_from or None, date_to=date_to or None))
            out = []
            for r in rows:
                ts = getattr(r, "timestamp", None)
                if ts is None:
                    continue
                out.append({"t": ts.strftime("%Y-%m-%d"),
                            "o": float(r.open or 0), "h": float(r.high or 0),
                            "l": float(r.low or 0), "c": float(r.close or 0),
                            "v": float(getattr(r, "volume", 0) or 0)})
            return {"ok": True, "candles": out}
        except Exception as exc:
            self.last_error = self._safe_error(exc)
            return {"ok": False, "error": self.last_error}

    def status(self) -> Dict[str, Any]:
        return {
            "broker": self.name,
            "configured": self.configured,
            "sdk_available": self.sdk_available(),
            "dry_run": self.dry_run,
            "base_url": "https://tradingapis.efghermesone.com",
            "trading_id_present": bool(self.trading_id),
            "api_key_present": bool(self.api_key),
            "last_error": self.last_error,
        }
