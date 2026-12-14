"""اختبارات الوحدة — المنطق الأساسي للروبوت.

تغطي: المؤشرات، أنماط الشموع، الدعم/المقاومة، موجة إليوت، السيولة،
قواعد الإشارة، إدارة المخاطر، التنسيق، بوابة الموافقات، وحرس الجلسة.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from egx33bot.analysis import elliott, forecast, indicators, levels, liquidity, patterns
from egx33bot.analysis.engine import analyze
from egx33bot.alerts.formatter import DISCLAIMER, format_signal
from egx33bot.alerts.telegram import Telegram
from egx33bot.approvals import ApprovalDesk
from egx33bot.clock import is_trading_day, market_state, now_cairo
from egx33bot.config import load_config
from egx33bot.session import SessionGuard
from egx33bot.signals import generator, risk, rules
from egx33bot.store import Store
from egx33bot.universe import read_universe_csv, write_universe_csv, Stock

ROOT = Path(__file__).resolve().parent.parent


def synth(n=400, start=10.0, drift=0.0005, vol=0.02, seed=7):
    """سلسلة شموع اصطناعية."""
    import random
    rnd = random.Random(seed)
    out = []
    price = start
    for i in range(n):
        o = price
        c = max(0.5, price * (1 + rnd.gauss(drift, vol)))
        h = max(o, c) * (1 + abs(rnd.gauss(0, vol * 0.4)))
        l = min(o, c) * (1 - abs(rnd.gauss(0, vol * 0.4)))
        v = 1_000_000 * (1 + abs(rnd.gauss(0, 0.4)))
        out.append({"date": f"2024-{(i // 28) % 12 + 1:02d}-{i % 28 + 1:02d}",
                    "open": o, "high": h, "low": l, "close": c, "volume": v})
        price = c
    return out


class TestIndicators(unittest.TestCase):
    def test_sma(self):
        s = indicators.sma([1, 2, 3, 4, 5], 3)
        self.assertIsNone(s[0])
        self.assertAlmostEqual(s[2], 2.0)
        self.assertAlmostEqual(s[4], 4.0)

    def test_rsi_bounds(self):
        closes = [10 + (i % 7) * 0.1 for i in range(80)]
        r = indicators.rsi(closes, 14)
        vals = [x for x in r if x is not None]
        self.assertTrue(all(0 <= v <= 100 for v in vals))
        self.assertTrue(len(vals) > 50)

    def test_rsi_all_up_is_100(self):
        r = indicators.rsi([i * 1.0 for i in range(40)], 14)
        self.assertAlmostEqual(r[-1], 100.0, places=4)

    def test_atr_positive(self):
        candles = synth(120)
        a = indicators.atr([c["high"] for c in candles], [c["low"] for c in candles],
                           [c["close"] for c in candles], 14)
        self.assertGreater(a[-1], 0)

    def test_macd_hist(self):
        candles = synth(200)
        closes = [c["close"] for c in candles]
        line, sig, hist = indicators.macd(closes)
        self.assertIsNotNone(hist[-1])
        self.assertAlmostEqual(hist[-1], line[-1] - sig[-1], places=9)

    def test_bollinger_order(self):
        candles = synth(100)
        closes = [c["close"] for c in candles]
        mid, up, lo, w = indicators.bollinger(closes, 20, 2.0)
        self.assertGreater(up[-1], mid[-1])
        self.assertLess(lo[-1], mid[-1])

    def test_crossed_above(self):
        a = [1, 2, 3, 4]
        b = [3, 3, 3, 3]
        self.assertTrue(indicators.crossed_above(a, b, 3))


class TestPatterns(unittest.TestCase):
    def test_hammer_detected(self):
        candles = synth(60, drift=-0.002)
        c = dict(candles[-1])
        c.update({"open": 10.00, "high": 10.11, "low": 9.0, "close": 10.10})
        candles.append(c)
        res = patterns.detect(candles, atr_value=1.0, ma20_value=11.0)
        keys = [p.key for p in res["bullish"]]
        self.assertIn("hammer", keys)

    def test_bullish_engulfing(self):
        candles = synth(60)
        candles.append({"date": "2024-12-31", "open": 10.0, "high": 10.1, "low": 9.8, "close": 9.85, "volume": 1e6})
        candles.append({"date": "2025-01-01", "open": 9.80, "high": 10.4, "low": 9.75, "close": 10.35, "volume": 2e6})
        res = patterns.detect(candles, atr_value=0.4, ma20_value=9.5)
        self.assertIn("bullish_engulfing", [p.key for p in res["bullish"]])

    def test_bearish_engulfing(self):
        candles = synth(60)
        candles.append({"date": "2024-12-31", "open": 10.0, "high": 10.2, "low": 9.9, "close": 10.15, "volume": 1e6})
        candles.append({"date": "2025-01-01", "open": 10.20, "high": 10.25, "low": 9.6, "close": 9.65, "volume": 2e6})
        res = patterns.detect(candles, atr_value=0.4, ma20_value=10.5)
        self.assertIn("bearish_engulfing", [p.key for p in res["bearish"]])

    def test_no_pattern_on_empty(self):
        res = patterns.detect([], 1.0, 10.0)
        self.assertEqual(res["bullish"], [])


class TestLevels(unittest.TestCase):
    def test_pivots_and_levels(self):
        candles = synth(200)
        lv = levels.compute_levels(candles, atr_value=0.5, price=candles[-1]["close"])
        self.assertIn("supports", lv)
        self.assertIn("resistances", lv)
        self.assertTrue(all(s["price"] < candles[-1]["close"] for s in lv["supports"]))

    def test_round_numbers(self):
        r = levels.round_numbers(37.81)
        self.assertTrue(any(abs(x - 40.0) < 0.6 for x in r) or any(abs(x - 37.5) < 0.6 for x in r))


class TestElliott(unittest.TestCase):
    def test_state(self):
        candles = synth(300, drift=0.004, vol=0.03)
        st = elliott.classify(candles, atr_value=0.6, cfg={"min_pivot_pct": 4.0})
        self.assertIn(st.phase, ("impulse", "wave3", "wave5", "corrective", "unclear"))
        if st.target is not None:
            c = candles[-1]["close"]
            self.assertGreater(st.target, c * 0.7)
            self.assertLess(st.target, c * 1.4)


class TestLiquidity(unittest.TestCase):
    def test_filter_rejects_thin(self):
        candles = synth(60, vol=0.01)
        for c in candles:
            c["volume"] = 100
        liq = liquidity.compute(candles, None, {"liquidity": {"min_adtv_egp": 5_000_000}})
        self.assertFalse(liq["passes"])
        self.assertTrue(liq["reasons"])

    def test_filter_accepts_liquid(self):
        candles = synth(60)
        liq = liquidity.compute(candles, None, {"liquidity": {"min_adtv_egp": 5_000_000}})
        self.assertTrue(liq["passes"])


class TestForecast(unittest.TestCase):
    def test_analog(self):
        candles = synth(400)
        inds = indicators.compute_all(
            [c["open"] for c in candles], [c["high"] for c in candles],
            [c["low"] for c in candles], [c["close"] for c in candles],
            [c["volume"] for c in candles], {"indicators": {}})
        res = forecast.analog_forecast(candles, 0.5, inds["ma20"], inds["rsi14"], inds["vol_ma"])
        self.assertTrue(res["ok"])
        self.assertGreaterEqual(res["p_up"], 0.0)
        self.assertLessEqual(res["p_up"], 1.0)


class TestRulesAndRisk(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config(ROOT / "config" / "settings.json")

    def test_rules_are_numeric(self):
        for r in rules.ENTRY_RULES:
            self.assertTrue(r.label)
            self.assertTrue(r.group)
            self.assertIn(r.direction, ("bull", "bear"))

    def test_evaluate_groups(self):
        feats = {"above_ma20": True, "ma20_rising": True, "bull_pattern": True,
                 "bull_pattern_strength": 0.8, "rsi": 32, "rsi_recovering": True,
                 "macd_positive": True, "vol_spike": True, "at_support": True,
                 "close": 10.0, "ma20": 9.5, "atr": 0.5, "p_up": 0.6,
                 "ma20_below_ma50": False, "elliott_up": True}
        ev = rules.evaluate(feats, rules.ENTRY_RULES)
        self.assertGreaterEqual(ev["n_tools"], 3)
        self.assertTrue(ev["satisfied"])

    def test_confluence_requires_three_tools(self):
        feats = {"above_ma20": True, "close": 10.0, "ma20": 9.5, "atr": 0.5}
        ev = rules.evaluate(feats, rules.ENTRY_RULES)
        ok, why = generator._confluence_ok(ev["groups"], self.cfg.data)
        self.assertFalse(ok)
        self.assertTrue(why)

    def test_risk_plan_rr(self):
        candles = synth(300, drift=0.001)
        a = analyze(candles, ticker="TEST", cfg=self.cfg.data)
        plan = risk.build_plan(a, "bull", self.cfg.data, account_size=653280)
        self.assertGreater(plan["rr"], 0)
        self.assertLess(plan["stop"], plan["entry_ref"])
        self.assertGreater(plan["target2"], plan["target1"])
        self.assertGreater(plan["position"]["shares"], 0)

    def test_risk_rejects_wide_stop(self):
        candles = synth(300)
        a = analyze(candles, ticker="TEST", cfg=self.cfg.data)
        cfg = json.loads(json.dumps(self.cfg.data))
        cfg["signals"]["max_stop_pct"] = 0.01
        plan = risk.build_plan(a, "bull", cfg, account_size=653280)
        self.assertTrue(plan["rejects"])

    def test_generator_end_to_end(self):
        candles = synth(400, drift=0.003, vol=0.03)
        a = analyze(candles, ticker="TEST", name_ar="اختبار", cfg=self.cfg.data)
        res = generator.generate(a, "TEST", "اختبار", self.cfg.data, session="2025-01-01",
                                 account_size=653280)
        if res.get("ok"):
            self.assertGreaterEqual(res["rr"], 2.0)
            self.assertTrue(res["fingerprint"])
            self.assertLessEqual(res["stop"], res["entry_low"] + 1e-9)
        else:
            self.assertTrue(res.get("reason"))


class TestFormatter(unittest.TestCase):
    def test_format_verbatim(self):
        sig = {
            "name_ar": "السهم", "direction": "BUY",
            "entry_low": 10.0, "entry_high": 10.5,
            "target1": 11.5, "target2": 12.5, "stop": 9.5,
            "resistances": [11.5, 12.0, 12.5], "supports": [10.0, 9.5, 9.0],
            "note": "السهم مرجح الوصول إلى 11.50 ثم يتم إعادة التصحيح عند الدعوم 10.00 و9.50 و9.00",
        }
        msg = format_signal(sig)
        for label in ["فرصة شراء", "اسم السهم:", "منطقة الشراء:", "هدف ١:", "هدف ٢:",
                      "وقف الخسارة:", "المقاومات:", "الدعوم:", "ملحوظة:"]:
            self.assertIn(label, msg)
        self.assertIn(DISCLAIMER, msg)

    def test_sell_title(self):
        msg = format_signal({"name_ar": "س", "direction": "SELL", "entry_low": 1, "entry_high": 2,
                             "target1": 0.9, "target2": 0.8, "stop": 2.2})
        self.assertIn("فرصة بيع", msg)
        self.assertIn("منطقة البيع", msg)


class TestTelegram(unittest.TestCase):
    def test_dryrun_without_env(self):
        os.environ.pop("TELEGRAM_BOT_TOKEN", None)
        os.environ.pop("TELEGRAM_CHAT_ID", None)
        with tempfile.TemporaryDirectory() as tmp:
            tg = Telegram(outbox_dir=Path(tmp))
            res = tg.send("اختبار")
            self.assertFalse(res["sent"])
            self.assertEqual(res["mode"], "dryrun")
            self.assertTrue(list(Path(tmp).glob("outbox-*.txt")))

    def test_reads_env(self):
        os.environ["TELEGRAM_BOT_TOKEN"] = "123:abc"
        os.environ["TELEGRAM_CHAT_ID"] = "42"
        try:
            tg = Telegram()
            self.assertTrue(tg.enabled)
            self.assertEqual(tg.chat_id, "42")
        finally:
            os.environ.pop("TELEGRAM_BOT_TOKEN", None)
            os.environ.pop("TELEGRAM_CHAT_ID", None)


class TestStoreAndApprovals(unittest.TestCase):
    def test_signal_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = Store(Path(tmp) / "t.db")
            sid = st.insert_signal({
                "created_at": "2025-01-01 10:00:00", "session": "2025-01-01", "ticker": "X",
                "direction": "BUY", "status": "pending", "entry_low": 1, "entry_high": 2,
                "target1": 3, "target2": 4, "stop": 0.5, "rr": 4.0, "fingerprint": "abc",
            })
            self.assertIsNotNone(sid)
            self.assertIsNone(st.insert_signal({
                "created_at": "2025-01-01 10:00:00", "session": "2025-01-01", "ticker": "X",
                "direction": "BUY", "status": "pending", "fingerprint": "abc"}))
            desk = ApprovalDesk(st)
            self.assertEqual(len(desk.pending()), 1)
            self.assertTrue(desk.approve(sid)["ok"])
            self.assertFalse(desk.approve(sid)["ok"])  # لا موافقة مزدوجة
            self.assertTrue(desk.reject(99999)["error"])
            st.close()

    def test_stats(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = Store(Path(tmp) / "t2.db")
            self.assertEqual(st.stats()["total_signals"], 0)
            st.close()


class TestSessionGuard(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config(ROOT / "config" / "settings.json")
        self.guard = SessionGuard(self.cfg.data)

    def test_trading_days(self):
        import datetime as dt
        self.assertTrue(is_trading_day(dt.date(2026, 11, 25)))   # أربعاء
        self.assertFalse(is_trading_day(dt.date(2026, 11, 27)))  # جمعة
        self.assertFalse(is_trading_day(dt.date(2026, 11, 28)))  # سبت

    def test_halt_states(self):
        self.assertEqual(self.guard.halt_state(11.0, 10.0)["state"], "soft")
        self.assertEqual(self.guard.halt_state(12.5, 10.0)["state"], "hard")
        self.assertEqual(self.guard.halt_state(9.0, 10.0)["state"], "soft")
        self.assertEqual(self.guard.halt_state(10.5, 10.0)["state"], "none")
        lim = self.guard.limits(10.0)
        self.assertAlmostEqual(lim["soft_up"], 11.0, places=4)
        self.assertAlmostEqual(lim["hard_down"], 8.0, places=4)


class TestUniverseCsv(unittest.TestCase):
    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "u.csv"
            stocks = [Stock(ticker="ABC", isin="EGS1", name_ar="شركة", as_of="2026-01-01", source="test")]
            write_universe_csv(p, stocks, "2026-01-01", "test")
            back = read_universe_csv(p)
            self.assertEqual(len(back), 1)
            self.assertEqual(back[0].ticker, "ABC")
            self.assertEqual(back[0].name_ar, "شركة")


if __name__ == "__main__":
    unittest.main(verbosity=2)
