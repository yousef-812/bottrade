"""Mandatory tests for EGX33_INTRADAY_V1 (paper logic, no broker)."""

import copy
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from egx33bot.intraday_v1 import (  # noqa: E402
    NO_TRADE,
    DayState,
    Fees,
    OrderBook,
    OrderLifecycleError,
    quote_is_fresh,
    signal,
    size_order,
    symbol_allowed,
)


def cfg():
    with open(os.path.join(ROOT, "config", "intraday_v1.json"), encoding="utf-8") as f:
        c = json.load(f)
    c["enabled"] = True
    return c


def quote(symbol="COMI", ts=None, bid=10.0, ask=10.02):
    import time
    return {
        "symbol": symbol,
        "source_ts": time.time() if ts is None else ts,
        "bid": bid,
        "ask": ask,
        "tick": 0.01,
    }


def bars_15m(close=11.0, vwap=10.5):
    out = []
    for i in range(60):
        c = 10.0 + (1.0 * i / 59) if i < 59 else close
        out.append({
            "open": 10.0, "high": max(c, 11.2), "low": 9.9, "close": c,
            "volume": 100000, "vwap": vwap,
        })
    return out


def bars_5m(low=9.99, high=10.1, close=10.08, vol=50000):
    prev = {"open": 10.0, "high": 10.0, "low": 9.9, "close": 10.0, "volume": 30000, "vwap": 10.0}
    last = {"open": 10.0, "high": high, "low": low, "close": close, "volume": vol, "vwap": 10.0}
    return [copy.deepcopy(prev) for _ in range(59)] + [last]


def make_signal():
    return signal(
        bars_5m(), bars_15m(), quote(), cfg(),
        official_members={"COMI"}, adtv_egp=10_000_000, intraday_eligible=True,
    )


# 1. stale data blocks
def test_stale_data_blocks():
    c = cfg()
    assert not quote_is_fresh(quote(ts=0), c)
    assert signal(bars_5m(), bars_15m(), quote(ts=0), c,
                  official_members={"COMI"}, adtv_egp=10_000_000) == NO_TRADE


# 2. out-of-universe symbol blocks
def test_out_of_universe_blocks():
    c = cfg()
    assert not symbol_allowed("FAITA", c, official_members={"FAITA", "COMI"})
    assert signal(bars_5m(), bars_15m(), quote(symbol="FAITA"), c,
                  official_members={"COMI"}, adtv_egp=10_000_000) == NO_TRADE


# 3. zero qty / negative fees => NO_TRADE
def test_zero_qty_or_negative_fees_no_trade():
    c = cfg()
    sig = make_signal()
    assert sig != NO_TRADE
    assert size_order(sig, c, Fees(3, 3), free_intraday_cash=0) == NO_TRADE
    huge_fees = Fees(100000, 100000)
    assert size_order(sig, c, huge_fees, free_intraday_cash=500) == NO_TRADE


# 4. duplicate signal does not create a second order
def test_duplicate_signal_no_duplicate_order():
    ob = OrderBook()
    ob.create("sig1", "COMI", 100)
    with pytest.raises(OrderLifecycleError):
        ob.create("sig1", "COMI", 100)


# 5. timeout after submitted => unknown, no retry
def test_timeout_unknown_no_retry():
    ob = OrderBook()
    o = ob.create("sig2", "COMI", 100)
    for e in ("approve", "preflight_pass", "submit", "timeout"):
        o.transition(e)
    assert o.state == "unknown"
    with pytest.raises(OrderLifecycleError):
        o.transition("retry")
    o.transition("reconcile")
    assert o.state == "reconciled"


# 6. partial fill is not counted as full fill
def test_partial_fill_not_full():
    ob = OrderBook()
    o = ob.create("sig3", "COMI", 100)
    for e in ("approve", "preflight_pass", "submit", "accept"):
        o.transition(e)
    o.apply_fill(40)
    assert o.filled_qty == 40 and o.state == "partially_filled"
    with pytest.raises(OrderLifecycleError):
        o.apply_fill(200)


# 7. sell never exceeds sellable_qty
def test_sell_never_exceeds_sellable():
    ob = OrderBook()
    o = ob.create("sig4", "COMI", 100)
    for e in ("approve", "preflight_pass", "submit", "accept"):
        o.transition(e)
    o.apply_fill(40)
    assert o.sellable_qty == 40
    with pytest.raises(OrderLifecycleError):
        o.protective_exit(41)
    o.protective_exit(40)
    assert o.state == "protective_exit_active"
    o.transition("close")
    assert o.state == "closed"


# 8. stop / target / time / forced close lifecycle works
def test_exit_paths_lifecycle():
    for path in (
        ("fill", "protective", "close"),
        ("fill", "close"),
        ("partially_filled", "close"),
    ):
        ob = OrderBook()
        o = ob.create("sig5", "COMI", 100)
        for e in ("approve", "preflight_pass", "submit", "accept"):
            o.transition(e)
        if path[0] == "fill":
            o.apply_fill(100)
        else:
            o.apply_fill(50)
        if path[1] == "protective":
            o.protective_exit(o.sellable_qty)
        o.transition(path[-1])
        assert o.state == "closed"


# 9. daily loss and emergency stop block new orders
def test_daily_limits_block():
    c = cfg()
    assert DayState().allows_new_order(c)
    assert not DayState(daily_realized_pnl=-10).allows_new_order(c)
    assert not DayState(daily_realized_pnl=-40).allows_new_order(c)
    assert not DayState(halted=True).allows_new_order(c)
    assert not DayState(new_trades=2).allows_new_order(c)


# 10. executor disconnect/recovery => reconciliation, not guessing
def test_disconnect_reconcile_not_guess():
    ob = OrderBook()
    o = ob.create("sig6", "COMI", 100)
    for e in ("approve", "preflight_pass", "submit", "timeout"):
        o.transition(e)
    assert o.state == "unknown"
    assert o.filled_qty == 0
    with pytest.raises(OrderLifecycleError):
        o.apply_fill(100)
    o.transition("reconcile")
    assert o.state == "reconciled"
