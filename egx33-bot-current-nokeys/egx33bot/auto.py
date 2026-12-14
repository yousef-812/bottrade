"""حالة التنفيذ التلقائي (مفتاح من التطبيق).

بتتخزن في جدول ``app_state`` جوه قاعدة بيانات الحالة على الفوليوم، فبتفضل زي ما
هي بعد أي نشر أو إعادة تشغيل. ملف ``state/auto_execute.json`` بقى نسخة مرآة
للمراجعة فقط — القراءة دايمًا من الداتابيز.

تفعيله بيحتاج كلمة ``AUTO`` صريحة عشان مفيش ضغطة غلط تفتح تداول حقيقي.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, Optional

from . import appstate

KEY = "auto_execute"

DEFAULT: Dict[str, Any] = {
    "enabled": False,
    "enabled_at": None,
    "enabled_by": None,
    "last_run": None,
}


def state_path(cfg) -> Path:
    return cfg.path_for("state_dir") / "auto_execute.json"


def _from_file(cfg) -> Optional[Dict[str, Any]]:
    try:
        raw = json.loads(state_path(cfg).read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else None
    except Exception:
        return None


def load(cfg) -> Dict[str, Any]:
    state = dict(DEFAULT)
    stored = appstate.get(cfg, KEY, None)
    if isinstance(stored, dict):
        state.update(stored)
    else:
        # ترحيل لمرة واحدة من الملف القديم، لو موجود.
        legacy = _from_file(cfg)
        if legacy:
            state.update(legacy)
            try:
                appstate.put(cfg, KEY, state)
            except Exception:
                pass
    state["enabled"] = bool(state.get("enabled", False))
    return state


def _write(cfg, state: Dict[str, Any]) -> Dict[str, Any]:
    appstate.put(cfg, KEY, state)  # المصدر الرسمي: الداتابيز على الفوليوم
    try:  # نسخة مرآة للمراجعة، مش مصدر للحقيقة
        path = state_path(cfg)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    return state


def phrase_error(enabled: bool, phrase: Optional[str]) -> Optional[str]:
    """عند التفعيل لازم كلمة AUTO — عند الإلغاء مفيش تأكيد مطلوب."""
    if enabled and str(phrase or "").strip().upper() != "AUTO":
        return "تفعيل التنفيذ التلقائي محتاج كلمة AUTO كتأكيد صريح"
    return None


def set_enabled(cfg, enabled: bool, by: str = "app") -> Dict[str, Any]:
    state = load(cfg)
    state["enabled"] = bool(enabled)
    state["enabled_at"] = time.strftime("%Y-%m-%d %H:%M:%S") if enabled else None
    state["enabled_by"] = by if enabled else None
    if not enabled:
        state["last_run"] = None
    return _write(cfg, state)


def record_run(cfg, result: Dict[str, Any]) -> None:
    state = load(cfg)
    state["last_run"] = {
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "attempted": int(result.get("attempted", 0)),
        "executed": int(result.get("executed", 0)),
        "errors": list(result.get("errors", []))[:10],
    }
    _write(cfg, state)
