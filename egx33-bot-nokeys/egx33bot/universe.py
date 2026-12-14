"""قائمة أسهم مؤشر الشريعة EGX33: تحميل، تحقق، وتحديث دوري.

مصدر القائمة الرسمي: البورصة المصرية (EGX) — صفحة EGX 33 Shariah Constituents.
الملف المحلي `config/universe_egx33.csv` هو نسخة مُخزَّنة مع تاريخ آخر تحديث
والمصدر، ليعمل الروبوت حتى لو تعذّر الوصول للموقع.
"""

from __future__ import annotations

import csv
import datetime as dt
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from .providers.egx_official import EgxOfficial

CSV_FIELDS = [
    "ticker", "isin", "name_ar", "name_en", "sector_ar", "listed_shares",
    "par_value", "last_close", "last_trade_date", "shariah", "as_of", "source",
]


@dataclass
class Stock:
    ticker: str
    isin: str = ""
    name_ar: str = ""
    name_en: str = ""
    sector_ar: str = ""
    listed_shares: Optional[float] = None
    par_value: Optional[float] = None
    last_close: Optional[float] = None
    last_trade_date: str = ""
    shariah: str = "Y"
    as_of: str = ""
    source: str = ""

    @property
    def display(self) -> str:
        return self.name_ar or self.name_en or self.ticker


@dataclass
class UniverseInfo:
    index: str
    index_name_ar: str
    source_url: str
    as_of: str
    source: str
    count: int
    stale_days: Optional[int] = None
    warnings: List[str] = field(default_factory=list)


def _csv_path(cfg) -> Path:
    return cfg.root / cfg.get("universe.file", "config/universe_egx33.csv")


def read_universe_csv(path: Path) -> List[Stock]:
    if not path.exists():
        return []
    out: List[Stock] = []
    with path.open(encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            ticker = (row.get("ticker") or "").strip().upper()
            if not ticker:
                continue
            def num(key):
                raw = (row.get(key) or "").strip()
                try:
                    return float(raw)
                except Exception:
                    return None
            out.append(
                Stock(
                    ticker=ticker,
                    isin=(row.get("isin") or "").strip(),
                    name_ar=(row.get("name_ar") or "").strip(),
                    name_en=(row.get("name_en") or "").strip(),
                    sector_ar=(row.get("sector_ar") or "").strip(),
                    listed_shares=num("listed_shares"),
                    par_value=num("par_value"),
                    last_close=num("last_close"),
                    last_trade_date=(row.get("last_trade_date") or "").strip(),
                    shariah=(row.get("shariah") or "Y").strip(),
                    as_of=(row.get("as_of") or "").strip(),
                    source=(row.get("source") or "").strip(),
                )
            )
    return out


def write_universe_csv(path: Path, stocks: List[Stock], as_of: str, source: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for s in stocks:
            writer.writerow(
                {
                    "ticker": s.ticker,
                    "isin": s.isin,
                    "name_ar": s.name_ar,
                    "name_en": s.name_en,
                    "sector_ar": s.sector_ar,
                    "listed_shares": s.listed_shares,
                    "par_value": s.par_value,
                    "last_close": s.last_close,
                    "last_trade_date": s.last_trade_date,
                    "shariah": s.shariah,
                    "as_of": as_of,
                    "source": source,
                }
            )


def load_universe(cfg) -> tuple[List[Stock], UniverseInfo]:
    """يحمّل القائمة المحلية ويحسب حداثتها."""
    path = _csv_path(cfg)
    stocks = read_universe_csv(path)
    warnings: List[str] = []
    as_of = stocks[0].as_of if stocks else ""
    stale = None
    if as_of:
        try:
            d = dt.date.fromisoformat(as_of)
            stale = (dt.date.today() - d).days
            limit = int(cfg.get("universe.auto_update_days", 30))
            if stale > limit:
                warnings.append(
                    f"القائمة قديمة ({stale} يوم > {limit}) — شغّل: python -m egx33bot.cli universe update"
                )
        except Exception:
            warnings.append("تاريخ تحديث القائمة غير قابل للقراءة")
    else:
        warnings.append("لا يوجد تاريخ تحديث في ملف القائمة")
    if not stocks:
        warnings.append("قائمة الأسهم فارغة — شغّل: python -m egx33bot.cli universe update")

    info = UniverseInfo(
        index=cfg.get("universe.index", "EGX_SHARIAH"),
        index_name_ar=cfg.get("universe.index_name_ar", "مؤشر الشريعة EGX33"),
        source_url=cfg.get("universe.source_url", ""),
        as_of=as_of,
        source=stocks[0].source if stocks else "",
        count=len(stocks),
        stale_days=stale,
        warnings=warnings,
    )
    return stocks, info


def update_universe(cfg, logger=None, official: Optional[EgxOfficial] = None) -> Dict[str, Any]:
    """يجلب قائمة EGX33 الرسمية ويحفظها محليًا مع تسجيل الفروق."""
    official = official or EgxOfficial(cache_dir=cfg.path_for("universe_cache"))
    rows = official.constituents(cfg.get("universe.index", "EGX_SHARIAH"))
    if not rows:
        msg = f"تعذّر جلب القائمة الرسمية: {official.last_error}"
        if logger:
            logger.error(msg)
        return {"ok": False, "error": msg, "added": [], "removed": [], "count": 0}

    as_of = dt.date.today().isoformat()
    source = f"EGX official API ({official.last_source})"
    stocks = [
        Stock(
            ticker=r["ticker"].upper(),
            isin=r.get("isin") or "",
            name_ar=r.get("name_ar") or "",
            name_en=r.get("name_en") or "",
            sector_ar=r.get("sector_ar") or "",
            listed_shares=r.get("listed_shares"),
            par_value=r.get("par_value"),
            last_close=r.get("last_close"),
            last_trade_date=r.get("last_trade_date") or "",
            shariah=r.get("shariah") or "Y",
            as_of=as_of,
            source=source,
        )
        for r in rows
        if r.get("ticker")
    ]
    # الأمانة: نقبل فقط الأسهم التي تحمل علامة الشريعة في المصدر الرسمي
    sharia_flagged = [s for s in stocks if str(s.shariah).upper() == "Y"]
    if sharia_flagged:
        stocks = sharia_flagged

    old = {s.ticker for s in read_universe_csv(_csv_path(cfg))}
    new = {s.ticker for s in stocks}
    added = sorted(new - old)
    removed = sorted(old - new)
    write_universe_csv(_csv_path(cfg), stocks, as_of, source)

    if logger:
        logger.info(
            "تم تحديث قائمة %s: %d سهم (مضاف %d، محذوف %d) – %s",
            cfg.get("universe.index", "EGX_SHARIAH"), len(stocks), len(added), len(removed), source,
        )
    return {
        "ok": True,
        "as_of": as_of,
        "source": source,
        "count": len(stocks),
        "added": added,
        "removed": removed,
        "stocks": stocks,
    }


def diff_summary(result: Dict[str, Any]) -> str:
    if not result.get("ok"):
        return f"فشل: {result.get('error')}"
    return (
        f"{result.get('count')} سهم — مضاف: {', '.join(result.get('added') or []) or 'لا شيء'} "
        f"— محذوف: {', '.join(result.get('removed') or []) or 'لا شيء'}"
    )
