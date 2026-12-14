"""لقطة السوق من TradingView scanner (أسعار لحظية/مؤجلة أثناء الجلسة).

الـscanner يعطي أسعار آخر تحديث من مصدر TradingView للبورصة المصرية.
التأخير الفعلي أثناء الجلسة يختلف حسب البورصة (عادة 10–20 دقيقة) — الروبوت
يعرض دائماً «وقت آخر تحديث» حتى لا يظن المستخدم أنه سعر لحظي مضمون.
"""

from __future__ import annotations

import json
import ssl
import time
import urllib.request
from typing import Any, Dict, List, Optional

SCANNER = "https://scanner.tradingview.com/egypt/scan"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

DEFAULT_COLUMNS = [
    "name", "description", "close", "change", "volume", "average_volume_10d_calc",
    "market_cap_basic", "price_earnings_ttm", "price_book_ratio", "RSI", "SMA20",
    "SMA50", "SMA200", "ATR", "Volatility.D", "relative_volume_10d_calc",
    "high", "low", "open", "Recommend.All",
]


class TradingView:
    name = "tradingview"

    def __init__(self, timeout: int = 25, retries: int = 2):
        self.timeout = timeout
        self.retries = retries
        self.ctx = ssl.create_default_context()
        self.ctx.check_hostname = False
        self.ctx.verify_mode = ssl.CERT_NONE
        self.last_error: Optional[str] = None

    def _post(self, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        data = json.dumps(payload).encode("utf-8")
        last: Optional[Exception] = None
        for attempt in range(self.retries):
            try:
                req = urllib.request.Request(
                    SCANNER,
                    data=data,
                    headers={
                        "User-Agent": UA,
                        "Content-Type": "application/json",
                        "Origin": "https://www.tradingview.com",
                        "Referer": "https://www.tradingview.com/",
                    },
                )
                with urllib.request.urlopen(req, timeout=self.timeout, context=self.ctx) as resp:
                    return json.loads(resp.read().decode("utf-8", "replace"))
            except Exception as exc:
                last = exc
                time.sleep(1.5 ** attempt)
        self.last_error = f"{type(last).__name__}: {last}" if last else "unknown"
        return None

    def scan(
        self,
        symbols: Optional[List[str]] = None,
        columns: Optional[List[str]] = None,
        limit: int = 400,
    ) -> Dict[str, Dict[str, Any]]:
        cols = columns or DEFAULT_COLUMNS
        payload: Dict[str, Any] = {
            "columns": cols,
            "range": [0, limit],
            "options": {"lang": "en"},
        }
        if symbols:
            payload["symbols"] = {"tickers": [f"EGX:{s}" for s in symbols], "query": {"types": []}}
        else:
            payload["filter"] = [{"left": "type", "operation": "equal", "right": "stock"}]
        res = self._post(payload)
        if not res:
            return {}
        out: Dict[str, Dict[str, Any]] = {}
        for item in res.get("data", []):
            sym = (item.get("s") or "").replace("EGX:", "")
            row = dict(zip(cols, item.get("d") or []))
            row["symbol"] = sym
            out[sym] = row
        return out

    def indices(self) -> Dict[str, Dict[str, Any]]:
        cols = ["name", "close", "change", "change|1W", "change|1M", "change|3M", "change|YTD"]
        payload = {
            "columns": cols,
            "symbols": {
                "tickers": ["EGX:EGX30", "EGX:EGX70", "EGX:EGX100", "EGX:EGX30D"],
                "query": {"types": []},
            },
            "options": {"lang": "en"},
        }
        res = self._post(payload) or {}
        out: Dict[str, Dict[str, Any]] = {}
        for item in res.get("data", []):
            sym = (item.get("s") or "").replace("EGX:", "")
            row = dict(zip(cols, item.get("d") or []))
            row["symbol"] = sym
            out[sym] = row
        return out
