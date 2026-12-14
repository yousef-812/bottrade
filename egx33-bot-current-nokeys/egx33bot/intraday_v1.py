"""EGX33_INTRADAY_V1 - pure paper-first logic.

No broker calls. No state guessed from unknown results. This module only
implements data gates, the pure signal, order sizing and the order lifecycle
state machine. Integration with auto.py / Windows executor is deliberately
NOT done here.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

NO_TRADE = "NO_TRADE"


# --------------------------------------------------------------------------
# Data gates
# --------------------------------------------------------------------------

def quote_is_fresh(quote: Dict[str, Any], cfg: Dict[str, Any], now: Optional[float] = None) -> bool:
    now = now if now is not None else time.time()
    ts = quote.get("source_ts")
    if ts is None:
        return False
    return (now - float(ts)) <= float(cfg["data"]["max_quote_age_seconds"])


def spread_ok(quote: Dict[str, Any], cfg: Dict[str, Any]) -> bool:
    bid = quote.get("bid")
    ask = quote.get("ask")
    if bid is None or ask is None or not bid or not ask:
        return False
    spread_pct = (float(ask) - float(bid)) / float(ask) * 100.0
    return 0.0 <= spread_pct <= float(cfg["data"]["max_spread_pct"])


def symbol_allowed(symbol: str, cfg: Dict[str, Any], official_members: Optional[set] = None) -> bool:
    if not cfg["universe"]["egp_only"] or symbol in cfg["universe"]["exclude_tickers"]:
        return False
    if cfg["universe"]["official_membership_required"] and official_members is not None:
        return symbol in official_members
    return True


def adtv_ok(adtv_egp: float, cfg: Dict[str, Any]) -> bool:
    return adtv_egp >= float(cfg["universe"]["min_adtv_egp"])


# --------------------------------------------------------------------------
# Pure signal (long only)
# --------------------------------------------------------------------------

def ema(values: List[float], period: int) -> List[Optional[float]]:
    if not values:
        return []
    k = 2.0 / (period + 1)
    out: List[Optional[float]] = [None] * len(values)
    seed = values[0]
    for i, v in enumerate(values):
        if i == 0:
            out[i] = seed
        else:
            seed = v * k + seed * (1 - k)
            out[i] = seed
    return out


def atr14(bars: List[Dict[str, float]], period: int) -> Optional[float]:
    if len(bars) < period:
        return None
    trs = []
    for i in range(-period, 0):
        b = bars[i]
        prev = bars[i - 1]["close"] if i > -len(bars) else b["open"]
        tr = max(b["high"] - b["low"], abs(b["high"] - prev), abs(b["low"] - prev))
        trs.append(tr)
    return sum(trs) / period


def median(values: List[float]) -> float:
    s = sorted(values)
    n = len(s)
    if n == 0:
        return 0.0
    if n % 2:
        return s[n // 2]
    return (s[n // 2 - 1] + s[n // 2]) / 2.0


def signal(
    bars_5m: List[Dict[str, float]],
    bars_15m: List[Dict[str, float]],
    quote: Dict[str, Any],
    cfg: Dict[str, Any],
    official_members: Optional[set] = None,
    adtv_egp: float = 0.0,
    intraday_eligible: bool = True,
) -> Dict[str, Any]:
    """Return a signal dict or NO_TRADE. All bars must be closed bars."""
    if not cfg["enabled"]:
        return NO_TRADE
    if not bars_5m or not bars_15m:
        return NO_TRADE
    if not cfg["data"]["closed_bars_only"]:
        return NO_TRADE
    if not intraday_eligible:
        return NO_TRADE
    if not symbol_allowed(quote["symbol"], cfg, official_members):
        return NO_TRADE
    if not adtv_ok(adtv_egp, cfg):
        return NO_TRADE
    if not quote_is_fresh(quote, cfg):
        return NO_TRADE
    if not spread_ok(quote, cfg):
        return NO_TRADE

    closes15 = [b["close"] for b in bars_15m]
    ema_fast = ema(closes15, int(cfg["signal"]["ema_fast"]))[-1]
    ema_slow = ema(closes15, int(cfg["signal"]["ema_slow"]))[-1]
    last15 = bars_15m[-1]
    if ema_fast is None or ema_slow is None:
        return NO_TRADE
    if not (ema_fast > ema_slow):
        return NO_TRADE
    vwap_session = last15.get("vwap")
    if vwap_session is None or last15["close"] <= vwap_session:
        return NO_TRADE

    atr = atr14(bars_5m, int(cfg["signal"]["atr_period"]))
    if atr is None:
        return NO_TRADE

    last5 = bars_5m[-1]
    prev5 = bars_5m[-2]
    vwap5 = last5.get("vwap", vwap_session)
    ref = min(vwap5, ema_fast) if vwap5 is not None else ema_fast
    pullback_ok = (
        last5["low"] <= ref * (1 + float(cfg["signal"]["pullback_atr"]) * atr / ref)
        and abs(last5["low"] - ref) <= float(cfg["signal"]["pullback_atr"]) * atr
    )
    if not pullback_ok:
        return NO_TRADE
    if last5["close"] <= prev5["high"]:
        return NO_TRADE

    rng = last5["high"] - last5["low"]
    if rng <= 0:
        return NO_TRADE
    close_pos = (last5["close"] - last5["low"]) / rng
    if close_pos < float(cfg["signal"]["close_position_in_bar"]):
        return NO_TRADE

    vols = [b["volume"] for b in bars_5m[-int(cfg["data"]["volume_median_bars"]):]]
    med_vol = median(vols)
    if med_vol <= 0 or last5["volume"] < float(cfg["signal"]["volume_multiplier"]) * med_vol:
        return NO_TRADE

    ask = float(quote["ask"])
    tick = float(quote["tick"])
    entry_limit = ask + tick
    confirm_close = last5["close"]
    if entry_limit > confirm_close * (1 + float(cfg["signal"]["max_chase_pct"]) / 100.0):
        return NO_TRADE

    stop = last5["low"] - tick
    stop_pct = (entry_limit - stop) / entry_limit * 100.0
    if not (float(cfg["signal"]["min_stop_pct"]) <= stop_pct <= float(cfg["signal"]["max_stop_pct"])):
        return NO_TRADE

    gross_target = entry_limit + float(cfg["signal"]["gross_target_r"]) * (entry_limit - stop)

    return {
        "symbol": quote["symbol"],
        "entry_limit": entry_limit,
        "stop": stop,
        "target": gross_target,
        "confirm_close": confirm_close,
        "median_volume_20_5m": med_vol,
        "pullback_low": last5["low"],
    }


# --------------------------------------------------------------------------
# Sizing + net RR with real fee table
# --------------------------------------------------------------------------

@dataclass
class Fees:
    entry_per_order: float
    exit_per_order: float
    estimated_stop_slippage_per_share: float = 0.0
    estimated_target_slippage_per_share: float = 0.0


def size_order(
    sig: Dict[str, Any],
    cfg: Dict[str, Any],
    fees: Fees,
    free_intraday_cash: float,
    cash_buffer: float = 0.0,
) -> Dict[str, Any]:
    if sig == NO_TRADE:
        return NO_TRADE

    entry = float(sig["entry_limit"])
    stop = float(sig["stop"])
    target = float(sig["target"])
    if entry <= stop or target <= entry:
        return NO_TRADE

    per_trade = float(cfg["risk"]["per_trade_egp"])
    qty_risk = math.floor(per_trade / (entry - stop))
    qty_cash = math.floor((free_intraday_cash - cash_buffer) / entry)
    qty_liq = math.floor(float(cfg["data"]["max_participation_pct"]) / 100.0 * float(sig["median_volume_20_5m"]))
    qty = min(qty_risk, qty_cash, qty_liq)
    if qty <= 0:
        return NO_TRADE

    risk_cash = (
        qty * (entry - stop)
        + fees.entry_per_order
        + fees.exit_per_order
        + qty * fees.estimated_stop_slippage_per_share
    )
    reward_cash = (
        qty * (target - entry)
        - fees.entry_per_order
        - fees.exit_per_order
        - qty * fees.estimated_target_slippage_per_share
    )
    if reward_cash <= 0 or risk_cash <= 0:
        return NO_TRADE
    net_rr = reward_cash / risk_cash
    if net_rr < float(cfg["signal"]["minimum_net_rr"]):
        return NO_TRADE

    return {
        "symbol": sig["symbol"],
        "qty": qty,
        "entry_limit": entry,
        "stop": stop,
        "target": target,
        "risk_cash": risk_cash,
        "reward_cash": reward_cash,
        "net_rr": net_rr,
    }


# --------------------------------------------------------------------------
# Daily risk limits
# --------------------------------------------------------------------------

@dataclass
class DayState:
    daily_realized_pnl: float = 0.0
    new_trades: int = 0
    halted: bool = False

    def allows_new_order(self, cfg: Dict[str, Any]) -> bool:
        if self.halted:
            return False
        if self.daily_realized_pnl <= -abs(float(cfg["risk"]["daily_loss_egp"])):
            return False
        if self.daily_realized_pnl <= -abs(float(cfg["risk"]["strategy_stop_egp"])):
            return False
        if self.new_trades >= int(cfg["risk"]["max_new_trades_per_day"]):
            return False
        return True


# --------------------------------------------------------------------------
# Order lifecycle - unknown => reconcile, NEVER retry
# --------------------------------------------------------------------------

ALLOWED_TRANSITIONS = {
    "signal": {"approved"},
    "approved": {"preflight_passed", "rejected"},
    "preflight_passed": {"submitted", "rejected"},
    "submitted": {"accepted", "rejected", "unknown", "cancelled"},
    "accepted": {"partially_filled", "filled", "cancelled"},
    "unknown": {"reconciled"},
    "partially_filled": {"filled", "cancelled", "reconciled", "protective_exit_active", "closed"},
    "filled": {"protective_exit_active", "closed", "cancelled"},
    "reconciled": {"cancelled", "filled", "partially_filled", "protective_exit_active", "closed"},
    "protective_exit_active": {"closed"},
    "rejected": set(),
    "cancelled": set(),
    "closed": set(),
}


class OrderLifecycleError(Exception):
    pass


@dataclass
class Order:
    client_id: str
    symbol: str
    qty: int
    state: str = "signal"
    filled_qty: int = 0
    events: List[str] = field(default_factory=list)

    def transition(self, event: str, safe: bool = True) -> None:
        if self.state == "unknown" and event == "retry":
            raise OrderLifecycleError("unknown result must be reconciled, not retried")
        if event == "retry" and safe:
            raise OrderLifecycleError("duplicate/retry signal is forbidden")
        nxt = {
            "approve": "approved",
            "preflight_pass": "preflight_passed",
            "submit": "submitted",
            "accept": "accepted",
            "reject": "rejected",
            "timeout": "unknown",
            "partial_fill": "partially_filled",
            "fill": "filled",
            "cancel": "cancelled",
            "reconcile": "reconciled",
            "protective": "protective_exit_active",
            "close": "closed",
        }.get(event)
        if nxt is None or nxt not in ALLOWED_TRANSITIONS.get(self.state, set()):
            raise OrderLifecycleError(f"illegal transition {self.state} -[{event}]-> {nxt}")
        self.state = nxt
        self.events.append(event)

    def apply_fill(self, fill_qty: int) -> None:
        if fill_qty <= 0 or fill_qty > self.qty:
            raise OrderLifecycleError("invalid fill quantity")
        self.filled_qty = fill_qty
        self.transition("partial_fill" if fill_qty < self.qty else "fill", safe=True)

    @property
    def sellable_qty(self) -> int:
        return self.filled_qty

    def protective_exit(self, qty: int) -> None:
        if qty <= 0 or qty > self.sellable_qty:
            raise OrderLifecycleError("sell exceeds sellable_qty")
        self.transition("protective", safe=True)


class OrderBook:
    """Enforces one client id per signal and no duplicate orders."""

    def __init__(self) -> None:
        self._orders: Dict[str, Order] = {}
        self._seen_signals: set = set()

    def create(self, signal_id: str, symbol: str, qty: int) -> Order:
        if signal_id in self._seen_signals:
            raise OrderLifecycleError("duplicate signal")
        self._seen_signals.add(signal_id)
        order = Order(client_id=signal_id, symbol=symbol, qty=qty)
        self._orders[signal_id] = order
        return order

    def get(self, client_id: str) -> Order:
        return self._orders[client_id]
