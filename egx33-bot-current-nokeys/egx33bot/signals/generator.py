"""توليد الإشارات: دمج القواعد + السيولة + المخاطر + منع التكرار."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional

from ..analysis.engine import Analysis
from . import rules as rules_mod
from . import risk as risk_mod


def fingerprint(ticker: str, session: str, direction: str, entry_low, entry_high, tp1, stop) -> str:
    raw = "|".join([
        ticker, session, direction,
        f"{entry_low:.2f}" if isinstance(entry_low, (int, float)) else "x",
        f"{entry_high:.2f}" if isinstance(entry_high, (int, float)) else "x",
        f"{tp1:.2f}" if isinstance(tp1, (int, float)) else "x",
        f"{stop:.2f}" if isinstance(stop, (int, float)) else "x",
    ])
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _confluence_ok(groups: List[str], cfg: Dict[str, Any]) -> tuple[bool, str]:
    sc = cfg.get("signals", {}) if isinstance(cfg, dict) else {}
    min_tools = int(sc.get("min_confluence_tools", 3))
    need_structure = bool(sc.get("require_structure_rule", True))
    structure_groups = {"structure", "pattern", "wave"}
    momentum_groups = {"momentum", "oscillator", "forecast"}
    if len(groups) < min_tools:
        return False, f"أدوات متوافقة {len(groups)} < {min_tools}"
    if need_structure and not (set(groups) & structure_groups):
        return False, "لا توجد أداة بنية/نمط/موجة"
    if not (set(groups) & momentum_groups):
        return False, "لا توجد أداة زخم/مذبذب/توقع"
    return True, ""


def generate(
    analysis: Analysis,
    ticker: str,
    name_ar: str,
    cfg: Dict[str, Any],
    learner: Optional[Dict[str, float]] = None,
    session: str = "",
    account_size: Optional[float] = None,
    direction: str = "bull",
) -> Dict[str, Any]:
    """يعيد قاموس إشارة أو None + سبب الرفض."""
    sc = cfg.get("signals", {}) if isinstance(cfg, dict) else {}
    min_score = float(sc.get("min_score", 0.55))

    # 1) السيولة
    liq = analysis.liquidity or {}
    if not liq.get("passes", True):
        return {"ok": False, "reason": "سيولة غير كافية: " + "; ".join(liq.get("reasons", [])),
                "ticker": ticker}

    # 2) القواعد
    direction_key = "bull" if direction == "bull" else "bear"
    ev = rules_mod.evaluate(analysis.features, rules_mod.rules_for(direction_key), learner)
    if not ev["satisfied"]:
        return {"ok": False, "reason": "لا توجد قاعدة دخول متحققة", "ticker": ticker}

    conf_ok, conf_why = _confluence_ok(ev["groups"], cfg)
    if not conf_ok:
        return {"ok": False, "reason": f"توافق الأدوات غير كافٍ ({conf_why})", "ticker": ticker,
                "groups": ev["groups"], "detail": ev}
    if ev["score"] < min_score:
        return {"ok": False, "reason": f"الدرجة {ev['score']:.2f} < الحد {min_score}", "ticker": ticker,
                "detail": ev}

    # 3) المخاطر
    plan = risk_mod.build_plan(analysis, direction_key, cfg, account_size)
    if plan["rejects"]:
        return {"ok": False, "reason": "; ".join(plan["rejects"]), "ticker": ticker, "plan": plan}

    # 4) peripherals
    supports = plan["supports"]
    resistances = plan["resistances"]
    note_target = plan["target1"]
    note_supports = " و".join(f"{s:.2f}" for s in supports[:3]) or "—"

    return {
        "ok": True,
        "ticker": ticker,
        "name_ar": name_ar,
        "direction": plan["direction"],
        "entry_low": plan["entry_low"],
        "entry_high": plan["entry_high"],
        "entry_ref": plan["entry_ref"],
        "target1": plan["target1"],
        "target2": plan["target2"],
        "stop": plan["stop"],
        "rr": plan["rr"],
        "stop_pct": plan["stop_pct"],
        "score": ev["score"],
        "tools": ev["groups"],
        "satisfied": ev["satisfied"],
        "labels": rules_mod.format_labels(ev["satisfied"], analysis.features),
        "supports": supports,
        "resistances": resistances,
        "note": (
            f"السهم مرجح الوصول إلى {note_target:.2f} ثم يتم إعادة التصحيح "
            f"عند الدعوم {note_supports}"
        ),
        "position": plan["position"],
        "forecast": {
            "p_up": analysis.forecast.get("p_up"),
            "expected_move_pct": analysis.forecast.get("expected_move_pct"),
        },
        "elliott": analysis.elliott.get("label"),
        "liquidity": {"adtv": liq.get("adtv")},
        "analysis": {
            "close": analysis.close,
            "atr": analysis.ind.get("atr"),
            "rsi14": analysis.ind.get("rsi14"),
            "ma20": analysis.ind.get("ma20"),
            "ma50": analysis.ind.get("ma50"),
            "ma200": analysis.ind.get("ma200"),
        },
        "fingerprint": fingerprint(
            ticker, session or analysis.date, plan["direction"],
            plan["entry_low"], plan["entry_high"], plan["target1"], plan["stop"],
        ),
    }


def evaluate_cancels(analysis: Analysis, signal: Dict[str, Any]) -> List[str]:
    """يرجّع أسباب الإلغاء إن وُجدت (تُستخدم قبل تنفيذ إشارة معلّقة)."""
    feats = dict(analysis.features)
    stop = signal.get("stop")
    close = analysis.close
    feats["stop_hit"] = bool(stop and close <= stop)
    ev = rules_mod.evaluate(feats, rules_mod.CANCEL_RULES)
    return [f"{r['label']}" for r in ev["satisfied"]]


def signal_to_row(sig: Dict[str, Any], session: str, isin: str = "", name_en: str = "",
                  message: str = "") -> Dict[str, Any]:
    """يحوّل قاموس الإشارة إلى صف قاعدة البيانات."""
    return {
        "created_at": "",
        "session": session,
        "ticker": sig["ticker"],
        "isin": isin,
        "name_ar": sig.get("name_ar", ""),
        "name_en": name_en,
        "direction": sig["direction"],
        "status": "pending",
        "entry_low": sig["entry_low"],
        "entry_high": sig["entry_high"],
        "target1": sig["target1"],
        "target2": sig["target2"],
        "stop": sig["stop"],
        "rr": sig["rr"],
        "resistances": sig.get("resistances"),
        "supports": sig.get("supports"),
        "note": sig.get("note"),
        "message": message,
        "score": sig.get("score"),
        "tools": sig.get("tools"),
        "fingerprint": sig["fingerprint"],
        "payload": json.dumps(sig, ensure_ascii=False),
    }
