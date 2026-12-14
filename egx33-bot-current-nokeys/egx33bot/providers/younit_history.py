"""مصدر البيانات التاريخي من Younit API (EFG Hermes) — قراءة فقط.

بيستخدم نفس الـSDK الرسمي بتاع الوسيط، بس من غير أي أمر شراء/بيع:
  GET /api/charts/GetChartingHistoricalDataFeed

الشموع اليومية من الـ API بتكون متاحة لحد آخر جلسة منتهية (غالباً أمس).
دالة quote() بترجع آخر سعر متداول، لكن الـ SDK مبيعرض timestamp للسعر،
فمش بنضيفه كشمعة ناقصة في التحليل.
"""

from __future__ import annotations

import os
import re
import time
from datetime import timedelta
from typing import Any, Dict, List, Optional

from ..clock import now_cairo


class YounitHistoryError(RuntimeError):
    pass


class YounitHistory:
    name = "younit"

    def __init__(self, trading_id: str = "", api_key: str = "", timeout: float = 25.0):
        self.trading_id = (trading_id or os.environ.get("YOUNIT_TRADING_ID")
                           or os.environ.get("TRADING_ID") or "")
        self.api_key = (api_key or os.environ.get("YOUNIT_API_KEY")
                        or os.environ.get("API_KEY") or "")
        self.timeout = timeout
        self.last_error: Optional[str] = None
        self._client = None

    # ------------------------------------------------------------------ #
    @property
    def configured(self) -> bool:
        return bool(self.trading_id and self.api_key)

    def sdk_available(self) -> bool:
        try:
            import younit  # noqa: F401
            return True
        except Exception:
            return False

    def _get_client(self):
        if self._client is not None:
            return self._client
        if not self.configured:
            raise YounitHistoryError(
                "بيانات Younit ناقصة: حط YOUNIT_TRADING_ID و YOUNIT_API_KEY في الملف البيئي."
            )
        try:
            from younit import Client
        except Exception:
            raise YounitHistoryError(
                "الـSDK الرسمي مش مثبّت. ثبّته بـ: pip install younit-sdk"
            )
        self._client = Client(
            trading_id=self.trading_id,
            api_key=self.api_key,
            timeout_seconds=self.timeout,
        )
        return self._client

    # ------------------------------------------------------------------ #
    @staticmethod
    def _range_to_years(rng: str) -> int:
        match = re.search(r"(\d+)", str(rng or ""))
        return int(match.group(1)) if match else 5

    def daily(self, symbol: str, rng: str = "5y") -> List[List[Any]]:
        """شموع يومية: [[date, open, high, low, close, volume], ...] تصاعدية."""
        years = self._range_to_years(rng)
        end = now_cairo().date()
        start = end - timedelta(days=years * 365)
        candles = None
        for attempt in range(3):
            try:
                candles = self._get_client().historical_prices(
                    symbol.upper(),
                    period="Day",
                    date_from=start.isoformat(),
                    date_to=end.isoformat(),
                )
                break
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                kind = type(exc).__name__
                transient = (
                    "429" in str(exc)
                    or "Expecting value" in str(exc)
                    or kind in {"RateLimited", "AuthError", "APIError", "JSONDecodeError"}
                )
                if transient and attempt < 2:
                    time.sleep(2.0 * (attempt + 1))
                    continue
                return []
        if candles is None:
            return []

        rows: List[List[Any]] = []
        for candle in candles or []:
            if candle.timestamp is None or candle.close is None:
                continue
            rows.append([
                candle.timestamp.strftime("%Y-%m-%d"),
                candle.open,
                candle.high,
                candle.low,
                candle.close,
                candle.volume,
            ])
        if not rows:
            self.last_error = "no candles returned from Younit"
        return rows

    def quote(self, symbol: str) -> Optional[Dict[str, Any]]:
        """آخر سعر متداول (قراءة فقط). مفيش timestamp في نموذج Quote."""
        try:
            q = self._get_client().quote(symbol.upper())
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            return None
        return {
            "symbol": symbol.upper(),
            "last": getattr(q, "last", None),
            "min_price": getattr(q, "min_price", None),   # حد السعر الأدنى للأمر
            "max_price": getattr(q, "max_price", None),   # حد السعر الأعلى للأمر
            "intraday": getattr(q, "is_intraday", None),  # T+0 مش معناها سعر لحظي
            "tplus1": getattr(q, "is_tplus1", None),
            "source": self.name,
        }
