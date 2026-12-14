"""حالة التطبيق المفتاحية المحفوظة في قاعدة بيانات الحالة (على الفوليوم).

جدول ``app_state`` جوه ``state/egx33.db`` — نفس الملف اللي على الفوليوم، فالقيم
بتفضل زي ما هي بعد أي نشر أو إعادة تشغيل. مفيش أي كود بيكتب قيمة افتراضية فوق
قيمة موجودة؛ الافتراضي بيتستخدم بس لو المفتاح مش متسجل خالص.
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS app_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT
);
"""


def _connect(cfg) -> sqlite3.Connection:
    """اتصال قصير العمر لكل عملية — بيتقفل بعدها، فمفيش حالة مشتركة بين الثريدات."""
    path = Path(cfg.path_for("db")).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30, check_same_thread=False)
    conn.executescript(SCHEMA)
    return conn


def get(cfg, key: str, default: Any = None) -> Any:
    """القيمة المحفوظة للمفتاح، أو ``default`` لو المفتاح مش موجود."""
    conn = _connect(cfg)
    try:
        row = conn.execute("SELECT value FROM app_state WHERE key = ?", (key,)).fetchone()
    finally:
        conn.close()
    if row is None:
        return default
    try:
        return json.loads(row[0])
    except Exception:
        return default


def has(cfg, key: str) -> bool:
    conn = _connect(cfg)
    try:
        row = conn.execute("SELECT 1 FROM app_state WHERE key = ?", (key,)).fetchone()
    finally:
        conn.close()
    return row is not None


def put(cfg, key: str, value: Any) -> Any:
    conn = _connect(cfg)
    try:
        conn.execute(
            "INSERT INTO app_state (key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (key, json.dumps(value, ensure_ascii=False), time.strftime("%Y-%m-%d %H:%M:%S")),
        )
        conn.commit()
    finally:
        conn.close()
    return value
