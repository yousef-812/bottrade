"""التوقيت المصري وساعات الجلسة وحراسة الفتح/الإغلاق.

القاعدة الرسمية والبورصة المصرية:
  * أيام التداول: الأحد – الخميس (الجمعة والسبت عطلة).
  * الجلسة: 10:00 → 14:30 بتوقيت القاهرة.
  * ما قبل الافتتاح: 09:30.
  * الحد الناعم: ±10% → إيقاف مؤقت 10 دقائق.
  * الحد الصلب: ±20% → إيقاف كامل للجلسة.
"""

from __future__ import annotations

import datetime as dt
from typing import Optional, Tuple

try:  # pragma: no cover - يعتمد على presence of tzdata
    from zoneinfo import ZoneInfo

    CAIRO = ZoneInfo("Africa/Cairo")
    _HAVE_ZONEINFO = True
except Exception:  # pragma: no cover
    CAIRO = None
    _HAVE_ZONEINFO = False

EGYPT_WEEKDAYS = {6, 0, 1, 2, 3}  # Sun..Thu  (Mon=0)

WEEKDAY_NAMES_AR = {
    6: "الأحد",
    0: "الاثنين",
    1: "الثلاثاء",
    2: "الأربعاء",
    3: "الخميس",
    4: "الجمعة",
    5: "السبت",
}


def _last_friday_april(year: int) -> dt.date:
    d = dt.date(year, 4, 30)
    while d.weekday() != 4:  # 4 = Friday
        d -= dt.timedelta(days=1)
    return d


def _last_thursday_october(year: int) -> dt.date:
    d = dt.date(year, 10, 31)
    while d.weekday() != 3:  # 3 = Thursday
        d -= dt.timedelta(days=1)
    return d


def egypt_utc_offset(t: dt.datetime | None = None) -> dt.timedelta:
    """إزاحة التوقيت المصري (DST من آخر جمعة أبريل حتى آخر خميس أكتوبر)."""
    if _HAVE_ZONEINFO:
        t = t or dt.datetime.now(CAIRO)
        return t.utcoffset() or dt.timedelta(hours=2)
    t = t or dt.datetime.now(dt.timezone.utc)
    year = t.year
    start = _last_friday_april(year)
    end = _last_thursday_october(year)
    d = t.date()
    return dt.timedelta(hours=3) if start <= d <= end else dt.timedelta(hours=2)


def now_cairo() -> dt.datetime:
    """الوقت الحالي بتوقيت القاهرة."""
    if _HAVE_ZONEINFO:
        return dt.datetime.now(CAIRO)
    return dt.datetime.now(dt.timezone.utc) + egypt_utc_offset()


def to_cairo(ts: dt.datetime) -> dt.datetime:
    if ts.tzinfo is None:
        return ts.replace(tzinfo=dt.timezone.utc) + egypt_utc_offset(ts)
    return ts.astimezone(CAIRO) if _HAVE_ZONEINFO else ts


def parse_hhmm(text: str) -> Tuple[int, int]:
    hh, mm = text.strip().split(":")
    return int(hh), int(mm)


def is_trading_day(day: dt.date) -> bool:
    """الأحد–الخميس أيام تداول (الجمعة والسبت عطلة)."""
    return day.weekday() in EGYPT_WEEKDAYS


def previous_trading_day(day: dt.date) -> dt.date:
    d = day - dt.timedelta(days=1)
    while not is_trading_day(d):
        d -= dt.timedelta(days=1)
    return d


def next_trading_day(day: dt.date) -> dt.date:
    d = day + dt.timedelta(days=1)
    while not is_trading_day(d):
        d += dt.timedelta(days=1)
    return d


def session_window(day: dt.date, open_hm: str = "10:00", close_hm: str = "14:30") -> Tuple[dt.datetime, dt.datetime]:
    """نافذة الجلسة بتوقيت القاهرة ليوم محدد."""
    o_h, o_m = parse_hhmm(open_hm)
    c_h, c_m = parse_hhmm(close_hm)
    base = dt.datetime(day.year, day.month, day.day, o_h, o_m)
    end = dt.datetime(day.year, day.month, day.day, c_h, c_m)
    if _HAVE_ZONEINFO:
        return base.replace(tzinfo=CAIRO), end.replace(tzinfo=CAIRO)
    off = egypt_utc_offset(dt.datetime(day.year, day.month, day.day))
    return base.replace(tzinfo=dt.timezone(off)), end.replace(tzinfo=dt.timezone(off))


def market_state(
    now: Optional[dt.datetime] = None,
    open_hm: str = "10:00",
    close_hm: str = "14:30",
    preopen_hm: str = "09:30",
) -> str:
    """حالة السوق: preopen | open | closed | holiday."""
    now = now or now_cairo()
    day = now.date()
    if not is_trading_day(day):
        return "holiday"
    p_h, p_m = parse_hhmm(preopen_hm)
    o_h, o_m = parse_hhmm(open_hm)
    c_h, c_m = parse_hhmm(close_hm)
    minutes = now.hour * 60 + now.minute
    if minutes < p_h * 60 + p_m:
        return "closed"
    if minutes < o_h * 60 + o_m:
        return "preopen"
    if minutes <= c_h * 60 + c_m:
        return "open"
    return "closed"


def state_ar(state: str) -> str:
    return {
        "open": "مفتوح",
        "closed": "مغلق",
        "preopen": "ما قبل الافتتاح",
        "holiday": "عطلة",
    }.get(state, state)


def session_progress(now: Optional[dt.datetime] = None,
                     open_hm: str = "10:00", close_hm: str = "14:30") -> float:
    """نسبة времени المنقضي من الجلسة (0..1) — تستخدم لتقدير التحول للشمعة."""
    now = now or now_cairo()
    o_h, o_m = parse_hhmm(open_hm)
    c_h, c_m = parse_hhmm(close_hm)
    start = o_h * 60 + o_m
    end = c_h * 60 + c_m
    cur = now.hour * 60 + now.minute
    if cur <= start:
        return 0.0
    if cur >= end:
        return 1.0
    return (cur - start) / (end - start)
