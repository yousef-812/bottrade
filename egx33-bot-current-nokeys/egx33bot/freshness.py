"""فحص حداثة البيانات: لا موافقة تلقائية ولا تنفيذ على شمعة قديمة.

Fail-closed بالتصميم: الإشارة ما تتوافقش تلقائياً ولا تتنفّذ إلا لو شمعة الإدخال
اللي اتحسبت عليها هي نفس آخر جلسة نزّلها تحديث بيانات مكتمل النهاردة.
أي شك = محجوبة، ومحتاجة موافقة يدوية صريحة.

قاعدة الأهلية لكل سهم لوحده: شمعة الإدخال اللي اتجسب عليها التحليل لازم تكون هي
آخر جلسة تداول متوقعة (من تقويم الأحد → الخميس ناقص الإجازات في session.holidays).
تحديث جزئي لأسهم تانية مش بيحجب سهم سليم، لكن لو كل الأسهم متأخرة (انقطاع مزوّد
أو إجازة غير مسجّلة) مفيش سهم على الجلسة المتوقعة فمفيش حاجة مؤهلة.
اتفاق الأسهم مع بعضها مش دليل على إن السوق اتداول.
"""

from __future__ import annotations

import datetime as dt
import json
from typing import Any, Dict, Iterable, List, Optional

try:
    from zoneinfo import ZoneInfo

    CAIRO = ZoneInfo("Africa/Cairo")
except Exception:  # pragma: no cover
    CAIRO = None

# أيام التداول في البورصة المصرية: الأحد → الخميس (weekday: Mon=0 .. Sun=6)
TRADING_WEEKDAYS = (6, 0, 1, 2, 3)


def now_cairo() -> dt.datetime:
    if CAIRO is None:
        return dt.datetime.now()
    return dt.datetime.now(CAIRO)


def _as_date(value: Any) -> Optional[dt.date]:
    try:
        return dt.date.fromisoformat(str(value)[:10])
    except Exception:
        return None


def holiday_set(holidays: Iterable[Any] = ()) -> set:
    out = set()
    for h in holidays or ():
        d = _as_date(h)
        if d:
            out.add(d.isoformat())
    return out


def expected_session(now: Optional[dt.datetime] = None, holidays: Iterable[Any] = ()) -> str:
    """آخر جلسة تداول مكتملة قبل النهاردة (أحد → خميس، بدون الإجازات المسجّلة)."""
    now = now or now_cairo()
    hol = holiday_set(holidays)
    day = now.date() - dt.timedelta(days=1)
    for _ in range(21):
        if day.weekday() in TRADING_WEEKDAYS and day.isoformat() not in hol:
            return day.isoformat()
        day -= dt.timedelta(days=1)
    return day.isoformat()


def latest_refresh(store) -> Optional[Dict[str, Any]]:
    try:
        row = store.conn.execute("SELECT * FROM refresh_runs ORDER BY id DESC LIMIT 1").fetchone()
    except Exception:
        return None
    if row is None:
        return None
    out = dict(row)
    try:
        out["per_ticker"] = json.loads(out.get("per_ticker") or "{}")
    except Exception:
        out["per_ticker"] = {}
    return out


def record_refresh(store, tickers: Iterable[str], expected: Optional[str] = None,
                   source: str = "refresh", holidays: Iterable[Any] = ()) -> Dict[str, Any]:
    """يسجّل نتيجة تحديث البيانات: آخر شمعة لكل سهم، وهل التحديث مكتمل."""
    expected = expected or expected_session(holidays=holidays)
    tickers = [str(t).upper() for t in tickers]
    per: Dict[str, Optional[str]] = {}
    for tk in tickers:
        try:
            per[tk] = store.last_daily_date(tk)
        except Exception:
            per[tk] = None
    dates = [d for d in per.values() if d]
    newest = max(dates) if dates else None
    missing = sorted([tk for tk, d in per.items() if not d])
    stale = sorted([tk for tk, d in per.items() if d and d != newest])
    reason = ""
    if not newest:
        reason = "لا توجد شموع لأي سهم"
    elif missing:
        reason = "أسهم بدون بيانات: " + ", ".join(missing[:8])
    elif stale:
        reason = "أسهم على شمعة أقدم من %s: %s" % (newest, ", ".join(stale[:8]))
    elif newest != expected:
        if str(newest) < str(expected):
            reason = ("كل الأسهم على شمعة %s بينما آخر جلسة متوقعة %s — "
                      "لو كان يوم إجازة في البورصة ضيفه في session.holidays"
                      % (newest, expected))
        else:
            reason = "آخر شمعة %s أحدث من آخر جلسة متوقعة %s" % (newest, expected)
    complete = 0 if reason else 1
    stamp = now_cairo().strftime("%Y-%m-%d %H:%M:%S")
    store.conn.execute(
        "INSERT INTO refresh_runs (started_at, completed_at, session_date, expected_session,"
        " complete, reason, per_ticker, source) VALUES (?,?,?,?,?,?,?,?)",
        (stamp, stamp, newest, expected, complete, reason[:500],
         json.dumps(per, ensure_ascii=False), source),
    )
    store.conn.commit()
    return {
        "ok": bool(complete),
        "session_date": newest,
        "expected": expected,
        "complete": complete,
        "reason": reason,
        "stale": stale,
        "missing": missing,
    }


def gate(store, sig: Dict[str, Any]) -> Dict[str, Any]:
    """هل الإشارة مسموح لها تتنفّذ/تتوافق تلقائياً؟ (False = محجوبة)"""
    if str(sig.get("fresh_override") or "").strip():
        return {"ok": True, "reason": "", "override": True}
    block = str(sig.get("fresh_block") or "").strip()
    if block:
        return {"ok": False, "reason": block}
    input_bar = str(sig.get("input_bar_date") or "").strip()
    if not input_bar:
        return {"ok": False, "reason": "الإشارة مش مسجّل عليها تاريخ شمعة الإدخال"}
    row = latest_refresh(store)
    if not row:
        return {"ok": False, "reason": "مفيش تحديث بيانات مسجّل النهاردة"}
    today = now_cairo().date().isoformat()
    if str(row.get("completed_at") or "")[:10] != today:
        return {"ok": False,
                "reason": "آخر تحديث بيانات بتاريخ %s — مفيش تحديث النهاردة"
                          % (str(row.get("completed_at") or "")[:10] or "—")}
    expected = str(row.get("expected_session") or "")
    if not expected:
        return {"ok": False, "reason": "سجل التحديث من غير جلسة متوقعة"}
    # القاعدة لكل سهم لوحده: شمعة إدخال السهم لازم تكون آخر جلسة متوقعة،
    # بغض النظر عن باقي الأسهم. تحديث جزئي لأسهم تانية مش بيحجب سهم سليم،
    # وانقطاع المزوّد (كل الأسهم متأخرة) بيحجب الكل لأن مفيش سهم على الجلسة المتوقعة.
    if input_bar != expected:
        return {"ok": False,
                "reason": "شمعة الإدخال %s بينما آخر جلسة متوقعة %s" % (input_bar, expected)}
    return {"ok": True, "reason": ""}


def ready_for_scan(store, holidays: Iterable[Any] = (), now: Optional[dt.datetime] = None) -> Dict[str, Any]:
    """بوابة التوليد: مفيش مسح قبل وجود صف تحديث النهاردة بجلسة متوقعة مطابقة.

    صف ناقص أو غايب = وقف المسح خالص (مش توليد إشارات محجوبة تنتظر فلترة بشرية).
    """
    now = now or now_cairo()
    expected = expected_session(now=now, holidays=holidays)
    row = latest_refresh(store)
    if not row:
        return {"ok": False, "expected": expected,
                "reason": "مفيش تحديث بيانات مسجّل النهاردة — المسح متوقف لحد ما التحديث يخلص"}
    today = now.date().isoformat()
    if str(row.get("completed_at") or "")[:10] != today:
        return {"ok": False, "expected": expected,
                "reason": "آخر تحديث بيانات بتاريخ %s — مفيش تحديث النهاردة، المسح متوقف"
                          % (str(row.get("completed_at") or "")[:10] or "—")}
    if str(row.get("expected_session") or "") != expected:
        return {"ok": False, "expected": expected,
                "reason": "التحديث لجلسة %s بينما المتوقع %s — المسح متوقف"
                          % (row.get("expected_session"), expected)}
    return {"ok": True, "expected": expected, "session_date": row.get("session_date"),
            "reason": ""}


def check_signal(store, input_bar: Any) -> Dict[str, Any]:
    return gate(store, {"input_bar_date": input_bar or ""})


def status_view(store, tickers: Iterable[str] = (), holidays: Iterable[Any] = ()) -> Dict[str, Any]:
    """ملخص للعرض/الفحص: آخر تحديث + تاريخ آخر شمعة لكل سهم."""
    row = latest_refresh(store) or {}
    per = {}
    for tk in [str(t).upper() for t in tickers]:
        try:
            per[tk] = store.last_daily_date(tk)
        except Exception:
            per[tk] = None
    return {
        "expected_session": expected_session(holidays=holidays),
        "now_cairo": now_cairo().strftime("%Y-%m-%d %H:%M:%S"),
        "holidays": sorted(holiday_set(holidays)),
        "refresh": {k: row.get(k) for k in
                    ("id", "completed_at", "session_date", "expected_session",
                     "complete", "reason", "source")} if row else None,
        "per_ticker": per,
    }
