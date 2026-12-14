"""طبقة التنفيذ وسيط + طبقة الأمان الحاكمة.

مهم جدًا — القواعد المدمجة:
  1) **مفيش أمر بينفَّذ من غير موافقة صريحة** من المستخدم (إشارة `approved` فقط).
  2) **قائمةConstituents فقط** — أي رمز خارج EGX33 يُرفض حتى لو اتترجم يدويًا.
  3) **سقف قيمة الأمر** و**سقف عدد الأوامر اليومي** و**سقف خسارة اليوم**.
  4) **مفتاح إيقاف طارئ** (ملف/متغير بيئة) يوقف كل تنفيذ فورًا.
  5) **لا تُخزَّن بيانات الاعتماد** إلا في متغيرات البيئة (أو .env بصلاحيات 600).
  6) كل محاولة تنفيذ (ناجحة أو فاشلة) بتتسجَّل في جدول `orders` للتدقيق.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .store import Store


def available_cash(balance: Any) -> float:
    """المبلغ اللي الوسيط فعلاً هيسمح بصرفه دلوقتي.

    قوة الشراء (buying_power) هي الرقم الصح لأن النقدية بتحتوي فلوس محجوزة
    لأوامر صناديق/أسهم لسه معلّقة. لو الوسيط ما رجّعش قوة الشراء، نرجع للنقدية.
    """
    if not isinstance(balance, dict):
        return 0.0
    bp = balance.get("buying_power")
    if bp is not None:
        try:
            return float(bp)
        except (TypeError, ValueError):
            pass
    try:
        return float(balance.get("cash") or 0.0)
    except (TypeError, ValueError):
        return 0.0


# --------------------------------------------------------------------------- #
# سياسات الأمان
# --------------------------------------------------------------------------- #
@dataclass
class ExecutionPolicy:
    live: bool = False                      # False = paper فقط
    require_live_confirm: bool = True       # في الوضع الحي: لازم confirm="LIVE" مع الموافقة
    max_order_value: float = 25_000.0       # سقف قيمة الأمر الواحد (ج)
    max_daily_sells: int = 2                # سقف أوامر البيع اليومية (منفصل عن الشراء)
    max_daily_orders: int = 5               # سقف عدد الأوامر في اليوم
    max_daily_loss: float = 5_000.0         # سقف خسارة اليوم (ج) → يوقف التنفيذ
    max_position_pct: float = 15.0          # سقف تركّز السهم (% من الحساب)
    allowed_tickers: Optional[List[str]] = None   # None = القائمة كاملة
    kill_switch_file: str = "data/state/KILL"     # وجود الملف = إيقاف طارئ
    env_kill_switch: str = "EGX33_KILL_SWITCH"

    @classmethod
    def from_config(cls, cfg: Dict[str, Any]) -> "ExecutionPolicy":
        ex = cfg.get("execution", {}) if isinstance(cfg, dict) else {}
        return cls(
            live=bool(ex.get("live", False)),
            require_live_confirm=bool(ex.get("require_live_confirm", True)),
            max_order_value=float(ex.get("max_order_value", 25_000)),
            max_daily_orders=int(ex.get("max_daily_orders", 5)),
            max_daily_sells=int(ex.get("max_daily_sells", 2)),
            max_daily_loss=float(ex.get("max_daily_loss", 5_000)),
            max_position_pct=float(ex.get("max_position_pct", 15)),
            allowed_tickers=ex.get("allowed_tickers"),
            kill_switch_file=str(ex.get("kill_switch_file", "data/state/KILL")),
            env_kill_switch=str(ex.get("env_kill_switch", "EGX33_KILL_SWITCH")),
        )

    # ------------------------------------------------------------------ #
    def killed(self) -> bool:
        """إيقاف طارئ: متغير بيئة أو ملف KILL موجود."""
        if os.environ.get(self.env_kill_switch, "").strip() not in ("", "0", "false", "False"):
            return True
        return os.path.exists(self.kill_switch_file)

    def check(self, signal: Dict[str, Any], store: Store, universe: List[str],
              cash_available: Optional[float] = None) -> Dict[str, Any]:
        """يفحص Signal قبل التنفيذ — يرجّع {ok, reason}."""
        if not self.live:
            return {"ok": False, "reason": "وضع paper فقط — الإرسال الحقيقي مقفول (execution.live=false)"}
        if self.killed():
            return {"ok": False, "reason": "إيقاف طارئ مفعّل (kill switch)"}
        ticker = (signal.get("ticker") or "").upper()
        allowed = set(self.allowed_tickers) if self.allowed_tickers else {s.upper() for s in universe}
        if ticker not in allowed:
            return {"ok": False, "reason": f"{ticker} خارج قائمة EGX33 — ممنوع"}
        if signal.get("status") != "approved":
            return {"ok": False, "reason": "الإشارة غير معتمدة"}

        entry = signal.get("entry_ref") or signal.get("entry_high") or signal.get("entry_low")
        shares = int((signal.get("position") or {}).get("shares") or 0)
        value = float((signal.get("position") or {}).get("value") or (shares * float(entry or 0)))
        if value <= 0:
            return {"ok": False, "reason": "حجم المركز غير محسوب — لا تنفيذ"}
        if value > self.max_order_value:
            return {"ok": False, "reason": f"قيمة الأمر {value:,.0f} ج > السقف {self.max_order_value:,.0f} ج"}
        if cash_available is not None and value > cash_available:
            return {"ok": False, "reason": "الرصيد النقدي غير كافٍ"}

        today = time.strftime("%Y-%m-%d")
        # FIX: never send the same signal twice
        dup = store.conn.execute(
            "SELECT COUNT(*) n FROM orders WHERE signal_id=? AND status IN ('submitted','filled')",
            (signal.get("id"),),
        ).fetchone()["n"]
        if dup:
            return {"ok": False, "reason": "الإشارة دي اتبعتت قبل كده — منع التكرار"}
        is_sell = str(signal.get("direction") or "BUY").upper() == "SELL"
        rows = store.conn.execute(
            "SELECT COUNT(*) n, COALESCE(SUM(value),0) v FROM orders WHERE date(timestamp)=? AND status IN ('submitted','filled') "
            "AND (UPPER(COALESCE(direction,'BUY'))='SELL') = ?",
            (today, 1 if is_sell else 0),
        ).fetchone()
        if is_sell:
            if rows["n"] >= self.max_daily_sells:
                return {"ok": False, "reason": f"بلغت الحد الأقصى لأوامر البيع اليوم ({self.max_daily_sells})"}
        elif rows["n"] >= self.max_daily_orders:
            return {"ok": False, "reason": f"بلغت الحد الأقصى لأوامر الشراء اليوم ({self.max_daily_orders})"}
        from .pnl import daily_loss as _dl
        loss = _dl(store)
        if loss >= self.max_daily_loss:
            return {"ok": False, "reason": f"خسارة اليوم {loss:,.0f} ج تجاوزت السقف — التنفيذ متوقف"}
        return {"ok": True, "reason": "", "value": value, "shares": shares}


# --------------------------------------------------------------------------- #
# مسيّر الوسيط
# --------------------------------------------------------------------------- #
class BrokerAdapter:
    """واجهة أي وسيط. نفّذ `submit_order` / `cancel_order` / `positions`."""

    name = "base"

    def submit_order(self, signal: Dict[str, Any]) -> Dict[str, Any]:
        raise NotImplementedError

    def cancel_order(self, order_id: str) -> Dict[str, Any]:
        raise NotImplementedError

    def positions(self) -> Dict[str, Any]:
        raise NotImplementedError

    def account(self) -> Dict[str, Any]:
        raise NotImplementedError


class RestBroker(BrokerAdapter):
    """وسيط REST عام (يناسب Younit / EGXAPI وأي وسيط بنفس الشكل).

    التهيئة (كلها في متغيرات البيئة أو .env):
      BROKER_BASE_URL=https://api.egxapi.com/v2
      BROKER_API_KEY=xxxx
      BROKER_AUTH_HEADER=Authorization
      BROKER_AUTH_PREFIX="Bearer "
      BROKER_ORDER_PATH=/orders
      BROKER_ACCOUNT_PATH=/account
      BROKER_POSITIONS_PATH=/positions
    """

    name = "rest"

    def __init__(self, base_url: str = "", api_key: str = "", auth_header: str = "Authorization",
                 auth_prefix: str = "Bearer ", order_path: str = "/orders",
                 account_path: str = "/account", positions_path: str = "/positions",
                 timeout: int = 25, dry_run: bool = False):
        self.base_url = (base_url or os.environ.get("BROKER_BASE_URL", "")).rstrip("/")
        self.api_key = api_key or os.environ.get("BROKER_API_KEY", "")
        self.auth_header = auth_header or os.environ.get("BROKER_AUTH_HEADER", "Authorization")
        self.auth_prefix = auth_prefix if auth_prefix is not None else os.environ.get("BROKER_AUTH_PREFIX", "Bearer ")
        self.order_path = order_path or os.environ.get("BROKER_ORDER_PATH", "/orders")
        self.account_path = account_path or os.environ.get("BROKER_ACCOUNT_PATH", "/account")
        self.positions_path = positions_path or os.environ.get("BROKER_POSITIONS_PATH", "/positions")
        self.timeout = timeout
        self.dry_run = dry_run
        self.last_error: Optional[str] = None

    # ------------------------------------------------------------------ #
    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.api_key)

    def _request(self, method: str, path: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        import ssl
        import urllib.error
        import urllib.request

        url = f"{self.base_url}{path}"
        headers = {"Accept": "application/json", "User-Agent": "EGX33Bot/1.0"}
        if self.api_key:
            headers[self.auth_header] = f"{self.auth_prefix}{self.api_key}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        if data:
            headers["Content-Type"] = "application/json"
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        try:
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            with urllib.request.urlopen(req, timeout=self.timeout, context=ctx) as resp:
                body = resp.read().decode("utf-8", "replace")
                try:
                    return {"ok": True, "status": resp.status, "data": json.loads(body)}
                except json.JSONDecodeError:
                    return {"ok": True, "status": resp.status, "data": body}
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500]
            self.last_error = f"HTTP {exc.code}: {detail}"
            return {"ok": False, "status": exc.code, "error": self.last_error}
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            return {"ok": False, "error": self.last_error}

    # ------------------------------------------------------------------ #
    def build_order(self, signal: Dict[str, Any]) -> Dict[str, Any]:
        """يحوّل الإشارة إلى أمر وسيط بصيغة قياسية (symbol/qty/side/type/tif)."""
        signal = _with_position(signal)
        entry = signal.get("entry_ref") or signal.get("entry_low")
        price = signal.get("entry_high") or entry
        shares = int((signal.get("position") or {}).get("shares") or 0)
        return {
            "symbol": (signal.get("ticker") or "").upper(),
            "qty": shares,
            "side": "buy" if signal.get("direction", "BUY") == "BUY" else "sell",
            "type": "limit",
            "tif": "day",
            "price": round(float(price), 4) if price else None,
            "client_order_id": f"egx33-{signal.get('id', 0)}",
            "meta": {
                "stop": signal.get("stop"),
                "target1": signal.get("target1"),
                "target2": signal.get("target2"),
                "rr": signal.get("rr"),
            },
        }

    def submit_order(self, signal: Dict[str, Any]) -> Dict[str, Any]:
        order = self.build_order(signal)
        if self.dry_run or not self.configured:
            return {"ok": True, "order_id": f"DRY-{signal.get('id')}", "mode": "dryrun", "order": order}
        res = self._request("POST", self.order_path, order)
        if res.get("ok"):
            data = res.get("data")
            oid = None
            if isinstance(data, dict):
                oid = data.get("id") or data.get("order_id") or (data.get("order") or {}).get("id")
            return {"ok": True, "order_id": oid, "mode": "live", "order": order, "response": data}
        return {"ok": False, "error": res.get("error"), "order": order}

    def cancel_order(self, order_id: str) -> Dict[str, Any]:
        if self.dry_run or not self.configured:
            return {"ok": True, "mode": "dryrun", "cancelled": order_id}
        return self._request("DELETE", f"{self.order_path}/{order_id}")

    def positions(self) -> Dict[str, Any]:
        if self.dry_run or not self.configured:
            return {"ok": True, "mode": "dryrun", "positions": []}
        return self._request("GET", self.positions_path)

    def account(self) -> Dict[str, Any]:
        if self.dry_run or not self.configured:
            return {"ok": True, "mode": "dryrun"}
        return self._request("GET", self.account_path)


# --------------------------------------------------------------------------- #
# سجل التدقيق + تذكرة الأمر اليدوي
# --------------------------------------------------------------------------- #
def log_order(store: Store, signal: Dict[str, Any], result: Dict[str, Any],
              policy_reason: str = "") -> int:
    """يسجّل كل محاولة تنفيذ في جدول orders."""
    order = result.get("order") or {}
    store.conn.execute(
        """INSERT INTO orders (timestamp, signal_id, ticker, direction, qty, price,
                               value, order_id, status, error, reason)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (
            time.strftime("%Y-%m-%d %H:%M:%S"),
            signal.get("id"),
            (signal.get("ticker") or "").upper(),
            signal.get("direction"),
            order.get("qty") or (signal.get("position") or {}).get("shares") or 0,
            order.get("price"),
            (signal.get("position") or {}).get("value") or 0,
            result.get("order_id"),
            "submitted" if result.get("ok") else
            ("unconfirmed" if result.get("unconfirmed") else "rejected"),
            result.get("error") or "",
            policy_reason,
        ),
    )
    store.conn.commit()
    cur = store.conn.execute("SELECT last_insert_rowid() id")
    return int(cur.fetchone()["id"])


def _with_position(signal: Dict[str, Any]) -> Dict[str, Any]:
    """يضمن وجود position/entry_ref في الإشارة (تُحفظ داخل payload)."""
    sig = dict(signal)
    try:
        payload = json.loads(sig.get("payload") or "{}")
    except Exception:
        payload = {}
    if not sig.get("position") and payload.get("position"):
        sig["position"] = payload["position"]
    if not sig.get("entry_ref") and payload.get("entry_ref"):
        sig["entry_ref"] = payload["entry_ref"]
    return sig


def manual_ticket(signal: Dict[str, Any]) -> str:
    """تذكرة أمر جاهزة للنسخ — للاستخدام اليدوي في تطبيق الوسيط."""
    signal = _with_position(signal)
    entry = signal.get("entry_ref") or signal.get("entry_low")
    shares = int((signal.get("position") or {}).get("shares") or 0)
    value = (signal.get("position") or {}).get("value") or 0
    lines = [
        "تذكرة تنفيذ يدوي (للنسخ في تطبيق الوسيط)",
        "-" * 38,
        f"السهم          : {(signal.get('ticker') or '').upper()} — {signal.get('name_ar','')}",
        f"الاتجاه       : {signal.get('direction')}",
        f"عدد الأسهم    : {shares:,}",
        f"نوع الأمر     : limit — يوم واحد (DAY)",
        f"سعر الدخول    : {entry}",
        f"قيمة الأمر    : {value:,.0f} ج" if isinstance(value, (int, float)) else f"قيمة الأمر    : {value}",
        f"وقف الخسارة   : {signal.get('stop')}",
        f"هدف ١         : {signal.get('target1')}",
        f"هدف ٢         : {signal.get('target2')}",
        f"عائد/مخاطرة   : {signal.get('rr')}",
        "-" * 38,
        "بعد التنفيذ: انسخ الكمية والسعر في تطبيق الوسيط، وسجّل النتيجة في الروبوت.",
    ]
    return "\n".join(lines)
