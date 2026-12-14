"""تحميل الأسرار من ملف .env محلي — بشكل آمن وبدون كتابتها في السجلات.

القواعد:
  * المتغير الموجود أصلاً في البيئة له الأولوية (ما يتكتبش فوقه).
  * الأسطر اللي بتبدأ بـ # أو القيم اللي بتبدأ بـ CHANGE_ME_ بتتجاهل.
  * دالة التحميل بترجّع أسماء المفاتيح بس، مش القيم، عشان ما تسربش سر بالغلط.
"""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_env(path: str | os.PathLike | None = None) -> frozenset[str]:
    """حمّل .env إلى os.environ وارجع أسماء المفاتيح اللي اتحمّلت بس."""
    p = Path(path) if path else ROOT / ".env"
    loaded: set[str] = set()
    if not p.is_file():
        return frozenset()

    try:
        text = p.read_text(encoding="utf-8-sig")
    except OSError:
        return frozenset()

    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if not key or value.startswith("CHANGE_ME_"):
            continue
        if key in os.environ:
            continue
        os.environ[key] = value
        loaded.add(key)

    return frozenset(loaded)
