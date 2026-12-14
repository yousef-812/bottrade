"""تحميل إعدادات الروبوت من ملف منفصل + مسارات المشروع."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict

from .envfile import load_env

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SETTINGS = ROOT / "config" / "settings.json"

# حمّل .env قبل أي قراءة للبيئة (مفاتيح الوسيط/التنبيهات).
load_env(ROOT / ".env")


class Config:
    """غلاف بسيط حول ملف الإعدادات JSON مع وصول بالمفتاح النقطي."""

    def __init__(self, data: Dict[str, Any], path: Path):
        self.data = data
        self.path = path
        self.root = path.parent.parent

    # ------------------------------------------------------------------ #
    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.data
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def __getitem__(self, key: str) -> Any:
        return self.data[key]

    # ------------------------------------------------------------------ #
    def path_for(self, key: str) -> Path:
        """مسار نسبي من إعدادات paths."""
        rel = self.get(f"paths.{key}", key)
        p = Path(rel)
        return p if p.is_absolute() else (self.root / p)

    def ensure_dirs(self) -> None:
        for key in ("candles_dir", "logs_dir", "reports_dir", "state_dir", "data"):
            d = self.path_for(key)
            d.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ #
    def to_json(self) -> str:
        return json.dumps(self.data, ensure_ascii=False, indent=2)


def load_config(path: str | os.PathLike | None = None) -> Config:
    p = Path(path) if path else DEFAULT_SETTINGS
    if not p.exists():
        raise FileNotFoundError(
            f"ملف الإعدادات غير موجود: {p}. أنشئه أو استخدم --config."
        )
    with p.open(encoding="utf-8") as fh:
        data = json.load(fh)
    # Deployment switch: EGX33_LIVE=1 turns real order sending on (default: config value).
    env_live = os.environ.get("EGX33_LIVE")
    if env_live is not None and isinstance(data.get("execution"), dict):
        on = env_live.strip().lower() in ("1", "true", "yes", "on")
        data["execution"]["live"] = on
        data["execution"]["mode"] = "live" if on else "paper"
    return Config(data, p.resolve())


@dataclass
class Universe:
    """بيانات وصفية لمصدر قائمة الأسهم."""

    index: str
    name_ar: str
    source_url: str
    file: str
    auto_update_days: int
