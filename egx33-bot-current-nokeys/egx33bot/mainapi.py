"""Authenticated endpoint for the assistant (main agent): read, propose buys, reject pending, bounded edits, limit SELL of held.

Safety design:
- Separate secret (EGX33_MAIN_TOKEN, header X-Main-Token), valid ONLY under /api/main/.
- No execution path: this module never calls the broker, never approves, rejects, cancels,
  flips live/auto, or touches the kill switch. A proposal only becomes a PENDING signal,
  exactly like a bot signal. What happens next is the existing pipeline: the user approves
  in the app (typed LIVE), or the user's own auto toggle (OFF by default) handles it, with
  all existing checks (caps, 2 orders/day, daily loss, limit only, once only).
- Proposals are clamped to the existing caps and limited to the allowed universe (EGX33).
- Every call is written to an audit file.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

from .clock import now_cairo
from .execution import available_cash
from . import overrides as ov

MAX_REASON = 300
MAX_PENDING_PROPOSALS = 5
MAX_PROPOSALS_PER_DAY = 10
PRICE_BAND_PCT = 10.0      # proposal limit price must be within +-10% of the live price
RATE_PER_MIN = 60


class MainApi:
    def __init__(self, api) -> None:
        self.api = api
        self._lock = threading.Lock()
        self._calls: list = []
        self.audit_path = Path(os.environ.get("EGX33_AUDIT_FILE", "state/main_audit.jsonl"))
        try:
            ov.apply(api.cfg)
        except Exception:
            pass

    # ------------------------------------------------------------------ #
    def _audit(self, kind: str, detail: Dict[str, Any]) -> None:
        try:
            self.audit_path.parent.mkdir(parents=True, exist_ok=True)
            with self.audit_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"ts": now_cairo().strftime("%Y-%m-%d %H:%M:%S"),
                                     "kind": kind, **detail}, ensure_ascii=False, default=str) + "\n")
        except Exception:
            pass

    def rate_ok(self) -> bool:
        now = time.time()
        with self._lock:
            self._calls = [t for t in self._calls if now - t < 60]
            if len(self._calls) >= RATE_PER_MIN:
                return False
            self._calls.append(now)
            return True

    # ------------------------------------------------------------------ #
    def _policy_view(self) -> Dict[str, Any]:
        p = self.api.bot.policy
        return {
            "live": bool(p.live), "require_live_confirm": bool(p.require_live_confirm),
            "max_order_value": p.max_order_value, "max_daily_orders": p.max_daily_orders, "max_daily_sells": p.max_daily_sells,
            "max_daily_loss": p.max_daily_loss, "max_position_pct": p.max_position_pct,
            "limit_orders_only": True, "killed": bool(p.killed()),
        }

    def _holdings(self) -> Dict[str, int]:
        out: Dict[str, int] = {}
        try:
            h = self.api.bot.broker.holdings()
            if isinstance(h, dict) and h.get("ok"):
                for p in h.get("positions") or []:
                    t = str(p.get("ticker") or p.get("symbol") or "").upper()
                    out[t] = out.get(t, 0) + int(float(p.get("sellable_qty") or p.get("quantity") or 0))
        except Exception:
            pass
        return out

    def _cash(self) -> Optional[float]:
        try:
            a = self.api.bot.broker.account_summary()
            if a.get("ok") and a.get("available"):
                return available_cash(a.get("balance") or {})
        except Exception:
            pass
        return None

    # ------------------------------------------------------------------ #
    def read(self, sub: str, q: Dict[str, Any]) -> Dict[str, Any]:
        api = self.api
        one = lambda k, d=None: (q.get(k) or [d])[0]
        if sub == "state":
            return {"ok": True, "as_of": now_cairo().strftime("%Y-%m-%d %H:%M:%S"),
                    "status": api.status(), "auto": api.auto_status(), "policy": self._policy_view(),
                    "note": "propose-only endpoint: cannot approve, cancel or change auto/live"}
        if sub == "portfolio":
            return {"ok": True, "account": api.account(), "holdings": api.bot.broker.holdings()}
        if sub == "funds":
            return api.funds()
        if sub == "signals":
            return api.signals(status=one("status"), limit=min(int(one("limit", 100)), 300))
        if sub == "orders":
            return api.intended_orders(limit=min(int(one("limit", 100)), 300))
        if sub == "prices":
            return api.prices_snapshot(limit=min(int(one("limit", 600)), 600), search=one("search", "") or "")
        if sub == "history":
            t = str(one("ticker", "")).upper()
            allowed = {s.ticker.upper() for s in api.bot.stocks}
            if t not in allowed:
                return {"ok": False, "error": "ticker not in the allowed list"}
            return {"ok": True, "ticker": t,
                    "daily": api.bot.store.daily(t, limit=min(int(one("limit", 250)), 1500))}
        if sub == "params":
            d = ov.load(self.api.cfg)
            return {"ok": True, "params": ov.current_params(self.api.cfg), "bounds": {k: [v[0], v[1]] for k, v in ov.BOUNDS.items()},
                    "veto": ov.active_vetoes(self.api.cfg), "regime_filter": bool(d.get("regime_filter"))}
        if sub == "audit":
            try:
                lines = self.audit_path.read_text(encoding="utf-8").splitlines()[-50:]
                return {"ok": True, "entries": [json.loads(x) for x in lines]}
            except Exception:
                return {"ok": True, "entries": []}
        return {"ok": False, "error": "unknown path"}

    # ------------------------------------------------------------------ #
    def propose(self, body: Dict[str, Any]) -> Dict[str, Any]:
        api = self.api
        store = api.bot.store
        pol = api.bot.policy

        def reject(reason: str) -> Dict[str, Any]:
            self._audit("propose_rejected", {"reason": reason, "body": {k: body.get(k) for k in
                       ("ticker", "side", "shares", "limit_price", "stop", "target1")}})
            return {"ok": False, "error": reason}

        ticker = str(body.get("ticker") or "").strip().upper()
        side = str(body.get("side") or "").strip().upper()
        reason = str(body.get("reason") or "").strip()[:MAX_REASON]
        strategy = str(body.get("strategy") or "manual-proposal").strip()[:60]
        if side not in ("BUY", "SELL"):
            return reject("side must be BUY or SELL")
        stocks = {s.ticker.upper(): s for s in api.bot.stocks}
        allowed = set(pol.allowed_tickers) if pol.allowed_tickers else set(stocks)
        if ticker not in allowed or ticker not in stocks:
            return reject(f"{ticker or '?'} is outside the allowed (EGX33) list")
        if not reason:
            return reject("reason is required")
        try:
            px = round(float(body.get("limit_price")), 2)
            stop = round(float(body.get("stop")), 2)
            t1 = round(float(body.get("target1")), 2)
            want = int(body.get("shares"))
        except Exception:
            return reject("limit_price, stop, target1 and shares must be numbers")
        if px <= 0 or stop <= 0 or t1 <= 0 or want < 1:
            return reject("prices and shares must be positive")
        if side == "BUY" and not (stop < px < t1):
            return reject("BUY needs stop < limit < target1")
        if side == "SELL" and not (t1 < px < stop):
            return reject("SELL needs target1 < limit < stop")
        t2 = body.get("target2")
        try:
            t2 = round(float(t2), 2) if t2 is not None else t1
        except Exception:
            t2 = t1

        # live price sanity (limit price must be near the market)
        last = None
        try:
            if api.prices is not None:
                for r in api.prices.snapshot(limit=600, search=ticker).get("stocks", []):
                    if str(r.get("symbol") or "").upper() == ticker:
                        last = r.get("last") or r.get("ref")
                        break
        except Exception:
            last = None
        if not last:
            return reject("no live price available for this ticker right now; try again")
        last = float(last)
        if abs(px / last - 1.0) * 100.0 > PRICE_BAND_PCT:
            return reject(f"limit price {px} is more than {PRICE_BAND_PCT:.0f}% away from the live price {last}")

        # clamp size to the existing caps (same rules as the send step)
        cash = self._cash()
        held = self._holdings()
        if side == "SELL":
            n = min(want, held.get(ticker, 0))
            if n < 1:
                return reject("SELL refused: that stock is not held (no short selling)")
        else:
            caps = [want]
            if pol.max_order_value > 0:
                caps.append(int(pol.max_order_value // px))
            if cash is None:
                return reject("cash balance unavailable right now; try again")
            caps.append(int(cash // px))
            caps.append(int(cash * pol.max_position_pct / 100.0 // px))
            n = max(0, min(caps))
            if n < 1:
                return reject("caps or cash do not allow even 1 share at this price")

        # duplicates and volume limits
        today = now_cairo().strftime("%Y-%m-%d")
        pend = store.signals(status="pending", limit=300)
        mine = [r for r in pend if "agent-proposal" in str(r.get("tools") or "")]
        if len(mine) >= MAX_PENDING_PROPOSALS:
            return reject(f"too many pending proposals ({MAX_PENDING_PROPOSALS}); the user must act on them first")
        if any(str(r.get("ticker")).upper() == ticker and str(r.get("direction")).upper() == side for r in mine):
            return reject("a pending proposal for this ticker and side already exists")
        made_today = store.conn.execute(
            "SELECT COUNT(*) n FROM signals WHERE tools LIKE '%agent-proposal%' AND substr(created_at,1,10)=?",
            (today,)).fetchone()["n"]
        if made_today >= MAX_PROPOSALS_PER_DAY:
            return reject(f"daily proposal limit reached ({MAX_PROPOSALS_PER_DAY})")

        stop_dist = abs(px - stop)
        rr = round(abs(t1 - px) / stop_dist, 2) if stop_dist > 0 else 0.0
        now_s = now_cairo().strftime("%Y-%m-%d %H:%M:%S")
        st = stocks[ticker]
        fp = hashlib.sha1(f"agent|{ticker}|{side}|{px}|{stop}|{t1}|{now_s}".encode()).hexdigest()[:20]
        note = f"اقتراح من الوكيل ({strategy}): {reason}"
        row = {
            "created_at": now_s, "session": today, "ticker": ticker, "isin": "",
            "name_ar": getattr(st, "name_ar", "") or "", "name_en": "",
            "direction": side, "status": "pending",
            "entry_low": px, "entry_high": px, "target1": t1, "target2": t2, "stop": stop, "rr": rr,
            "resistances": [], "supports": [], "note": note, "message": note, "score": None,
            "tools": ["agent-proposal"], "fingerprint": fp, "outcome": "pending",
            "payload": {"entry_ref": px, "origin": "agent-proposal", "strategy": strategy,
                        "reason": reason, "live_price_at_proposal": last,
                        "position": {"shares": n, "value": round(n * px, 2)}},
        }
        sid = store.insert_signal(row)
        if not sid:
            return reject("duplicate proposal")
        self._audit("propose_ok", {"id": sid, "ticker": ticker, "side": side, "limit": px, "stop": stop,
                                   "target1": t1, "shares": n, "wanted": want, "strategy": strategy})
        return {"ok": True, "signal_id": sid, "status": "pending", "shares_after_caps": n,
                "value": round(n * px, 2),
                "note": "pending signal created like a bot signal; approval/auto stays with the user"}

    # ------------------------------------------------------------------ #
    # Agent powers: reject pending, bounded strategy edits, and PROPOSE a limit SELL on a held
    # position. A proposed sell is left pending and needs the user's approval in the app.
    # Still NO approve-buy, no auto-approve of sells, no caps/live/auto/kill changes.
    def reject_pending(self, body: Dict[str, Any]) -> Dict[str, Any]:
        try:
            sid = int(body.get("id"))
        except Exception:
            return {"ok": False, "error": "id required"}
        note = "رفض من الوكيل: " + str(body.get("reason") or "")[:150]
        res = self.api.desk.reject(sid, by="agent-main", note=note)
        self._audit("reject", {"id": sid, "ok": res.get("ok"), "reason": body.get("reason")})
        return {"ok": bool(res.get("ok")), "error": res.get("error"), "id": sid}

    def edit_params(self, body: Dict[str, Any]) -> Dict[str, Any]:
        res = ov.set_params(self.api.cfg, body.get("params") or {})
        self._audit("params", {"result": res, "reason": body.get("reason")})
        return res

    def edit_veto(self, body: Dict[str, Any]) -> Dict[str, Any]:
        t = str(body.get("ticker") or "").upper()
        if t not in {s.ticker.upper() for s in self.api.bot.stocks}:
            return {"ok": False, "error": "ticker not in the allowed list"}
        res = ov.set_veto(self.api.cfg, t, float(body.get("hours") or 24), str(body.get("reason") or ""),
                          clear=bool(body.get("clear")))
        self._audit("veto", {"ticker": t, "hours": body.get("hours"), "clear": bool(body.get("clear")),
                             "reason": body.get("reason")})
        return res

    def edit_regime(self, body: Dict[str, Any]) -> Dict[str, Any]:
        res = ov.set_regime(self.api.cfg, bool(body.get("on")))
        self._audit("regime", {"on": bool(body.get("on")), "reason": body.get("reason")})
        return res

    def sell(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """PROPOSE a LIMIT SELL of a HELD EGX33 position. Validates live flag, kill switch,
        universe, per-order cap, held quantity and price sanity, then creates a PENDING signal.
        Nothing is sent to the broker until the user approves it in the app."""
        api = self.api; bot = api.bot; store = bot.store; pol = bot.policy

        def rej(reason: str) -> Dict[str, Any]:
            self._audit("sell_rejected", {"reason": reason, "body": {k: body.get(k) for k in ("ticker", "shares", "limit_price")}})
            return {"ok": False, "error": reason}

        t = str(body.get("ticker") or "").upper()
        stocks = {x.ticker.upper(): x for x in bot.stocks}
        if t not in stocks:
            return rej(f"{t or '?'} is outside the allowed (EGX33) list")
        if not pol.live or pol.killed():
            return rej("live is off or kill switch is on")
        reason = str(body.get("reason") or "").strip()[:MAX_REASON]
        if not reason:
            return rej("reason is required")
        try:
            px = round(float(body.get("limit_price")), 2); want = int(body.get("shares"))
        except Exception:
            return rej("limit_price and shares must be numbers")
        if px <= 0 or want < 1:
            return rej("prices and shares must be positive")
        held = self._holdings().get(t, 0)
        if held < 1:
            return rej("SELL refused: that stock is not held (no short selling)")
        last = None
        try:
            for r in api.prices.snapshot(limit=600, search=t).get("stocks", []):
                if str(r.get("symbol") or "").upper() == t:
                    last = r.get("last") or r.get("ref"); break
        except Exception:
            last = None
        if not last:
            return rej("no live price available for this ticker right now; try again")
        last = float(last)
        if px < last * 0.97:
            return rej(f"sell limit {px} is more than 3% below the live price {last} (no dumping below market)")
        if px > last * 1.10:
            return rej(f"sell limit {px} is more than 10% above the live price {last}")
        caps = [want, held]
        if pol.max_order_value > 0:
            caps.append(int(pol.max_order_value // px))
        n = max(0, min(caps))
        if n < 1:
            return rej("order cap does not allow even 1 share at this price")
        if any(str(r.get("ticker")).upper() == t and str(r.get("direction")).upper() == "SELL"
               for r in store.signals(status="pending", limit=300)):
            return rej("a pending SELL for this ticker already exists")
        now_s = now_cairo().strftime("%Y-%m-%d %H:%M:%S"); today = now_s[:10]
        fp = hashlib.sha1(f"agentsell|{t}|{px}|{n}|{now_s}".encode()).hexdigest()[:20]
        note = f"بيع من الوكيل: {reason}"
        row = {"created_at": now_s, "session": today, "ticker": t, "isin": "",
               "name_ar": getattr(stocks[t], "name_ar", "") or "", "name_en": "",
               "direction": "SELL", "status": "pending", "entry_low": px, "entry_high": px,
               "target1": px, "target2": px, "stop": px, "rr": 0.0, "resistances": [], "supports": [],
               "note": note, "message": note, "score": None, "tools": ["agent-sell"], "fingerprint": fp,
               "outcome": "pending",
               "payload": {"entry_ref": px, "origin": "agent-sell", "reason": reason,
                           "live_price_at_proposal": last, "position": {"shares": n, "value": round(n * px, 2)}}}
        sid = store.insert_signal(row)
        if not sid:
            return rej("duplicate")
        # A proposed sell stays PENDING: it reaches the broker only when the user approves it
        # in the app. The agent never approves or executes a trade on its own.
        self._audit("sell_proposed", {"id": sid, "ticker": t, "shares": n, "limit": px,
                                      "reason": reason})
        return {"ok": True, "signal_id": sid, "status": "pending", "shares": n,
                "value": round(n * px, 2), "limit_price": px,
                "note": "pending sell signal created; the user approves it in the app"}
