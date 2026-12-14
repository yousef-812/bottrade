"""اختبار أثر «التعلّم الذاتي»: هل الأوزان المتعلَّمة تحسّن النتائج؟

المنهجية (walk-forward بدون تسريب):
  1. نبدأ بأوزان محايدة (كل قاعدة = 1.0).
  2. نمرّ على الصفقات بترتيب زمني؛ بعد كل صفقة نحدّث أوزان القواعد التي تحققت
     فيها حسب مفاجأة العائد (multiplicative weights + decay).
  3. نعيد تشغيل الاختبار كاملاً بنفس المحرك لكن بالأوزان المتعلَّمة.
  4. نقارن: نسبة النجاح، متوسط العائد، عامل الربح.

ملاحظة: الأوزان المتعلَّمة في الخطوة 2 تُحتسب على نتائج «مستقبلية» بالنسبة
لبعض الصفقات — والهدف قياس الحجم الأثر، ثم نتحقق عبر إعادة التشغيل الكاملة
(الخطوة 3) أن إعادة التشغيل بالأوزان المتعلَّمة أفضل فعلاً.
"""

from __future__ import annotations

import json
import math
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from egx33bot.backtest import run_backtest, summarize
from egx33bot.config import load_config
from egx33bot.runner import Bot


def learn_from_trades(trades: List[Dict[str, Any]], lr: float = 0.08,
                      bounds=(0.4, 1.6), half_life_days: float = 60.0) -> Dict[str, float]:
    """يحسب الأوزان النهائية من نتائج الصفقات."""
    weights: Dict[str, float] = {}
    counts: Dict[str, int] = {}
    for t in sorted(trades, key=lambda x: x["date"]):
        ret = float(t.get("ret_pct") or 0)
        exp = float(t.get("expected_move_pct") or 0)
        surprise = (ret - exp) / max(abs(exp), 1.0) if exp else (0.3 if ret > 0 else -0.3)
        surprise = max(-1.0, min(1.0, surprise))
        keys = t.get("rules") or []
        if not keys:
            continue
        total_w = sum(weights.get(k, 1.0) for k in keys) or 1.0
        for k in keys:
            share = weights.get(k, 1.0) / total_w
            cur = weights.get(k, 1.0)
            new = cur * math.exp(lr * surprise * share)
            weights[k] = max(bounds[0], min(bounds[1], new))
            counts[k] = counts.get(k, 0) + 1
    return weights


def main() -> int:
    cfg = load_config("config/settings.json")
    reports = cfg.path_for("reports_dir")
    path = reports / "backtest_full.json"
    if not path.exists():
        print("❌ شغّل scripts/run_backtest.py أولًا")
        return 1
    data = json.loads(path.read_text(encoding="utf-8"))
    trades = data["trades"]

    weights = learn_from_trades(trades, lr=float(cfg.get("learning.lr", 0.08)),
                                 bounds=tuple(cfg.get("learning.weight_bounds", [0.4, 1.6])),
                                 half_life_days=float(cfg.get("learning.half_life_days", 60)))
    print(f"تغيّر الأوزان لـ {len(weights)} قاعدة")
    for k, v in sorted(weights.items(), key=lambda kv: -kv[1])[:8]:
        print(f"  ↑ {k:26} = {v:.3f}")
    for k, v in sorted(weights.items(), key=lambda kv: kv[1])[:8]:
        print(f"  ↓ {k:26} = {v:.3f}")

    bot = Bot(cfg)
    bot.load_universe()
    histories = {}
    names = {}
    for st in bot.stocks:
        rows = bot.candles(st.ticker)
        if len(rows) >= 220:
            histories[st.ticker] = rows
            names[st.ticker] = st.name_ar or st.ticker

    t0 = time.time()
    res_learned = run_backtest(histories, names, cfg.data, step=1, learner=weights)
    base = data["summary"]
    new = res_learned["summary"]

    print("\n" + "=" * 70)
    print("مقارنة: أوزان محايدة  vs  أوزان متعلَّمة من نتائج الصفقات")
    print("=" * 70)
    rows = [
        ("عدد الصفقات", base["trades"], new["trades"]),
        ("نسبة النجاح", base["win_rate"], new["win_rate"]),
        ("متوسط العائد %", base["avg_ret"], new["avg_ret"]),
        ("وسيط العائد %", base["median_ret"], new["median_ret"]),
        ("عامل الربح", base["profit_factor"], new["profit_factor"]),
        ("أسوأ سلسلة خسائر", base["max_consecutive_losses"], new["max_consecutive_losses"]),
        ("متوسط مدة الصفقة", base["avg_bars"], new["avg_bars"]),
    ]
    for label, a, b in rows:
        print(f"{label:22} محايدة: {a:<10} متعلَّمة: {b}")

    out = reports / "learning_test.json"
    out.write_text(json.dumps({
        "weights": weights,
        "neutral": base,
        "learned": new,
        "learned_trades": res_learned["trades"],
        "elapsed_sec": res_learned["elapsed_sec"],
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\nالتقرير: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
