"""Audited, bounded strategy overrides (set only through the main endpoint).

Only whitelisted strategy parameters inside sane bounds, plus a ticker veto list (news) and an
optional index-regime gate on NEW BUY signals. Caps, live and auto flags are NOT editable here.
State persists in state/strategy_overrides.json and is re-applied at server start.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

BOUNDS = {  # dotted key: (min, max, integer?)
    "signals.min_score": (0.40, 0.90, False),
    "signals.min_confluence_tools": (2, 6, True),
    "signals.min_rr": (1.2, 4.0, False),
    "signals.entry_buffer_atr": (0.0, 1.0, False),
    "signals.stop_buffer_atr": (0.10, 1.0, False),
    "signals.max_stop_pct": (2.0, 10.0, False),
    "signals.max_signals_per_session": (1, 8, True),
    "signals.max_holding_days": (1, 20, True),
    "signals.take_profit_1_pct": (0.2, 3.0, False),
    "signals.take_profit_2_pct": (0.4, 6.0, False),
}
MAX_VETO_HOURS = 72
_lock = threading.Lock()


def _path(cfg) -> Path:
    return cfg.path_for("state_dir") / "strategy_overrides.json"


def load(cfg) -> Dict[str, Any]:
    try:
        d = json.loads(_path(cfg).read_text(encoding="utf-8"))
        if isinstance(d, dict):
            return d
    except Exception:
        pass
    return {"params": {}, "veto": {}, "regime_filter": False}


def _save(cfg, d: Dict[str, Any]) -> None:
    p = _path(cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")


def _set_cfg(cfg, dotted: str, value) -> None:
    node = cfg.data
    parts = dotted.split(".")
    for part in parts[:-1]:
        node = node.setdefault(part, {})
    node[parts[-1]] = value


def apply(cfg) -> Dict[str, Any]:
    d = load(cfg)
    for k, v in (d.get("params") or {}).items():
        if k in BOUNDS:
            _set_cfg(cfg, k, v)
    return d


def current_params(cfg) -> Dict[str, Any]:
    return {k: cfg.get(k) for k in BOUNDS}


def set_params(cfg, changes: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(changes, dict) or not changes:
        return {"ok": False, "error": "params must be a non-empty object"}
    clean = {}
    for k, v in changes.items():
        if k not in BOUNDS:
            return {"ok": False, "error": f"{k} is not an editable strategy parameter",
                    "editable": sorted(BOUNDS)}
        lo, hi, isint = BOUNDS[k]
        try:
            x = int(v) if isint else float(v)
        except Exception:
            return {"ok": False, "error": f"{k} must be a number"}
        if not (lo <= x <= hi):
            return {"ok": False, "error": f"{k} must be between {lo} and {hi}"}
        clean[k] = x
    with _lock:
        before = {k: cfg.get(k) for k in clean}
        d = load(cfg)
        d.setdefault("params", {}).update(clean)
        _save(cfg, d)
        for k, v in clean.items():
            _set_cfg(cfg, k, v)
    return {"ok": True, "before": before, "after": clean}


def set_veto(cfg, ticker: str, hours: float, reason: str, clear: bool = False) -> Dict[str, Any]:
    ticker = ticker.upper()
    with _lock:
        d = load(cfg)
        v = d.setdefault("veto", {})
        if clear:
            v.pop(ticker, None)
        else:
            hours = max(0.5, min(float(hours), MAX_VETO_HOURS))
            v[ticker] = {"until": time.time() + hours * 3600, "reason": str(reason)[:200],
                         "set_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        _save(cfg, d)
    return {"ok": True, "veto": active_vetoes(cfg)}


def active_vetoes(cfg) -> Dict[str, Any]:
    now = time.time()
    return {t: x for t, x in (load(cfg).get("veto") or {}).items() if x.get("until", 0) > now}


def is_vetoed(cfg, ticker: str) -> Optional[str]:
    x = active_vetoes(cfg).get(str(ticker).upper())
    return x.get("reason") or "veto" if x else None


def set_regime(cfg, on: bool) -> Dict[str, Any]:
    with _lock:
        d = load(cfg)
        d["regime_filter"] = bool(on)
        _save(cfg, d)
    return {"ok": True, "regime_filter": bool(on)}


def regime_blocks_buys(cfg, store, tickers) -> Optional[str]:
    """When enabled: block NEW BUY signals if the EGX33 equal-weight proxy is below its 50-day MA."""
    if not load(cfg).get("regime_filter"):
        return None
    try:
        series = []
        for t in tickers:
            rows = store.daily(t, limit=80)
            if len(rows) >= 55:
                series.append([float(r["close"]) for r in rows[-55:]])
        if len(series) < 5:
            return None
        norm = [sum(s[i] / s[0] for s in series) / len(series) for i in range(55)]
        ma50 = sum(norm[-50:]) / 50
        if norm[-1] < ma50:
            return "regime filter: EGX33 proxy below its 50-day average, new buys paused"
    except Exception:
        return None
    return None
