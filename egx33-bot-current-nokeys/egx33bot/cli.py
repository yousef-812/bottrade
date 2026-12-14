"""واجهة سطر الأوامر للروبوت.

أمثلة:
  python -m egx33bot.cli universe update      # تحديث قائمة EGX33 من البورصة
  python -m egx33bot.cli data update          # تنزيل 5 سنوات من الشموع
  python -m egx33bot.cli scan                 # مسح واحد وتوليد إشارات
  python -m egx33bot.cli run                  # التشغيل المستمر داخل الجلسة
  python -m egx33bot.cli serve                # خادم الويب + API للأندرويد
  python -m egx33bot.cli backtest --step 1    # الاختبار التاريخي
  python -m egx33bot.cli report               # تقرير الأداء
  python -m egx33bot.cli approve 12           # موافقة على إشارة
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

from .config import load_config
from .logs import setup_logging


def _bootstrap(args):
    cfg = load_config(args.config)
    cfg.ensure_dirs()
    logger = setup_logging(cfg.path_for("logs_dir"), level=args.log_level)
    return cfg, logger


def _cmd_universe(args, cfg, logger):
    from .universe import update_universe, load_universe, diff_summary
    if args.action == "update":
        res = update_universe(cfg, logger)
        print(("✅ " if res.get("ok") else "❌ ") + diff_summary(res))
        return 0 if res.get("ok") else 1
    stocks, info = load_universe(cfg)
    print(f"{info.index_name_ar} ({info.index}) — {info.count} سهم — آخر تحديث {info.as_of}")
    print(f"المصدر: {info.source or '—'} | {info.source_url}")
    for w in info.warnings:
        print("⚠️ ", w)
    for s in stocks:
        print(f"  {s.ticker:8} {s.name_ar}")
    return 0


def _cmd_data(args, cfg, logger):
    from .runner import Bot
    bot = Bot(cfg, logger)
    bot.load_universe()
    res = bot.refresh_history()
    ok = sum(1 for v in res.values() if v > 0)
    print(f"✅ نُزّلت البيانات: {ok}/{len(res)} سهم")
    for tk, n in sorted(res.items()):
        if n == 0:
            print("  ⚠️ ", tk, "— لا توجد بيانات")
    return 0


def _cmd_scan(args, cfg, logger):
    from .runner import Bot
    bot = Bot(cfg, logger)
    bot.load_universe()
    res = bot.scan()
    if res.get("ok") is False:
        print("⛔ " + str(res.get("reason") or res.get("error") or "المسح مرفوض"))
        return 2
    print(f"الجلسة {res['session']} — {len(res['created'])} إشارة جديدة / {len(res['skipped'])} متجاوز")
    for sig in res["created"]:
        print("-" * 60)
        print(sig.get("message", ""))
    if args.verbose:
        for sk in res["skipped"]:
            print(f"  ⊘ {sk['ticker']}: {sk['reason']}")
    return 0


def _cmd_run(args, cfg, logger):
    from .runner import Bot
    bot = Bot(cfg, logger)
    bot.load_universe()
    bot.run(interval_seconds=args.interval, once=args.once)
    return 0


def _cmd_serve(args, cfg, logger):
    from .runner import Bot
    from .server import serve
    bot = Bot(cfg, logger)
    # Auto (التنفيذ التلقائي) بيتقرأ من قاعدة بيانات الحالة على الفوليوم،
    # فبيفضل زي ما المستخدم ظبطه في التطبيق ومش بيتصفّر مع النشر أو إعادة التشغيل.
    serve(cfg, bot=bot, block=True,
          scan=not getattr(args, "no_scan", False),
          interval=getattr(args, "interval", 300))
    return 0


def _cmd_pc(args, cfg, logger):
    """نسخة الكمبيوتر: يشغّل الخادم والماسح ويفتح الواجهة في المتصفح."""
    from .runner import Bot
    from .server import serve, local_ips
    bot = Bot(cfg, logger)
    port = int(cfg.get("approval.server_port", 8765))
    url = f"http://127.0.0.1:{port}/"
    httpd = serve(cfg, bot=bot, block=False,
                  scan=not getattr(args, "no_scan", False),
                  interval=getattr(args, "interval", 300))
    print("")
    print("  ✅  محترف تداول EGX33 - الشريعة — نسخة الكمبيوتر شغّالة")
    print(f"  🖥️   الواجهة: {url}")
    for ip in local_ips():
        if not ip.startswith("127."):
            print(f"  📱  من التليفون (نفس الشبكة): http://{ip}:{port}/")
    print("  ⛔  إيقاف: Ctrl+C  (أو: touch data/state/KILL لإيقاف التنفيذ فورًا)")
    print("")
    if not getattr(args, "no_open", False):
        _open_browser(url)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nتم الإيقاف")
    finally:
        try:
            httpd.shutdown()
            httpd.server_close()
        except Exception:
            pass
    return 0


def _open_browser(url: str) -> None:
    """يفتح المتصفح الافتراضي (بدون تجنّب)."""
    try:
        import webbrowser
        webbrowser.open(url)
    except Exception:
        pass


def _cmd_backtest(args, cfg, logger):
    from .backtest import run_backtest
    from .runner import Bot
    bot = Bot(cfg, logger)
    bot.load_universe()
    histories: Dict[str, List[Dict[str, Any]]] = {}
    names: Dict[str, str] = {}
    for st in bot.stocks:
        rows = bot.candles(st.ticker)
        if len(rows) >= 220:
            histories[st.ticker] = rows
            names[st.ticker] = st.name_ar or st.ticker

    def progress(i, total, ticker, n):
        if args.verbose:
            print(f"  [{i}/{total}] {ticker}: {n} صفقة", flush=True)

    res = run_backtest(histories, names, cfg.data, step=args.step, progress=progress)
    out = cfg.path_for("reports_dir") / "backtest.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    s = res["summary"]
    print("\n=== نتائج الاختبار التاريخي ===")
    print(f"الأسهم: {res['universe_size']} | الصفقات: {s['trades']} | المدة: {res['elapsed_sec']} ثانية")
    print(f"نسبة النجاح: {s['win_rate']} | متوسط العائد: {s['avg_ret']}% | وسيط: {s['median_ret']}%")
    print(f"أقصى سلسلة خسائر: {s['max_consecutive_losses']} | أقصى تراجع: {s['max_drawdown_pct']}%")
    print(f"عامل الربح: {s['profit_factor']} | متوسط مدة الصفقة: {s['avg_bars']} جلسة")
    print(f"المؤشر (محفظة متساوية): {res['benchmark']}")
    print(f"التقرير: {out}")
    return 0


def _cmd_report(args, cfg, logger):
    from .report import write_report
    from .runner import Bot
    bot = Bot(cfg, logger)
    bot.load_universe()
    path = write_report(cfg, bot.store, bot.learner, extra={"telegram": bot.telegram.status()})
    print(f"✅ التقرير: {path}")
    return 0


def _cmd_signals(args, cfg, logger):
    from .runner import Bot
    bot = Bot(cfg, logger)
    rows = bot.store.signals(status=args.status, limit=args.limit)
    for r in rows:
        print(f"#{r['id']:4} {r['session']} {r['ticker']:8} {r['direction']:4} "
              f"{r['status']:9} دخول {r['entry_low']}-{r['entry_high']} "
              f"هدف {r['target1']}/{r['target2']} وقف {r['stop']} RR {r['rr']} "
              f"نتيجة {r['outcome']} {r['ret_pct']}")
    print(f"الإجمالي: {len(rows)}")
    return 0


def _cmd_approve(args, cfg, logger):
    from .runner import Bot
    bot = Bot(cfg, logger)
    res = bot.desk.approve(args.id, by="cli", note=args.note)
    if not res.get("ok"):
        print("❌ ", res.get("error"))
        return 1
    out = bot.execute_signal(args.id, confirm=getattr(args, "confirm", None))
    if out.get("ok"):
        r = out.get("result", {})
        print(f"✅ تمت الموافقة على الإشارة #{args.id} — الأمر: {r.get('order_id')} ({r.get('mode')})")
    else:
        print("⚠️  تمت الموافقة لكن التنفيذ متوقف:", out.get("error"))
    if out.get("ticket"):
        print()
        print(out["ticket"])
    return 0


def _cmd_ticket(args, cfg, logger):
    from .runner import Bot
    from .execution import manual_ticket
    bot = Bot(cfg, logger)
    sig = bot.store.get_signal(args.id)
    if not sig:
        print("❌ الإشارة غير موجودة")
        return 1
    print(manual_ticket(sig))
    return 0


def _cmd_execution(args, cfg, logger):
    from .runner import Bot
    bot = Bot(cfg, logger)
    bot.load_universe()
    pol = bot.policy
    print(f"الوضع          : {'حي (live)' if pol.live else 'ورقي (paper)'}")
    if pol.live:
        print(f"تأكيد الإرسال  : {'مطلوب (LIVE)' if pol.require_live_confirm else 'غير مطلوب'}")
    print(f"سقف قيمة الأمر: {pol.max_order_value:,.0f} ج")
    print(f"أوامر/اليوم    : {pol.max_daily_orders}")
    print(f"سقف خسارة اليوم: {pol.max_daily_loss:,.0f} ج")
    print(f"الإيقاف الطارئ : {'مفعّل' if pol.killed() else 'غير مفعّل'}")
    print(f"الوسيط         : {getattr(bot.broker, 'name', '?')}")
    print(f"معدّل الإرسال  : {getattr(bot.broker, 'configured', False)}")
    return 0


def _cmd_reject(args, cfg, logger):
    from .runner import Bot
    bot = Bot(cfg, logger)
    res = bot.desk.reject(args.id, by="cli", note=args.note)
    print(("✅ تم الرفض" if res.get("ok") else "❌ " + str(res.get("error"))))
    return 0 if res.get("ok") else 1


def _cmd_status(args, cfg, logger):
    from .runner import Bot
    from .server import Api
    bot = Bot(cfg, logger)
    bot.load_universe()
    api = Api(bot, cfg)
    st = api.status()
    print(json.dumps(st, ensure_ascii=False, indent=1))
    return 0


def _cmd_test(args, cfg, logger):
    import unittest
    loader = unittest.TestLoader()
    suite = loader.discover(str(cfg.root / "tests"), pattern="test_*.py")
    runner = unittest.TextTestRunner(verbosity=2)
    return 0 if runner.run(suite).wasSuccessful() else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="egx33bot", description="محترف تداول EGX33 - الشريعة")
    ap.add_argument("--config", default=None, help="مسار ملف الإعدادات")
    ap.add_argument("--log-level", default="INFO")
    sub = ap.add_subparsers(dest="command", required=True)

    p = sub.add_parser("universe", help="قائمة أسهم مؤشر الشريعة")
    p.add_argument("action", choices=["update", "show"])
    p.set_defaults(func=_cmd_universe)

    p = sub.add_parser("data", help="تحديث البيانات التاريخية")
    p.add_argument("action", choices=["update"])
    p.set_defaults(func=_cmd_data)

    p = sub.add_parser("scan", help="مسح واحد وتوليد إشارات")
    p.add_argument("--verbose", action="store_true")
    p.set_defaults(func=_cmd_scan)

    p = sub.add_parser("run", help="التشغيل المستمر")
    p.add_argument("--interval", type=int, default=300)
    p.add_argument("--once", action="store_true")
    p.set_defaults(func=_cmd_run)

    p = sub.add_parser("serve", help="خادم الويب/API (+ الماسح المستمر)")
    p.add_argument("--no-scan", action="store_true", help="من غير الماسح المستمر")
    p.add_argument("--interval", type=int, default=300)
    p.set_defaults(func=_cmd_serve)

    p = sub.add_parser("pc", help="نسخة الكمبيوتر: خادم + ماسح + فتح الواجهة في المتصفح")
    p.add_argument("--no-scan", action="store_true", help="من غير الماسح المستمر")
    p.add_argument("--interval", type=int, default=300)
    p.add_argument("--no-open", action="store_true", help="من غير فتح المتصفح")
    p.set_defaults(func=_cmd_pc)

    p = sub.add_parser("backtest", help="الاختبار التاريخي")
    p.add_argument("--step", type=int, default=1)
    p.add_argument("--verbose", action="store_true")
    p.set_defaults(func=_cmd_backtest)

    p = sub.add_parser("report", help="تقرير الأداء")
    p.set_defaults(func=_cmd_report)

    p = sub.add_parser("signals", help="عرض الإشارات")
    p.add_argument("--status", default=None)
    p.add_argument("--limit", type=int, default=50)
    p.set_defaults(func=_cmd_signals)

    p = sub.add_parser("approve", help="موافقة على إشارة")
    p.add_argument("id", type=int)
    p.add_argument("--note", default="")
    p.add_argument("--confirm", default="", help="اكتب LIVE لتأكيد الإرسال في الوضع الحي")
    p.set_defaults(func=_cmd_approve)

    p = sub.add_parser("ticket", help="تذكرة تنفيذ يدوي لإشارة")
    p.add_argument("id", type=int)
    p.set_defaults(func=_cmd_ticket)

    p = sub.add_parser("execution", help="حالة طبقة التنفيذ والأمان")
    p.set_defaults(func=_cmd_execution)

    p = sub.add_parser("reject", help="رفض إشارة")
    p.add_argument("id", type=int)
    p.add_argument("--note", default="")
    p.set_defaults(func=_cmd_reject)

    p = sub.add_parser("status", help="حالة الروبوت")
    p.set_defaults(func=_cmd_status)

    p = sub.add_parser("test", help="تشغيل الاختبارات")
    p.set_defaults(func=_cmd_test)

    args = ap.parse_args(argv)
    cfg, logger = _bootstrap(args)
    try:
        return args.func(args, cfg, logger)
    except KeyboardInterrupt:
        print("\nتم الإيقاف")
        return 0


if __name__ == "__main__":
    sys.exit(main())
