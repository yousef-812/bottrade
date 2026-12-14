"""فلتر السيولة: يستبعد الأسهم الضعيفة قبل إصدار أي إشارة."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence


def compute(
    candles: Sequence[Dict[str, Any]],
    market_cap: Optional[float] = None,
    cfg: Optional[Dict[str, Any]] = None,
    window: int = 20,
) -> Dict[str, Any]:
    cfg = cfg or {}
    liq = cfg.get("liquidity", {}) if isinstance(cfg, dict) else {}
    min_adtv = float(liq.get("min_adtv_egp", 5_000_000))
    min_vol = float(liq.get("min_avg_volume_shares", 50_000))
    min_turnover = float(liq.get("min_turnover_egp", 2_000_000))

    recent = candles[-window:] if len(candles) >= window else list(candles)
    values = [(c["close"] or 0) * (c.get("volume") or 0) for c in recent]
    values = [v for v in values if v > 0]
    vols = [c.get("volume") or 0 for c in recent]

    adtv = sum(values) / len(values) if values else 0.0
    sorted_vals = sorted(values)
    median_adtv = sorted_vals[len(sorted_vals) // 2] if sorted_vals else 0.0
    avg_vol = sum(vols) / len(vols) if vols else 0.0
    turnover_pct = (adtv / market_cap * 100.0) if market_cap else None

    reasons: List[str] = []
    if adtv < min_adtv:
        reasons.append(f"متوسط قيمة التداول اليومي {adtv/1e6:.2f} مليون < الحد {min_adtv/1e6:.2f} مليون")
    if avg_vol < min_vol:
        reasons.append(f"متوسط حجم التداول {avg_vol:,.0f} سهم < الحد {min_vol:,.0f}")
    if adtv and adtv < min_turnover:
        reasons.append(f"قيمة التداول {adtv/1e6:.2f} مليون < الحد {min_turnover/1e6:.2f} مليون")

    return {
        "adtv": adtv,
        "median_adtv": median_adtv,
        "avg_volume": avg_vol,
        "turnover_pct": turnover_pct,
        "passes": not reasons,
        "reasons": reasons,
        "window": len(recent),
    }
