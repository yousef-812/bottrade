"""الحلقة الرئيسية: تحديث البيانات → مسح → إشارات → تنبيهات → متابعة المراكز."""

from __future__ import annotations

import json
import os
import time
from typing import Any, Dict, List, Optional, Sequence

from . import freshness
from .alerts.formatter import DISCLAIMER, format_signal
from .alerts.telegram import Telegram
from .analysis.engine import analyze
from .approvals import ApprovalDesk, PaperBroker
from .auto import load as load_auto, record_run as record_auto_run
from .execution import ExecutionPolicy, RestBroker, available_cash, log_order, manual_ticket
from .clock import now_cairo
from .learning.online import OnlineLearner
from .providers.yahoo import YahooHistory
from .providers.younit_history import YounitHistory
from .session import SessionGuard
from .signals import generator as gen
from .store import Store
from .universe import Stock, load_universe


# لو التوقيع نفسه مش متاح (SignerUnavailable) مفيش فايدة من إعادة المحاولة كل دقيقة.
_SIGNER_COOLDOWN: Dict[str, float] = {"until": 0.0}


def signer_blocked_seconds() -> float:
    left = _SIGNER_COOLDOWN.get("until", 0.0) - time.time()
    return left if left > 0 else 0.0


def read_account(reader) -> Dict[str, Any]:
    """قراءة رصيد طازجة للتنفيذ (fresh=True)، مع توافق مع المحولات القديمة."""
    if reader is None:
        return {}
    try:
        return reader(fresh=True)
    except TypeError:
        return reader()


class Bot:
    def __init__(self, cfg, logger=None):
        self.cfg = cfg
        self.logger = logger
        self.store = Store(cfg.path_for("db"))
        self.guard = SessionGuard(cfg.data)
        provider = str(cfg.get("data.provider", "yahoo")).lower()
        if provider == "younit":
            self.history = YounitHistory()
        else:
            if provider != "yahoo" and logger:
                logger.warning("مزود بيانات غير معروف %r — استخدام yahoo", provider)
            self.history = YahooHistory()
        self.learner = OnlineLearner(self.store, cfg.data, logger)
        self.telegram = Telegram(
            token_env=cfg.get("alerts.env_token", "TELEGRAM_BOT_TOKEN"),
            chat_env=cfg.get("alerts.env_chat", "TELEGRAM_CHAT_ID"),
            outbox_dir=cfg.path_for("outbox_dir"),
        )
        self.desk = ApprovalDesk(self.store, logger, float(cfg.get("approval.auto_expire_hours", 8)))
        self.policy = ExecutionPolicy.from_config(cfg.data)
        broker_kind = str(cfg.get("execution.broker", "paper")).lower()
        live = bool(cfg.get("execution.live", False))
        if broker_kind == "younit":
            from .providers.younit import YounitBroker
            self.broker = YounitBroker(dry_run=not live)
        elif broker_kind == "rest":
            self.broker = RestBroker(dry_run=not live)
        else:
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
    def refresh_history(self, years: Optional[int] = None, record: bool = True) -> Dict[str, int]:
        """ينزّل التاريخ اليومي لكل سهم ويخزّنه محلياً من مزود البيانات المختار."""
        rng = self.cfg.get("data.history_range", "5y")
        source = self.history.name
        fallback = None
        out: Dict[str, int] = {}
        fetched: Dict[str, List[List[Any]]] = {}
        for st in self.stocks:
            try:
                rows = self.history.daily(st.ticker, rng=rng)
                fetched[st.ticker] = rows
                if rows:
                    if source == "younit":
                        self.store.delete_daily_except_source(st.ticker, source)
                    self.store.upsert_daily(st.ticker, rows, source=source)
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
            time.sleep(1.2 if source == "younit" else 0.6)

        # محاولة تانية للمزود الأساسي للأسهم اللي رجعت فاضية (429 في نص القائمة):
        # نفس المزود بعد تهدئة أطول، مرة واحدة بس، قبل أي مزود بديل.
        missing = [st for st in self.stocks if out.get(st.ticker, 0) == 0]
        if missing and source == "younit":
            if self.logger:
                self.logger.info("محاولة تانية لـ %d سهم: %s", len(missing),
                                 ", ".join(s.ticker for s in missing))
            time.sleep(5.0)
            for st in missing:
                try:
                    rows = self.history.daily(st.ticker, rng=rng)
                    if rows:
                        self.store.upsert_daily(st.ticker, rows, source=source)
                        out[st.ticker] = len(rows)
                        if self.logger:
                            self.logger.info("محاولة تانية ناجحة لـ %s: %d شمعة", st.ticker, len(rows))
                    else:
                        self.store.log_error(
                            "history", f"{st.ticker}: retry no payload / {self.history.last_error}")
                except Exception as exc:
                    self.store.log_error("history", f"{st.ticker}: retry {exc}")
                time.sleep(3.0)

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

        # ملء فجوة الجلسة الأخيرة: لو المصدر Younit نستخدم نفس بياناته،
        # وإلا نستخدم stockanalysis زي ما كان.
        if bool(self.cfg.get("data.fill_gap", True)):
            from .providers.stockanalysis import StockAnalysis
            fallback = fallback or StockAnalysis()
            for st in self.stocks:
                last = self.store.last_daily_date(st.ticker)
                if not last:
                    continue
                try:
                    if source == "younit":
                        rows = fetched.get(st.ticker) or []
                        gap_source = source
                    else:
                        rows = fallback.daily(st.ticker)
                        gap_source = "stockanalysis"
                    newer = [r for r in rows if r[0] > last]
                    if newer:
                        self.store.upsert_daily(st.ticker, newer, source=gap_source)
                        if self.logger:
                            self.logger.info("ملء فجوة %s: %s (%d شمعة)", st.ticker, newer[-1][0], len(newer))
                except Exception as exc:
                    self.store.log_error("history", f"fill_gap {st.ticker}: {exc}")
                time.sleep(0.8)
        if record:
            try:
                freshness.record_refresh(
                    self.store, [s.ticker for s in self.stocks], source=source,
                    holidays=(self.cfg.get("session.holidays") or ()),
                )
            except Exception as exc:
                if self.logger:
                    self.logger.warning("تعذر تسجيل نتيجة تحديث البيانات: %s", exc)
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
            res = analyze(
                candles, ticker=st.ticker, name_ar=st.name_ar or st.ticker,
                cfg=self.cfg.data, market_cap=None,
            )
            try:
                last = candles[-1]
                bar = last.get("date") if hasattr(last, "get") else last["date"]
                res.last_bar_date = str(bar or "")
            except Exception:
                pass
            return res
        except Exception as exc:
            self.store.log_error("analyze", f"{st.ticker}: {exc}")
            if self.logger:
                self.logger.warning("فشل تحليل %s: %s", st.ticker, exc)
            return None

    # ------------------------------------------------------------------ #
    def scan(self, notify: bool = True, gate_market: bool = True,
             gate_freshness: bool = True) -> Dict[str, Any]:
        """يمسح كل الأسهم ويولّد إشارات جديدة (بانتظار الموافقة)."""
        session = time.strftime("%Y-%m-%d")
        # نفس بوابة /api/scan: مفيش مسح بره الجلسة من أي مسار (CLI أو داخلي).
        if gate_market:
            state = self.guard.state()
            if state != "open" and not bool(self.cfg.get("approval.allow_scan_anytime", False)):
                return {"ok": False, "session": session, "created": [], "skipped": [],
                        "market_state": state,
                        "error": f"السوق {self.guard.state_ar()} — المسح متاح أثناء الجلسة فقط "
                                 "(يمكن تفعيل approval.allow_scan_anytime للمسح خارج الجلسة)"}
        # بوابة جاهزية البيانات: مفيش توليد قبل صف تحديث النهاردة بالجلسة المتوقعة.
        # توقف المسح كله أرحم من طابور إشارات محجوبة محتاجة فرز بشري.
        if gate_freshness:
            ready = freshness.ready_for_scan(self.store,
                                             holidays=(self.cfg.get("session.holidays") or ()))
            if not ready["ok"]:
                if self.logger:
                    self.logger.warning("مسح متوقف: %s", ready["reason"])
                self.store.log_scan("session", {"session": session, "created": 0,
                                                "skipped": True, "reason": ready["reason"]})
                try:
                    self.store.log_error("scan", ready["reason"])
                except Exception:
                    pass
                return {"ok": False, "skipped": True, "reason": ready["reason"],
                        "expected_session": ready.get("expected"),
                        "session": session, "created": [], "skipped": []}
        learner_weights = self.learner.rule_weights()
        account = float(self.cfg.get("risk.account_size", 0) or 0)
        created: List[Dict[str, Any]] = []
        skipped: List[Dict[str, Any]] = []
        max_per_session = int(self.cfg.get("signals.max_signals_per_session", 5))
        already_today = len(self.store.signals(session=session, limit=500))

        from . import overrides as _ov
        _regime = _ov.regime_blocks_buys(self.cfg, self.store, [x.ticker for x in self.stocks])
        for st in self.stocks:
            if already_today + len(created) >= max_per_session:
                break
            if _regime:
                skipped.append({"ticker": st.ticker, "reason": _regime})
                continue
            if _ov.is_vetoed(self.cfg, st.ticker):
                skipped.append({"ticker": st.ticker, "reason": "veto: " + str(_ov.is_vetoed(self.cfg, st.ticker))})
                continue
            analysis = self.analyze_one(st)
            if not analysis:
                continue
            input_bar = str(getattr(analysis, "last_bar_date", "") or "")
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
            # فحص الحداثة (fail-closed): الإشارة بتتسجل على شمعة الإدخال اللي اتحسبت عليها،
            # ولو مش مطابقة لآخر جلسة محدّثة بتتحجب وبتحتاج موافقة يدوية.
            fresh = freshness.check_signal(self.store, input_bar)
            row["input_bar_date"] = input_bar or None
            if not fresh["ok"]:
                row["fresh_block"] = fresh["reason"]
                row["note"] = ("⛔ بيانات قديمة: %s | " % fresh["reason"]) + str(row.get("note") or "")
                message = message + "\n\n⛔ محجوبة تلقائياً: " + fresh["reason"] + "\nمحتاجة موافقة يدوية."
                row["message"] = message
                res["fresh_block"] = fresh["reason"]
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
    def execute_signal(self, signal_id: int, confirm: Optional[str] = None,
                       cash_available: Optional[float] = None) -> Dict[str, Any]:
        """ينفّذ إشارة معتمدة بعد فحص كل سياسات الأمان (أو يرفض).

        في الوضع الحي لازم `confirm="LIVE"` مع الموافقة، ويُفحص الرصيد قبل الإرسال."

        - ما ينفَّذش غير إشارة حالتها `approved`.
        - لازم السهم يكون من EGX33.
        - أسقف قيمة الأمر + عدد الأوامر اليومي + خسارة اليوم + مفتاح الإيقاف.
        - لو مفيش وسيط مربوط: يرجّع تذكرة تنفيذ يدوي بدل الإرسال.
        """
        sig = self.store.get_signal(int(signal_id))
        if not sig:
            return {"ok": False, "error": "الإشارة غير موجودة"}
        _fresh = freshness.gate(self.store, sig)
        if not _fresh["ok"]:
            reason = "بيانات قديمة — التنفيذ مرفوض: " + _fresh["reason"]
            log_order(self.store, sig, {"ok": False, "error": reason}, reason)
            return {"ok": False, "error": reason, "ticket": manual_ticket(sig)}
        # حجم المركز محفوظ داخل payload — نرجّعه لأعلى ليشوفه فحص الأمان والتذكرة
        try:
            payload = json.loads(sig.get("payload") or "{}")
            if payload.get("position") and not sig.get("position"):
                sig["position"] = payload["position"]
            if payload.get("entry_ref") and not sig.get("entry_ref"):
                sig["entry_ref"] = payload.get("entry_ref")
        except Exception:
            pass
        universe = [s.ticker.upper() for s in self.stocks]

        from . import overrides as _ov2
        if str(sig.get("direction") or "BUY").upper() == "BUY":
            _vr = _ov2.is_vetoed(self.cfg, sig.get("ticker"))
            if _vr:
                reason = "veto على السهم (أخبار/فلتر): " + str(_vr)
                log_order(self.store, sig, {"ok": False, "error": reason}, reason)
                return {"ok": False, "error": reason, "ticket": manual_ticket(sig)}

        # في الوضع الحي: موافقة المستخدم وحدها مش كافية — لازم تأكيد صريح.
        if self.policy.live and self.policy.require_live_confirm:
            if str(confirm or "").strip().upper() != "LIVE":
                reason = "وضع حي: لازم تأكيد صريح بكلمة LIVE قبل الإرسال"
                log_order(self.store, sig, {"ok": False, "error": reason}, reason)
                return {"ok": False, "error": reason, "ticket": manual_ticket(sig)}

        # قراءة الرصيد قبل أي إرسال حقيقي (من غير كشف أي سر).
        if cash_available is None and self.policy.live:
            account_reader = getattr(self.broker, "account_summary", None)
            if callable(account_reader):
                try:
                    acct = read_account(account_reader)
                except Exception as exc:
                    acct = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
                if not acct.get("ok") or not acct.get("available"):
                    reason = "تعذّر قراءة رصيد الحساب — التنفيذ متوقف"
                    log_order(self.store, sig, {"ok": False, "error": reason}, reason)
                    return {"ok": False, "error": reason, "ticket": manual_ticket(sig)}
                balance = acct.get("balance") or {}
                cash_available = available_cash(balance)

        # Reject stale signals (limit price was computed for an earlier session).
        try:
            age = time.time() - time.mktime(time.strptime(str(sig.get("created_at")), "%Y-%m-%d %H:%M:%S"))
        except Exception:
            age = 0
        max_age = float(self.cfg.get("approval.auto_expire_hours", 8)) * 3600.0
        if age > max_age:
            reason = "الإشارة قديمة (أكثر من %d ساعات) — لن يتم إرسال أمر بسعر قديم" % int(max_age // 3600)
            log_order(self.store, sig, {"ok": False, "error": reason}, reason)
            return {"ok": False, "error": reason, "ticket": manual_ticket(sig)}

        # SELL only what is actually held and sellable (no short selling).
        if str(sig.get("direction") or "BUY").upper() == "SELL" and self.policy.live:
            sellable = 0
            holder = getattr(self.broker, "holdings", None)
            try:
                held = holder() if callable(holder) else {}
            except Exception:
                held = {}
            if held.get("ok"):
                for p_ in held.get("positions") or []:
                    if str(p_.get("ticker") or "").upper() == str(sig.get("ticker") or "").upper():
                        sellable += int(float(p_.get("sellable_qty") or 0))
            want = int((sig.get("position") or {}).get("shares") or 0)
            n = min(want, sellable)
            if n < 1:
                reason = "لا توجد حيازة قابلة للبيع في هذا السهم"
                log_order(self.store, sig, {"ok": False, "error": reason}, reason)
                return {"ok": False, "error": reason, "ticket": manual_ticket(sig)}
            pos = dict(sig.get("position") or {})
            pos["shares"] = n
            px_ = sig.get("entry_ref") or sig.get("entry_low")
            pos["value"] = round(n * float(px_), 2)
            sig["position"] = pos

        # Resize the order to fit the caps and the real cash (never raise a cap).
        if str(sig.get("direction") or "BUY").upper() == "BUY":
            px = sig.get("entry_ref") or sig.get("entry_high") or sig.get("entry_low")
            try:
                px = round(float(px), 2)
            except Exception:
                px = 0.0
            if px > 0:
                pos = dict(sig.get("position") or {})
                want = int(pos.get("shares") or 0)
                caps = [want]
                if self.policy.max_order_value > 0:
                    caps.append(int(self.policy.max_order_value // px))
                if cash_available is not None:
                    caps.append(int(float(cash_available) // px))
                    caps.append(int(float(cash_available) * self.policy.max_position_pct / 100.0 // px))
                n = max(0, min(caps))
                if n < 1:
                    reason = "الرصيد أو الحد الأقصى للأمر لا يكفي لسهم واحد بهذا السعر"
                    log_order(self.store, sig, {"ok": False, "error": reason}, reason)
                    return {"ok": False, "error": reason, "ticket": manual_ticket(sig)}
                pos["shares"] = n
                pos["value"] = round(n * px, 2)
                sig["position"] = pos
                sig["entry_ref"] = px

        check = self.policy.check(sig, self.store, universe, cash_available)
        if not check.get("ok"):
            log_order(self.store, sig, {"ok": False, "error": check.get("reason")}, check.get("reason", ""))
            # ممنوع نغيّر حالة الإشارة هنا: ده كان بيحوّل إشارة unconfirmed/rejected
            # لـ approved بعد رفض التنفيذ، فتتسلّم تاني للمُنفِّذ = أمر مكرر.
            try:
                self.store.update_signal(signal_id, note=f"متعذّر التنفيذ: {check.get('reason')}")
            except Exception:
                pass
            return {"ok": False, "error": check.get("reason"), "ticket": manual_ticket(sig)}

        try:
            result = self.broker.submit_order(sig)
        except Exception as exc:
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        ok = bool(result.get("ok"))
        from .executor import is_ambiguous as _ambiguous, reject_reason as _reject_reason
        from .executor import _looks_like_lot_reject as _lot_reject, UNCONFIRMED_NOTE as _unc
        err_text = result.get("error") or ""
        ambiguous = (not ok) and _ambiguous(err_text)
        note_reason = str(check.get("reason") or "")
        if not ok:
            # رفض الوسيط = تخطي ظاهر بسبب (والنص الخام محفوظ جواه)، مش خطأ أمر سايب في اللوج
            note_reason = (_unc + " (" + (err_text or "من غير نص") + ")") if ambiguous \
                else _reject_reason(err_text)
            result["reason"] = note_reason
            if ambiguous:
                result["unconfirmed"] = True
        log_order(self.store, sig, result, note_reason)
        ticket = manual_ticket(sig)
        if ok:
            self.store.update_signal(signal_id, status="executed",
                                     note=f"أمر {result.get('order_id')} · {result.get('mode')}")
            if self.logger:
                self.logger.info("تنفيذ إشارة #%s (%s): %s", signal_id, sig["ticker"], result.get("order_id"))
        else:
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            try:
                if ambiguous:
                    # ممكن يكون الوسيط استلم الأمر: وقف على unconfirmed، ممنوع أي إعادة إرسال تلقائية
                    self.store.update_signal(signal_id, status="unconfirmed", note=_unc,
                                             rejected_at=stamp, rejected_by="broker?",
                                             reject_reason=note_reason)
                elif _lot_reject(err_text):
                    self.store.update_signal(signal_id, status="rejected", rejected_at=stamp,
                                             rejected_by="broker", reject_reason=note_reason)
            except Exception:
                pass
            try:
                self.store.log_error("executor", "%s: %s" % (str(sig.get("ticker") or "").upper(), note_reason))
            except Exception:
                pass
        return {"ok": ok, "result": result, "ticket": ticket,
                "reason": note_reason or None, "unconfirmed": ambiguous}

    # ------------------------------------------------------------------ #
    # تنفيذ تلقائي (مفتوح من التطبيق بكلمة AUTO)
    # ------------------------------------------------------------------ #
    def auto_context(self, signal: Dict[str, Any]):
        """سياق ما قبل التنفيذ التلقائي: محفظة + سهم + سعر + رصيد/حيازة."""
        sig = dict(signal)
        try:
            payload = json.loads(sig.get("payload") or "{}")
            if isinstance(payload, dict):
                if payload.get("position") and not sig.get("position"):
                    sig["position"] = payload["position"]
                if payload.get("entry_ref") and not sig.get("entry_ref"):
                    sig["entry_ref"] = payload["entry_ref"]
        except Exception:
            pass
        ticker = str(sig.get("ticker") or "").upper()
        direction = str(sig.get("direction") or "BUY").upper()
        entry = sig.get("entry_ref") or sig.get("entry_high") or sig.get("entry_low")
        pos = sig.get("position") or {}
        shares = int(pos.get("shares") or 0)
        value = float(pos.get("value") or (shares * float(entry or 0)))
        if not ticker or not entry or shares <= 0 or value <= 0:
            return None, "بيانات الأمر ناقصة (سهم/كمية/سعر)"

        last = self.last_close(ticker)
        if last and abs(float(entry) / float(last) - 1.0) > 0.05:
            return None, f"سعر الإشارة {float(entry):.3f} بعيد عن آخر إغلاق {float(last):.3f} بأكثر من 5%"

        cash = 0.0
        account_reader = getattr(self.broker, "account_summary", None)
        if callable(account_reader):
            try:
                acct = read_account(account_reader)
            except Exception as exc:
                acct = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            if not acct.get("ok") or not acct.get("available"):
                return None, "تعذّر قراءة رصيد الحساب — التنفيذ التلقائي متوقف"
            cash = available_cash(acct.get("balance") or {})

        positions: list = []
        holdings_reader = getattr(self.broker, "holdings", None)
        if holdings_reader is None:
            holdings_reader = getattr(self.broker, "positions", None)
        if callable(holdings_reader):
            try:
                held = holdings_reader()
                if isinstance(held, dict) and held.get("ok"):
                    positions = held.get("positions") or []
            except Exception:
                positions = []

        if direction == "BUY" and cash < float(value):
            return None, "الرصيد النقدي غير كافٍ"
        if direction == "SELL":
            sellable = 0
            for p in positions:
                if str(p.get("ticker") or p.get("symbol") or "").upper() == ticker:
                    sellable += int(float(p.get("sellable_qty") or p.get("quantity") or 0))
            if sellable < shares:
                return None, "الحيازة القابلة للبيع غير كافية"

        return {
            "ticker": ticker,
            "direction": direction,
            "shares": shares,
            "price": round(float(entry), 4),
            "value": round(value, 2),
            "last_close": round(float(last), 4) if last else None,
            "cash": cash,
            "positions_count": len(positions),
        }, ""

    def run_auto(self) -> Dict[str, Any]:
        """دورة تنفيذ تلقائي للأوامر المعلّقة الحديثة (بعد فحص سياق كامل)."""
        out: Dict[str, Any] = {
            "enabled": False, "attempted": 0, "executed": 0, "errors": [],
        }
        st = load_auto(self.cfg)
        if not st.get("enabled"):
            out["error"] = "التنفيذ التلقائي مش مفعل"
            return out
        out["enabled"] = True
        left = signer_blocked_seconds()
        if left > 0:
            out["error"] = ("توقيع الأوامر مش متاح على السيرفر (SignerUnavailable) — "
                            "إعادة المحاولة بعد %d ثانية" % int(left))
            record_auto_run(self.cfg, out)
            return out
        if self.policy.killed():
            out["error"] = "إيقاف طارئ مفعّل (kill switch)"
            return out
        if not self.policy.live:
            out["error"] = "execution.live=false — الإرسال الحقيقي مقفول"
            return out

        # لو المُنفِّذ (كمبيوتر ويندوز) متظبط، السيرفر بيعتمد عليه في الإرسال:
        # التوقيع مش متاح على لينكس. هنا بنوافق على الإشارات بس، والإرسال للمُنفِّذ.
        if os.environ.get("EGX33_EXECUTOR_TOKEN"):
            approved = 0
            for sig in self.store.signals(status="pending", limit=50):
                try:
                    ts = time.mktime(time.strptime(sig["created_at"], "%Y-%m-%d %H:%M:%S"))
                except Exception:
                    ts = 0
                if ts < time.time() - 30 * 60:
                    continue
                appr = self.desk.approve(sig["id"], by="auto",
                                         note="موافقة تلقائية — التنفيذ على كمبيوتر المستخدم")
                if appr.get("ok"):
                    approved += 1
                else:
                    out["errors"].append(f"{sig.get('ticker')}: {appr.get('error')}")
            out["approved_for_executor"] = approved
            out["note"] = "الإرسال بيتم من المُنفِّذ على كمبيوتر المستخدم"
            record_auto_run(self.cfg, out)
            return out

        from .ranking import rank as _rank, allocate as _alloc
        cutoff = time.time() - 30 * 60  # الأوامر المعلّقة القديمة لا تُنفّذ تلقائياً
        today = now_cairo().strftime("%Y-%m-%d")
        fresh: List[Dict[str, Any]] = []
        seen = set()
        # المعلّقة (اقتراح البوت) لازم تكون حديثة؛ والمعتمدة (موافقة المستخدم أو
        # الأوتو) بتتنفذ طول ما هي من جلسة النهاردة — نفس القاعدة للشراء والبيع.
        for status in ("pending", "approved"):
            for sig in self.store.signals(status=status, limit=50):
                sid = int(sig.get("id") or 0)
                if sid in seen:
                    continue
                seen.add(sid)
                try:
                    ts = time.mktime(time.strptime(sig["created_at"], "%Y-%m-%d %H:%M:%S"))
                except Exception:
                    ts = 0
                approved = str(sig.get("status") or "").lower() == "approved"
                if approved:
                    if str(sig.get("created_at") or "")[:10] == today:
                        fresh.append(sig)
                elif ts >= cutoff:
                    fresh.append(sig)
        if not fresh:
            # مفيش أوامر جديدة → مفيش أي داعي نسأل الوسيط عن الرصيد كل دقيقة.
            out["note"] = "مفيش أوامر جديدة — مفيش قراءة للوسيط"
            record_auto_run(self.cfg, out)
            return out
        ranked = _rank(fresh)
        cash0 = None
        reader = getattr(self.broker, "account_summary", None)
        if callable(reader):
            try:
                acct0 = read_account(reader)
                if acct0.get("ok") and acct0.get("available"):
                    cash0 = available_cash(acct0.get("balance") or {})
            except Exception:
                cash0 = None
        if cash0 is None:
            out["error"] = "تعذّر قراءة رصيد الحساب — التنفيذ التلقائي متوقف"
            record_auto_run(self.cfg, out)
            return out
        plan = _alloc(ranked, cash0, self.policy)
        remaining = cash0
        for sig in ranked:
            out["attempted"] += 1
            pl = plan.get(int(sig["id"])) or {}
            if str(sig.get("direction") or "BUY").upper() == "BUY" and not pl.get("fund"):
                msg = pl.get("note") or "الرصيد غير كافٍ"
                out["errors"].append(f"{sig.get('ticker')}: {msg}")
                self.store.update_signal(sig["id"], status="pending", note=f"auto: {msg}")
                continue
            ctx, err = self.auto_context(sig)
            if err:
                out["errors"].append(f"{sig.get('ticker')}: {err}")
                self.store.update_signal(sig["id"], status="pending", note=f"auto: {err}")
                continue
            if str(sig.get("status") or "").lower() != "approved":
                appr = self.desk.approve(sig["id"], by="auto",
                                         note="تنفيذ تلقائي (ترتيب %s)" % sig.get("rank"))
                if not appr.get("ok"):
                    out["errors"].append(f"{sig.get('ticker')}: {appr.get('error')}")
                    continue
            res = self.execute_signal(sig["id"], confirm="LIVE", cash_available=remaining)
            if res.get("ok"):
                out["executed"] += 1
                o = (res.get("result") or {}).get("order") or {}
                try:
                    if str(sig.get("direction") or "BUY").upper() == "BUY":
                        remaining = max(0.0, remaining - float(o.get("qty") or 0) * float(o.get("limit") or 0))
                except Exception:
                    pass
                if self.logger:
                    self.logger.info("تنفيذ تلقائي: %s %s @ %s", ctx["ticker"],
                                     ctx["direction"], ctx["price"])
            else:
                err = str(res.get("error") or "")
                out["errors"].append(f"{sig.get('ticker')}: {err}")
                if "SignerUnavailable" in err:
                    # مشكلة في التوقيع نفسه: منعيدش المحاولة كل دقيقة.
                    _SIGNER_COOLDOWN["until"] = time.time() + 600
                    out["error"] = ("توقيع الأوامر مش متاح على السيرفر (SignerUnavailable) — "
                                    "الأمر متسجل ومستني حل من Younit")
            out.setdefault("contexts", []).append(ctx)
        record_auto_run(self.cfg, out)
        return out

    def run_auto_loop(self, interval_seconds: int = 60) -> None:
        """حلقة خفيفة: مسح + تنفيذ تلقائي أثناء الجلسة فقط."""
        last_scan = 0.0
        while True:
            try:
                st = load_auto(self.cfg)
                # Scan during the open session every 5 minutes so manual orders also get fresh signals.
                if (not self.policy.killed() and self.guard.state() == "open"
                        and time.time() - last_scan >= 300):
                    last_scan = time.time()
                    self.scan(notify=True)
                if st.get("enabled"):
                    self.run_auto()
            except Exception as exc:
                self.store.log_error("auto", str(exc))
                if self.logger:
                    self.logger.warning("خطأ في حلقة التنفيذ التلقائي: %s", exc)
            time.sleep(max(30, min(int(interval_seconds), 60)))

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
                    if load_auto(self.cfg).get("enabled"):
                        self.run_auto()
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
