"""توليد تقرير الاختبار التاريخي الكامل + المقارنات (مؤشر الشريعة الرسمي)."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from egx33bot.backtest import run_backtest, summarize
from egx33bot.config import load_config
from egx33bot.providers.egx_official import EgxOfficial
from egx33bot.runner import Bot


def main() -> int:
    cfg = load_config("config/settings.json")
    cfg.ensure_dirs()
    bot = Bot(cfg)
    bot.load_universe()

    histories = {}
    names = {}
    for st in bot.stocks:
        rows = bot.candles(st.ticker)
        if len(rows) >= 220:
            histories[st.ticker] = rows
            names[st.ticker] = st.name_ar or st.ticker
    print(f"أسهم صالحة للاختبار: {len(histories)}", flush=True)

    t0 = time.time()
    def progress(i, total, ticker, n):
        print(f"  [{i}/{total}] {ticker}: {n} صفقة  ({time.time()-t0:.0f}s)", flush=True)

    res = run_backtest(histories, names, cfg.data, step=1, progress=progress)

    # المؤشر الرسمي (EGX 33 Shariah) للمقارنة
    off = EgxOfficial(cache_dir=cfg.path_for("universe_cache"))
    idx_rows = off.index_history("EGX_SHARIAH")
    index_bench = {}
    if idx_rows:
        first, last = idx_rows[0], idx_rows[-1]
        index_bench = {
            "from": first["date"], "to": last["date"], "sessions": len(idx_rows),
            "close_first": first["close"], "close_last": last["close"],
            "total_ret_pct": round((last["close"] / first["close"] - 1.0) * 100.0, 2),
            "source": "EGX official index history (EGX_SHARIAH)",
        }

    res["official_index"] = index_bench
    res["universe"] = {
        "index": "EGX_SHARIAH",
        "as_of": bot.universe_info.as_of if bot.universe_info else "",
        "count": len(bot.stocks),
    }
    res["generated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")

    out = cfg.path_for("reports_dir") / "backtest_full.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")

    s = res["summary"]
    print("\n" + "=" * 66)
    print("نتائج الاختبار التاريخي — محترف تداول EGX33 - الشريعة")
    print("=" * 66)
    print(f"الفترة            : {min(c['date'] for c in list(histories.values())[0])} → {max(c['date'] for c in list(histories.values())[0])}")
    print(f"الأسهم المختبَرة  : {res['universe_size']} | المدة: {res['elapsed_sec']} ثانية")
    print(f"إجمالي الصفقات   : {s['trades']}")
    print(f"نسبة النجاح      : {(s['win_rate'] or 0)*100:.1f}%")
    print(f"متوسط العائد     : {s['avg_ret']}% (وسيط {s['median_ret']}%)")
    print(f"عامل الربح       : {s['profit_factor']}")
    print(f"أسوأ سلسلة خسائر : {s['max_consecutive_losses']}")
    print(f"أقصى تراجع       : {s['max_drawdown_pct']}%")
    print(f"متوسط مدة الصفقة : {s['avg_bars']} جلسة")
    print(f"أفضل / أسوأ صفقة: {s.get('best')}% / {s.get('worst')}%")
    print(f"توزيع الخروج     : {s['by_reason']}")
    print(f"المؤشر المتساوي  : {res['benchmark']}")
    print(f"مؤشر الشريعة الرسمي: {index_bench}")
    print(f"\nالتقرير الكامل: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
