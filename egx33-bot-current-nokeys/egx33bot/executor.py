"""تنفيذ الأوامر من كمبيوتر المستخدم (ويندوز).

مكتبة Younit بتوقّع الأوامر بمُوقِّع (signer) موجود لويندوز بس، فالسيرفر على لينكس
بيقرا ويقترح وما بيقدرش يبعت. الموديول ده بيخلي السيرفر يسلّم الأوامر المعتمدة
لمُنفِّذ صغير شغّال على كمبيوتر المستخدم، هو اللي بيوقّع ويبعت ويرجّع النتيجة.

قواعد الأمان:
  * توكن منفصل للمُنفِّذ (EGX33_EXECUTOR_TOKEN) — مش توكن التطبيق ولا توكن الوكيل.
  * الأمر بيتسلّم مرة واحدة (claim بمدة صلاحية)، والسيرفر ما بيعديش أمر اتبعت خلاص.
  * نفس الحدود (سقف الأمر، عدد الأوامر، حد الخسارة، limit فقط، kill switch).
  * Auto مقفول = مش بيتبعت غير اللي المستخدم وافق عليه من التطبيق.
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import time
from typing import Any, Dict, List, Optional

from . import appstate
from . import freshness
from .clock import now_cairo

TOKEN_ENV = "EGX33_EXECUTOR_TOKEN"
CLAIMS_KEY = "executor_claims"
HEARTBEAT_KEY = "executor_heartbeat"
DEVICE_ERROR_WORDS = ("chip", "tpm", "enroll", "activation", "ek certificate", "not trusted")
DEVICE_BACKOFF = 900.0       # ثواني: وقف التسليم بعد فشل تسجيل الجهاز
CLAIM_LEASE = 180.0          # ثواني: الأمر محجوز للمُنفِّذ وبعدها يبقى متاح تاني
ONLINE_WINDOW = 90.0         # ثواني: أقل من كده يبقى المُنفِّذ "متصل"

# كلمات رفض الوسيط اللي معناها "الكمية/الحجم أقل من الحد الأدنى".
# min_lot لسه افتراض (1) مش نتيجة من الوسيط، فأي رفض من النوع ده لازم يتسجل
# كتخطي ظاهر بسبب، مش كخطأ أمر خام في اللوج.
LOT_REJECT_WORDS = (
    "lot", "minimum", "min qty", "min quantity", "minimum quantity", "min size",
    "minimum size", "invalid quantity", "invalid qty", "qty too small",
    "quantity too small", "below minimum", "الحد الأدنى", "الحد الادنى",
    "أقل من الحد", "اقل من الحد", "أقل من المسموح", "اقل من المسموح",
    "أقل من الحد الأدنى", "كمية غير", "الكمية غير", "أقل كمية", "اقل كمية",
)


def _looks_like_lot_reject(error: str) -> bool:
    low = (error or "").lower()
    return any(w in low for w in LOT_REJECT_WORDS)


# رفض نهائي: يا إما الأمر ما خرجش من عندنا خالص (توقيع/تحقق محلي)،
# يا إما الوسيط ردّ ورفض. في الحالتين مفيش أمر ممكن يكون اتنفّذ.
DEFINITE_WORDS = LOT_REJECT_WORDS + (
    "بيانات الأمر ناقصة", "خارج نطاق الأمر", "signerunavailable", "توقيع",
    "الشريحة", "tpm", "enroll", "الإشارة غير معتمدة", "غير معتمدة",
    "مرفوض", "rejected", "invalid", "insufficient", "غير كافي", "غير كافٍ",
    "closed", "مقفول", "halted", "not allowed", "غير مسموح", "outside",
)


def is_ambiguous(error: str) -> bool:
    """الأمر مش مؤكد: الردّ اتقطع قبل ما نعرف الوسيط استلم ولا لأ.

    مفيش مفتاح idempotency في SDK الوسيط (buy() مفيهاش client order id)،
    فإعادة الإرسال ممكن تعمل أمرين من إشارة واحدة. القاعدة: مش بنعيد تلقائي.
    """
    low = (error or "").lower()
    if not low.strip():
        return True                      # من غير نص = مفيش تأكيد
    return not any(w in low for w in DEFINITE_WORDS)


UNCONFIRMED_NOTE = ("⛔ أمر غير مؤكد: الردّ من الوسيط اتقطع ومش معروف إذا كان استلم الأمر — "
                    "ممنوع الإرسال تاني لحد ما المطابقة تتأكد. محتاج مراجعة يدوية.")


def reject_reason(error: str) -> str:
    """سبب رفض الوسيط كنص ظاهر في التطبيق — والنص الخام بيتحفظ زي ما هو معاه."""
    raw = (error or "").strip() or "من غير نص من الوسيط"
    if _looks_like_lot_reject(raw):
        return "الوسيط رفض الكمية: أقل من الحد الأدنى المسموح — " + raw
    return "الوسيط رفض الأمر — " + raw


def configured() -> bool:
    return bool(os.environ.get(TOKEN_ENV, ""))


def token_ok(given: Optional[str]) -> bool:
    want = os.environ.get(TOKEN_ENV, "")
    if not want or not given:
        return False
    return hmac.compare_digest(str(given), want)


# --------------------------------------------------------------------------- #
# نبضة الحياة
# --------------------------------------------------------------------------- #
def heartbeat_put(cfg, info: Dict[str, Any]) -> Dict[str, Any]:
    row = {
        "at": time.time(),
        "at_cairo": now_cairo().strftime("%Y-%m-%d %H:%M:%S"),
        "host": str(info.get("host") or "")[:80],
        "version": str(info.get("version") or "")[:40],
    }
    appstate.put(cfg, HEARTBEAT_KEY, row)
    return row


def heartbeat_get(cfg) -> Dict[str, Any]:
    row = appstate.get(cfg, HEARTBEAT_KEY, {})
    return row if isinstance(row, dict) else {}


def status(cfg) -> Dict[str, Any]:
    hb = heartbeat_get(cfg)
    age = None
    if hb.get("at"):
        try:
            age = round(time.time() - float(hb["at"]), 1)
        except Exception:
            age = None
    online = age is not None and age < ONLINE_WINDOW
    return {
        "ok": True,
        "configured": configured(),
        "online": online,
        "seconds_since_seen": age,
        "last_seen": hb.get("at_cairo"),
        "host": hb.get("host"),
        "version": hb.get("version"),
    }


# --------------------------------------------------------------------------- #
# سياسة التنفيذ (نفس حدود السيرفر)
# --------------------------------------------------------------------------- #
def policy_view(bot) -> Dict[str, Any]:
    pol = bot.policy
    try:
        market_open = bool(bot.guard.state(now_cairo()) == "open")
    except Exception:
        market_open = True
    return {
        "live": bool(pol.live),
        "killed": bool(pol.killed()),
        "max_order_value": float(pol.max_order_value),
        "max_daily_orders": int(pol.max_daily_orders),
        "max_daily_sells": int(pol.max_daily_sells),
        "max_daily_loss": float(pol.max_daily_loss),
        "max_position_pct": float(pol.max_position_pct),
        "min_order_value": float(bot.cfg.get("execution.min_order_value", 5000) or 0),
        "min_lot": int(bot.cfg.get("execution.min_lot", 1) or 1),
        "commission_fixed": float(bot.cfg.get("execution.commission_fixed", 3.0) or 0),
        "commission_pct": float(bot.cfg.get("execution.commission_pct", 0.109) or 0),
        "cash_buffer": float(bot.cfg.get("execution.cash_buffer", 1.0) or 0),
        "market_open": market_open,
        "now_cairo": now_cairo().strftime("%Y-%m-%d %H:%M:%S"),
    }


def _fee(value: float, pol: Dict[str, Any]) -> float:
    """عمولة الوسيط: حد أدنى ثابت + نسبة — مقاسة من تنفيذات الحساب الحقيقية."""
    fixed = float(pol.get("commission_fixed") or 0)
    pct = float(pol.get("commission_pct") or 0)
    return round(fixed + float(value) * pct / 100.0, 2)


def _affordable(px: float, cash: float, pol: Dict[str, Any]) -> int:
    """أكبر كمية تغطيها السيولة مع العمولة **وهامش أمان** (الفشل في الاتجاه الآمن)."""
    try:
        px = float(px)
    except Exception:
        return 0
    if px <= 0 or cash <= 0:
        return 0
    buffer = float(pol.get("cash_buffer") or 0)
    n = int(cash // px)
    while n > 0 and (n * px + _fee(n * px, pol) + buffer) > cash + 1e-9:
        n -= 1
    return max(0, n)


# --------------------------------------------------------------------------- #
# الحجز (claim)
# --------------------------------------------------------------------------- #
def _claims(cfg) -> Dict[str, Any]:
    row = appstate.get(cfg, CLAIMS_KEY, {})
    return row if isinstance(row, dict) else {}


def _save_claims(cfg, claims: Dict[str, Any]) -> None:
    appstate.put(cfg, CLAIMS_KEY, claims)


def _active_claim(claims: Dict[str, Any], sid: str) -> bool:
    c = claims.get(sid)
    if not isinstance(c, dict):
        return False
    try:
        return (time.time() - float(c.get("at") or 0)) < CLAIM_LEASE
    except Exception:
        return False


def _already_sent(bot, signal_id: int) -> bool:
    try:
        row = bot.store.conn.execute(
            "SELECT 1 FROM orders WHERE signal_id = ? AND status IN ('submitted','unconfirmed') LIMIT 1",
            (signal_id,),
        ).fetchone()
        return row is not None
    except Exception:
        return False


def _today_orders(bot) -> List[Dict[str, Any]]:
    today = now_cairo().strftime("%Y-%m-%d")
    try:
        rows = bot.store.conn.execute(
            "SELECT direction, qty, price, value, status FROM orders "
            "WHERE substr(timestamp,1,10) = ? AND status IN ('submitted','unconfirmed')",
            (today,),
        ).fetchall()
        return [dict(r) for r in rows]
    except Exception:
        return []


def _signal_view(sig: Dict[str, Any]) -> Dict[str, Any]:
    payload: Dict[str, Any] = {}
    raw = sig.get("payload")
    if isinstance(raw, dict):
        payload = raw
    elif isinstance(raw, str) and raw:
        try:
            payload = json.loads(raw)
        except Exception:
            payload = {}
    pos = payload.get("position") or {}
    shares = int(pos.get("shares") or 0)
    px = payload.get("entry_ref") or sig.get("entry_low") or sig.get("entry_high")
    try:
        px = round(float(px), 2)
    except Exception:
        px = None
    if not shares or not px:
        return {}
    return {
        "id": int(sig.get("id")),
        "ticker": str(sig.get("ticker") or "").upper(),
        "direction": str(sig.get("direction") or "BUY").upper(),
        "shares": shares,
        "limit_price": px,
        "value": round(shares * px, 2),
        "stop": sig.get("stop"),
        "created_at": sig.get("created_at"),
        "note": str(sig.get("note") or "")[:200],
    }


def pending(cfg, bot) -> Dict[str, Any]:
    """الأوامر اللي المفروض تتنفذ دلوقتي — للسيرفر إنه يسلّمها للمُنفِّذ."""
    pol = policy_view(bot)
    out: Dict[str, Any] = {
        "ok": True,
        "policy": pol,
        "signals": [],
        "blocked": None,
    }
    if pol["killed"]:
        out["blocked"] = "kill switch مفعّل"
        return out
    if not pol["live"]:
        out["blocked"] = "الوضع الحي مقفول"
        return out
    if not pol["market_open"]:
        out["blocked"] = "السوق مقفول"
        return out

    # حماية من حلقة فشل تسجيل الجهاز: لو آخر محاولة فشلت بخطأ في الشريحة/التسجيل،
    # نوقف تسليم الأوامر 15 دقيقة بدل ما المُنفِّذ يكرر ويحرق محاولات التسجيل (3/ساعة).
    try:
        last = bot.store.conn.execute(
            "SELECT timestamp, error FROM orders ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
    except Exception:
        last = None
    if last is not None and last["error"]:
        low = str(last["error"]).lower()
        if any(w in low for w in DEVICE_ERROR_WORDS):
            try:
                age = time.time() - time.mktime(
                    time.strptime(str(last["timestamp"])[:19], "%Y-%m-%d %H:%M:%S"))
            except Exception:
                age = 0
            if age < DEVICE_BACKOFF:
                out["blocked"] = ("المُنفِّذ فشل في تسجيل الجهاز (شهادة EK/TPM) — "
                                  "التسليم موقوف %d دقيقة" % (DEVICE_BACKOFF // 60))
                return out

    claims = _claims(cfg)
    today = now_cairo().strftime("%Y-%m-%d")
    sent_today = _today_orders(bot)
    buys = sum(1 for r in sent_today if str(r.get("direction")).upper() == "BUY")
    sells = sum(1 for r in sent_today if str(r.get("direction")).upper() == "SELL")

    room_buy = max(0, pol["max_daily_orders"] - buys)
    room_sell = max(0, pol["max_daily_sells"] - sells)
    buy_cash = None
    rows = sorted(bot.store.signals(status="approved", limit=50),
                  key=lambda r: int(r.get("id") or 0))
    for sig in rows:
        sid = str(int(sig.get("id") or 0))
        if str(sig.get("created_at") or "")[:10] != today:
            continue
        # فحص الحداثة: أمر مبني على شمعة قديمة ما يتسلّمش للمُنفِّذ
        # إلا لو حد بشري وافق عليه صراحةً (fresh_override).
        _fresh = freshness.gate(bot.store, sig)
        if not _fresh["ok"]:
            out.setdefault("freshness_blocked", []).append(
                {"id": int(sig.get("id") or 0), "ticker": sig.get("ticker"),
                 "reason": _fresh["reason"]})
            continue
        if _already_sent(bot, int(sig.get("id") or 0)):
            continue
        if _active_claim(claims, sid):
            continue
        view = _signal_view(sig)
        if not view:
            continue
        if view["direction"] == "BUY":
            if room_buy <= 0:
                continue
            # حجم الإشارة اتحسب على حجم حساب قديم (آلاف الأسهم). نقصّه لحدود الأمان
            # الحالية: سقف قيمة الأمر، قوة الشراء، وسقف التركّز. بدون قفز فوق أي سقف.
            px = float(view["limit_price"])
            if buy_cash is None:
                try:
                    from .execution import available_cash
                    a = bot.broker.account_summary()
                    buy_cash = available_cash((a or {}).get("balance")) if a and a.get("ok") else -1.0
                except Exception:
                    buy_cash = -1.0
            if buy_cash < 0:
                continue  # مفيش قراءة رصيد موثوقة: ما نبعتش
            cap_value = float(pol["max_order_value"] or 0)
            caps = [int(view["shares"]), _affordable(px, buy_cash, pol)]
            if cap_value > 0:
                caps.append(_affordable(px, min(buy_cash, cap_value), pol))
            n = max(0, min(caps))
            conc_cap = int(buy_cash * float(pol.get("max_position_pct") or 25.0) / 100.0 // px)
            min_ticket = float(pol.get("min_order_value") or 0)
            if min_ticket > 0 and min(n, conc_cap) * px < min_ticket:
                # السيولة أقل من الحد الأدنى للتذكرة: نركّز السيولة كلها في سهم واحد
                # (مع احتساب العمولة) — شرط المتستخدم الصريح.
                n = _affordable(px, buy_cash, pol)
                if cap_value > 0:
                    n = min(n, _affordable(px, cap_value, pol))
                view["all_in"] = True
            else:
                n = min(n, conc_cap)
            min_lot = int(pol.get("min_lot") or 1)
            if n < max(1, min_lot):
                out.setdefault("skipped", []).append({
                    "id": int(sig.get("id") or 0), "ticker": view["ticker"],
                    "reason": "السيولة مش كافية لأقل كمية (%d سهم) بعد العمولة" % max(1, min_lot),
                    "cash": round(buy_cash, 2), "price": px,
                })
                continue
            fee = _fee(n * px, pol)
            need = round(n * px + fee + float(pol.get("cash_buffer") or 0), 2)
            if need > buy_cash + 1e-9:
                out.setdefault("skipped", []).append({
                    "id": int(sig.get("id") or 0), "ticker": view["ticker"],
                    "reason": "قيمة الأمر + العمولة أكبر من السيولة",
                    "cash": round(buy_cash, 2), "need": need,
                })
                continue
            view["fee"] = fee
            view["cash_needed"] = need
            if n != view["shares"]:
                view["shares_signal"] = view["shares"]
                view["shares"] = n
                view["value"] = round(n * px, 2)
            buy_cash = max(0.0, buy_cash - float(view.get("cash_needed") or view["value"]))
            room_buy -= 1
        else:
            if view["value"] > pol["max_order_value"]:
                continue
            if room_sell <= 0:
                continue
            room_sell -= 1
        out["signals"].append(view)
    out["counts_today"] = {"buys": buys, "sells": sells}
    return out


def claim(cfg, body: Dict[str, Any]) -> Dict[str, Any]:
    try:
        sid = str(int(body.get("signal_id")))
    except Exception:
        return {"ok": False, "error": "signal_id مطلوب"}
    claims = _claims(cfg)
    if _active_claim(claims, sid):
        c = claims[sid]
        return {"ok": True, "claim_id": c.get("claim_id"), "reused": True}
    cid = secrets.token_hex(12)
    claims[sid] = {"claim_id": cid, "at": time.time(), "by": str(body.get("host") or "")[:80]}
    _save_claims(cfg, claims)
    return {"ok": True, "claim_id": cid}


def release(cfg, signal_id: int) -> None:
    claims = _claims(cfg)
    if str(signal_id) in claims:
        claims.pop(str(signal_id), None)
        _save_claims(cfg, claims)


def report(cfg, bot, body: Dict[str, Any]) -> Dict[str, Any]:
    """تقرير المُنفِّذ عن أمر: اتسجل في orders، والإشارة تتقفل لو نجح."""
    from .execution import log_order

    try:
        signal_id = int(body.get("signal_id"))
    except Exception:
        return {"ok": False, "error": "signal_id مطلوب"}
    sig = bot.store.get_signal(signal_id)
    if not sig:
        return {"ok": False, "error": "الإشارة مش موجودة"}
    claim_id = str(body.get("claim_id") or "")
    claims = _claims(cfg)
    have = claims.get(str(signal_id)) or {}
    if claim_id and have.get("claim_id") and claim_id != have.get("claim_id"):
        return {"ok": False, "error": "claim غير مطابق"}

    ok = bool(body.get("ok"))
    qty = body.get("qty")
    price = body.get("price")
    value = body.get("value")
    order_id = body.get("order_id")
    error = str(body.get("error") or "")[:400]
    result = {
        "ok": ok,
        "order_id": order_id,
        "error": error,
        "order": {"qty": qty, "price": price, "value": value},
    }
    payload = {}
    try:
        payload = json.loads(sig.get("payload") or "{}")
    except Exception:
        payload = {}
    if isinstance(payload, dict) and payload.get("position") and not result["order"].get("value"):
        result["order"]["value"] = payload["position"].get("value")
    # رفض الوسيط بيتسجل كتخطي ظاهر بسبب (زي تخطي السيولة)، والنص الخام بيتحفظ معاه.
    # min_lot لسه افتراض، فرفض الحد الأدنى لازم يتشاف في التطبيق مش يتوه في اللوج.
    ambiguous = (not ok) and is_ambiguous(error)
    policy_reason = ""
    if not ok:
        policy_reason = (UNCONFIRMED_NOTE + " (" + (error or "من غير نص") + ")") if ambiguous \
            else reject_reason(error)
    host_note = "executor:" + str(body.get("host") or "")
    if ambiguous:
        result["unconfirmed"] = True          # orders.status = unconfirmed
    try:
        log_order(bot.store, sig, result,
                  (policy_reason + " | " + host_note) if policy_reason else host_note)
    except Exception as exc:
        return {"ok": False, "error": f"تعذّر تسجيل الأمر: {exc}"}

    if ok:
        bot.store.update_signal(signal_id, status="executed", outcome="sent")
    else:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        if ambiguous:
            # أمر ممكن يكون اتنفّذ فعلاً: الإشارة تقف على unconfirmed (مش approved)
            # فمش هتتسلّم تاني ولا تتوافق تلقائي، ومحتاجة مطابقة بشرية.
            try:
                bot.store.update_signal(signal_id, status="unconfirmed", note=UNCONFIRMED_NOTE,
                                        rejected_at=stamp, rejected_by="broker?",
                                        reject_reason=policy_reason)
            except Exception:
                pass
        elif _looks_like_lot_reject(error):
            # رفض الحد الأدنى نهائي (مش هيتصلح بإعادة المحاولة) فالإشارة تتقفل rejected.
            try:
                bot.store.update_signal(signal_id, status="rejected", rejected_at=stamp,
                                        rejected_by="broker", reject_reason=policy_reason)
            except Exception:
                pass
        try:
            bot.store.log_error("executor", "%s: %s" % ((sig.get("ticker") or "").upper(), policy_reason))
        except Exception:
            pass
        result["reason"] = policy_reason
    release(cfg, signal_id)
    return {"ok": True, "signal_id": signal_id, "recorded": ok,
            "reason": policy_reason or None}


def executor_view(bot) -> Dict[str, Any]:
    """حالة المُنفِّذ للأبلكيشن: متصل ولا لأ، وآخر أمر."""
    out = status(bot.cfg)
    out["policy"] = policy_view(bot)
    try:
        row = bot.store.conn.execute(
            "SELECT timestamp, ticker, direction, qty, price, status, error, order_id "
            "FROM orders ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        out["last_order"] = dict(row) if row else None
    except Exception:
        out["last_order"] = None
    return out
