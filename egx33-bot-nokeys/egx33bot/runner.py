"""الحلقة الرئيسية: تحديث البيانات → مسح → إشارات → تنبيهات → متابعة المراكز."""

from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional, Sequence

from .alerts.formatter import DISCLAIMER, format_signal
from .alerts.telegram import Telegram
from .analysis.engine import analyze
from .approvals import ApprovalDesk, PaperBroker
from .clock import now_cairo
from .learning.online import OnlineLearner
from .providers.yahoo import YahooHistory
from .session import SessionGuard
from .signals import generator as gen
from .store import Store
from .universe import Stock, load_universe


class Bot:
    def __init__(self, cfg, logger=None):
        self.cfg = cfg
        self.logger = logger
        self.store = Store(cfg.path_for("db"))
        self.guard = SessionGuard(cfg.data)
        self.history = YahooHistory()
        self.learner = OnlineLearner(self.store, cfg.data, logger)
        self.telegram = Telegram(
            token_env=cfg.get("alerts.env_token", "TELEGRAM_BOT_TOKEN"),
            chat_env=cfg.get("alerts.env_chat", "TELEGRAM_CHAT_ID"),
            outbox_dir=cfg.path_for("outbox_dir"),
        )
        self.desk = ApprovalDesk(self.store, logger, float(cfg.get("approval.auto_expire_hours", 8)))
        self.broker = PaperBroker(self.store, logger)
        self.stocks: List[Stock] = []
        self.universe_info = None

    # ------------------------------------------------------------------ #
    def load_universe(self) -> None:
        self.stocks, self.universe_info = load_universe(self.cfg)
        if self.logger:
            self.logger.info(
                "قائمة %s: %d سهم (آخر تحديث %s) %s",
                self.universe_info.index_name_ar, self.universe_info.count,
                self.universe_info.as_of,
                ("— " + " | ".join(self.universe_info.warnings)) if self.universe_info.warnings else "",
            )

    # ------------------------------------------------------------------ #
    def refresh_history(self, years: Optional[int] = None) -> Dict[str, int]:
        """ينزّل التاريخ اليومي لكل سهم ويخزّنه محليًا (Yahoo + بديل عند الحاجة)."""
        rng = self.cfg.get("data.history_range", "5y")
        fallback = None
        out: Dict[str, int] = {}
        for st in self.stocks:
            try:
                rows = self.history.daily(st.ticker, rng=rng)
                if rows:
                    self.store.upsert_daily(st.ticker, rows, source="yahoo")
                    out[st.ticker] = len(rows)
                else:
                    out[st.ticker] = 0
                    if self.logger:
                        self.logger.warning("لا توجد بيانات من المزود لـ %s: %s", st.ticker, self.history.last_error)
                    self.store.log_error("history", f"{st.ticker}: no payload / {self.history.last_error}")
            except Exception as exc:
                out[st.ticker] = 0
                if self.logger:
                    self.logger.warning("فشل تحميل %s: %s | %s", st.ticker, exc, self.history.last_error)
                self.store.log_error("history", f"{st.ticker}: {exc} / {self.history.last_error}")
            time.sleep(0.6)

        # مزود بديل للأسهم التي لا يغطيها Yahoo
        missing = [st for st in self.stocks if out.get(st.ticker, 0) == 0]
        if missing:
            from .providers.stockanalysis import StockAnalysis
            fallback = fallback or StockAnalysis()
            for st in missing:
                try:
                    rows = fallback.daily(st.ticker)
                    if rows:
                        self.store.upsert_daily(st.ticker, rows, source="stockanalysis")
                        out[st.ticker] = len(rows)
                        if self.logger:
                            self.logger.info("مصدر بديل (stockanalysis) لـ %s: %d شمعة", st.ticker, len(rows))
                    else:
                        self.store.log_error("history", f"{st.ticker}: fallback لا توجد بيانات")
                except Exception as exc:
                    self.store.log_error("history", f"{st.ticker}: fallback {exc}")
                time.sleep(1.0)

        # ملء فجوة الجلسة الأخيرة: Yahoo قد يتأخر جلسة كاملة
        if bool(self.cfg.get("data.fill_gap", True)):
            from .providers.stockanalysis import StockAnalysis
            fallback = fallback or StockAnalysis()
            for st in self.stocks:
                last = self.store.last_daily_date(st.ticker)
                if not last:
                    continue
                try:
                    rows = fallback.daily(st.ticker)
                    newer = [r for r in rows if r[0] > last]
                    if newer:
                        self.store.upsert_daily(st.ticker, newer, source="stockanalysis")
                        if self.logger:
                            self.logger.info("ملء فجوة %s: %s (%d شمعة)", st.ticker, newer[-1][0], len(newer))
                except Exception as exc:
                    self.store.log_error("history", f"fill_gap {st.ticker}: {exc}")
                time.sleep(0.8)
        return out

    def candles(self, ticker: str) -> List[Dict[str, Any]]:
        return self.store.daily(ticker, limit=1500)

    def last_close(self, ticker: str) -> Optional[float]:
        rows = self.store.daily(ticker, limit=2)
        return rows[-1]["close"] if rows else None

    # ------------------------------------------------------------------ #
    def analyze_one(self, st: Stock):
        candles = self.candles(st.ticker)
        if len(candles) < 120:
            return None
        try:
            return analyze(
                candles, ticker=st.ticker, name_ar=st.name_ar or st.ticker,
                cfg=self.cfg.data, market_cap=None,
            )
        except Exception as exc:
            self.store.log_error("analyze", f"{st.ticker}: {exc}")
            if self.logger:
                self.logger.warning("فشل تحليل %s: %s", st.ticker, exc)
            return None

    # ------------------------------------------------------------------ #
    def scan(self, notify: bool = True) -> Dict[str, Any]:
        """يمسح كل الأسهم ويولّد إشارات جديدة (بانتظار الموافقة)."""
        session = time.strftime("%Y-%m-%d")
        learner_weights = self.learner.rule_weights()
        account = float(self.cfg.get("risk.account_size", 0) or 0)
        created: List[Dict[str, Any]] = []
        skipped: List[Dict[str, Any]] = []
        max_per_session = int(self.cfg.get("signals.max_signals_per_session", 5))
        already_today = len(self.store.signals(session=session, limit=500))

        for st in self.stocks:
            if already_today + len(created) >= max_per_session:
                break
            analysis = self.analyze_one(st)
            if not analysis:
                continue
            feats = analysis.features
            direction = "bull"
            if feats.get("p_up") is not None and feats["p_up"] < 0.45:
                direction = "bear"
            threshold = float(self.cfg.get("signals.min_score", 0.55))
            threshold = self.learner.adjusted_threshold(st.ticker, threshold)
            local_cfg = dict(self.cfg.data)
            local_cfg["signals"] = dict(local_cfg.get("signals", {}))
            local_cfg["signals"]["min_score"] = threshold

            res = gen.generate(
                analysis, st.ticker, st.name_ar or st.ticker, local_cfg,
                learner=learner_weights, session=session, account_size=account,
                direction=direction,
            )
            if not res.get("ok"):
                skipped.append({"ticker": st.ticker, "reason": res.get("reason", "")})
                continue

            # منع التكرار: نفس البصمة أو نفس السهم في نفس الجلسة
            dup = self.store.conn.execute(
                "SELECT id,status,fingerprint FROM signals WHERE ticker=? AND session=? AND direction=?",
                (st.ticker, session, res["direction"]),
            ).fetchall()
            if dup:
                skipped.append({"ticker": st.ticker, "reason": f"مكررة ({len(dup)} إشارة سابقة في نفس الجلسة)"})
                continue

            message = format_signal(res, disclaimer=DISCLAIMER,
                                     include_disclaimer=bool(self.cfg.get("alerts.include_disclaimer", True)))
            row = gen.signal_to_row(res, session, st.isin, st.name_en, message)
            row["created_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            new_id = self.store.insert_signal(row)
            if new_id is None:
                skipped.append({"ticker": st.ticker, "reason": "بصمة مكررة"})
                continue
            res["id"] = new_id
            res["message"] = message
            created.append(res)

            if notify and bool(self.cfg.get("alerts.telegram_enabled", True)):
                send = self.telegram.send(message)
                res["notified"] = send.get("mode")

        if self.logger:
            self.logger.info("مسح: %d إشارة جديدة، %d سهم متجاوز", len(created), len(skipped))
        self.store.log_scan("session", {"session": session, "created": len(created)})
        return {"session": session, "created": created, "skipped": skipped}

    # ------------------------------------------------------------------ #
    def update_outcomes(self) -> int:
        """يقيّم الإشارات المنفّذة على بيانات الشموع → نجاح/فشل (لتعلّم النموذج)."""
        closed = 0
        for sig in self.store.signals(status="approved", limit=200):
            candles = self.candles(sig["ticker"])
            if len(candles) < 2:
                continue
            sig_date = sig["session"]
            idx = next((i for i, c in enumerate(candles) if c["date"] == sig_date), None)
            if idx is None or idx + 1 >= len(candles):
                continue
            entry = candles[idx + 1]["open"] or sig["entry_low"]
            stop = sig["stop"]
            tp1, tp2 = sig["target1"], sig["target2"]
            exit_price = None
            outcome = None
            bars_held = 0
            for k in range(idx + 1, min(idx + 1 + 12, len(candles))):
                c = candles[k]
                bars_held = k - idx
                if stop and c["low"] <= stop:
                    exit_price, outcome = stop, "loss"
                    break
                if tp1 and c["high"] >= tp1:
                    if tp2 and c["high"] >= tp2:
                        exit_price, outcome = tp2, "win"
                    else:
                        exit_price, outcome = tp1, "win"
                    break
            if outcome is None and bars_held >= int(self.cfg.get("signals.max_holding_days", 10)):
                last_c = candles[min(idx + 1 + 12, len(candles) - 1)]
                exit_price, outcome = last_c["close"], "win" if last_c["close"] > entry else "loss"
            if outcome is None:
                continue
            ret = ((exit_price - entry) / entry * 100.0) * (1 if sig["direction"] == "BUY" else -1)
            self.store.update_signal(
                sig["id"], outcome=outcome, outcome_at=candles[min(idx + 1 + 12, len(candles) - 1)]["date"],
                exit_price=exit_price, ret_pct=round(ret, 3), bars_held=bars_held, status="executed",
            )
            self.learner.update_from_signal(sig, ret)
            closed += 1
        if closed and self.logger:
            self.logger.info("تم إغلاق %d إشارة وتحديث أوزان التعلّم", closed)
        return closed

    # ------------------------------------------------------------------ #
    def run(self, interval_seconds: int = 300, once: bool = False) -> None:
        """حلقة التشغيل: تعمل داخل الجلسة فقط وتتوقف خارجها."""
        if self.logger:
            self.logger.info("بدء التشغيل — المتابعة كل %d ثانية", interval_seconds)
        self.load_universe()
        while True:
            state = self.guard.state()
            try:
                if state == "open":
                    self.update_outcomes()
                    self.scan()
                else:
                    if self.logger:
                        self.logger.info("السوق %s — لا مسح. التالي: %s",
                                         self.guard.state_ar(), self.guard.next_open().strftime("%Y-%m-%d %H:%M"))
            except Exception as exc:
                self.store.log_error("run", str(exc))
                if self.logger:
                    self.logger.exception("خطأ في الحلقة: %s", exc)
            if once:
                break
            wait = interval_seconds
            if state != "open":
                # خارج الجلسة: انتظر حتى أقرب افتتاح (بحد أقصى 30 دقيقة)
                nxt = self.guard.next_open()
                wait = int(min(1800, max(60, (nxt - now_cairo()).total_seconds())))
            time.sleep(wait)
