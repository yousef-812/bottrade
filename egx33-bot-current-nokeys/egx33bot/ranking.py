"""Rank competing signals and split the available cash between them.

Rule (same for the app list and for automatic execution):
1. Higher score first (scores within 0.01 count as equal).
2. Then higher liquidity (average daily traded value).
3. Then better reward/risk.
4. Then older signal id (stable).
Cash is handed out in that order. Each BUY is sized with the same caps the
order check uses (max order value, position % of cash); when cash left cannot
buy one share the signal is skipped and the reason says which signal used it.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional


def _payload(sig: Dict[str, Any]) -> Dict[str, Any]:
    raw = sig.get("payload")
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw:
        try:
            d = json.loads(raw)
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}
    return {}


def metrics(sig: Dict[str, Any]) -> Dict[str, float]:
    p = _payload(sig)
    score = sig.get("score")
    if score is None:
        score = p.get("score")
    adtv = (p.get("liquidity") or {}).get("adtv")
    rr = sig.get("rr")
    if rr is None:
        rr = p.get("rr")
    def f(v):
        try:
            return float(v)
        except Exception:
            return 0.0
    return {"score": f(score), "adtv": f(adtv), "rr": f(rr)}


def rank(sigs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    def key(s):
        m = metrics(s)
        return (-round(m["score"], 2), -m["adtv"], -m["rr"], int(s.get("id") or 0))
    out = sorted(sigs, key=key)
    for i, s in enumerate(out, 1):
        m = metrics(s)
        s["rank"] = i
        s["rank_info"] = m
    return out


def allocate(ranked: List[Dict[str, Any]], cash: Optional[float], policy) -> Dict[int, Dict[str, Any]]:
    """Walk ranked BUY signals, spending `cash` in order. SELLs are not cash-limited."""
    left = None if cash is None else float(cash)
    plan: Dict[int, Dict[str, Any]] = {}
    used_by = None
    for s in ranked:
        sid = int(s.get("id") or 0)
        if str(s.get("direction") or "BUY").upper() != "BUY":
            plan[sid] = {"fund": True, "shares": None, "note": "بيع: بحسب الحيازة"}
            continue
        p = _payload(s)
        px = s.get("entry_ref") or p.get("entry_ref") or s.get("entry_high") or s.get("entry_low")
        try:
            px = round(float(px), 2)
        except Exception:
            px = 0.0
        pos = p.get("position") or {}
        want = int(pos.get("shares") or 0)
        if px <= 0 or want <= 0:
            plan[sid] = {"fund": False, "shares": 0, "note": "بيانات الأمر ناقصة"}
            continue
        caps = [want]
        if policy.max_order_value > 0:
            caps.append(int(policy.max_order_value // px))
        if left is not None:
            caps.append(int(left // px))
            caps.append(int(float(cash) * policy.max_position_pct / 100.0 // px))
        n = max(0, min(caps))
        if n < 1:
            why = "الرصيد المتبقي لا يكفي لسهم واحد"
            if used_by:
                why += " بعد تخصيصه للسهم " + used_by
            plan[sid] = {"fund": False, "shares": 0, "note": why}
            continue
        cost = round(n * px, 2)
        plan[sid] = {"fund": True, "shares": n, "value": cost,
                     "note": "ترتيب %d: درجة %.2f" % (s.get("rank", 0), metrics(s)["score"])}
        if left is not None:
            left = max(0.0, left - cost)
        used_by = str(s.get("ticker") or "")
    return plan
