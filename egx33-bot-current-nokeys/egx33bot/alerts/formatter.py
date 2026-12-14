"""صياغة رسالة الإشارة بالصيغة الحرفية المطلوبة + سطر التنبيه الإلزامي."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

DISCLAIMER = (
    "هذه الإشارة ناتجة عن تحليل آلي وليست توصية استثمارية، "
    "والقرار والمسؤولية على المستخدم."
)


def _num(x: Optional[float], digits: int = 2) -> str:
    if not isinstance(x, (int, float)):
        return "—"
    return f"{x:,.{digits}f}"


def _levels(values: Sequence[Any], count: int = 3, filler: Optional[float] = None) -> List[str]:
    out: List[str] = []
    for v in values or []:
        price = v["price"] if isinstance(v, dict) else v
        if isinstance(price, (int, float)):
            out.append(_num(price))
    while len(out) < count and filler is not None:
        out.append(_num(filler))
    while len(out) < count:
        out.append("—")
    return out[:count]


def format_signal(
    signal: Dict[str, Any],
    disclaimer: str = DISCLAIMER,
    include_disclaimer: bool = True,
) -> str:
    """رسالة «فرصة شراء» بالصيغة الحرفية المطلوبة."""
    name = signal.get("name_ar") or signal.get("name_en") or signal.get("ticker", "")
    direction = signal.get("direction", "BUY")
    is_buy = direction == "BUY"
    title = "فرصة شراء" if is_buy else "فرصة بيع"
    zone_label = "منطقة الشراء" if is_buy else "منطقة البيع"

    res = _levels(signal.get("resistances") or [], 3, filler=signal.get("target1"))
    sup = _levels(signal.get("supports") or [], 3, filler=signal.get("stop"))

    note = signal.get("note") or ""
    if not note:
        note = (
            f"السهم مرجح الوصول إلى {_num(signal.get('target1'))} ثم يتم إعادة "
            f"التصحيح عند الدعوم {sup[0]} و{sup[1]} و{sup[2]}"
        )

    lines = [
        title,
        f"اسم السهم: {name}",
        f"{zone_label}: من {_num(signal.get('entry_low'))} إلى {_num(signal.get('entry_high'))}",
        f"هدف ١: {_num(signal.get('target1'))}",
        f"هدف ٢: {_num(signal.get('target2'))}",
        f"وقف الخسارة: {_num(signal.get('stop'))}",
        f"المقاومات: {res[0]} / {res[1]} / {res[2]}",
        f"الدعوم: {sup[0]} / {sup[1]} / {sup[2]}",
        f"ملحوظة: {note}",
    ]
    extra = signal.get("extra_lines") or []
    if extra:
        lines.extend(extra)
    if include_disclaimer:
        lines.append(disclaimer)
    return "\n".join(lines)


def format_exit_intent(
    signal: Dict[str, Any],
    reason: str,
    disclaimer: str = DISCLAIMER,
) -> str:
    """رسالة نية خروج (بيع) — بنفس الترويسة والإلزام."""
    name = signal.get("name_ar") or signal.get("ticker", "")
    lines = [
        "نية خروج",
        f"اسم السهم: {name}",
        f"السبب: {reason}",
        f"سعر الخروج المقترح: {_num(signal.get('exit_price') or signal.get('target1'))}",
        f"وقف الخسارة الحالي: {_num(signal.get('stop'))}",
        f"الهدف: {_num(signal.get('target2'))}",
    ]
    lines.append(disclaimer)
    return "\n".join(lines)
