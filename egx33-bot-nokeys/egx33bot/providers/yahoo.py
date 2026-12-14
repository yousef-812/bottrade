"""مصدر البيانات التاريخي: Yahoo Finance (-adjust=False).

توضيح التأخير (مهم):
  * شموع EGX على Yahoo تُنشر بعد إغلاق الجلسة بيوم واحد أحيانًا، وقد تتأخر
    عن اليوم الحالي. البوت يفحص «حداثة» آخر شمعة ويعلنها في التقرير.
  * لا يوجد اشتراك مدفوع هنا — بيانات مجانية/متأخرة. لو اشتريت API مرخص
    (مثل حصة أو FMS) غيّر `provider` في الإعدادات وسيعمل نفس الكود عليه.
"""

from __future__ import annotations

import json
import ssl
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


class YahooHistory:
    name = "yahoo"
    HOSTS = ("query1.finance.yahoo.com", "query2.finance.yahoo.com")

    def __init__(self, timeout: int = 30, retries: int = 4, backoff: float = 2.0):
        self.timeout = timeout
        self.retries = retries
        self.backoff = backoff
        self.ctx = ssl.create_default_context()
        self.ctx.check_hostname = False
        self.ctx.verify_mode = ssl.CERT_NONE
        self.last_error: Optional[str] = None

    # ------------------------------------------------------------------ #
    def _get_json(self, url_template: str) -> Any:
        last: Optional[Exception] = None
        attempt = 0
        for host in self.HOSTS:
            url = url_template.format(host=host)
            for _ in range(self.retries):
                try:
                    req = urllib.request.Request(
                        url,
                        headers={
                            "User-Agent": UA,
                            "Accept": "application/json,text/plain,*/*",
                            "Accept-Language": "en-US,en;q=0.9",
                            "Connection": "close",
                        },
                    )
                    with urllib.request.urlopen(req, timeout=self.timeout, context=self.ctx) as resp:
                        return json.loads(resp.read().decode("utf-8", "replace"))
                except urllib.error.HTTPError as exc:
                    last = exc
                    if exc.code == 404:
                        break  # الرمز غير موجود — لا فائدة من الإعادة
                except Exception as exc:  # شبكة/timeout/حظر مؤقت
                    last = exc
                attempt += 1
                time.sleep(min(8.0, self.backoff ** min(attempt, 3)) + (attempt % 3) * 0.4)
        self.last_error = f"{type(last).__name__}: {last}"
        raise last if last else RuntimeError("unknown fetch error")

    def _chart(self, symbol: str, rng: str, interval: str) -> Optional[Dict[str, Any]]:
        sym = symbol if "." in symbol else f"{symbol}.CA"
        url_template = (
            "https://{host}/v8/finance/chart/" + sym
            + "?range=" + rng + "&interval=" + interval
            + "&includePrePost=false&events=div%2Csplit"
        )
        try:
            payload = self._get_json(url_template)
        except Exception:
            return None
        chart = (payload or {}).get("chart") or {}
        results = chart.get("result") or []
        if not results:
            return None
        return results[0]

    # ------------------------------------------------------------------ #
    def daily(self, symbol: str, rng: str = "5y") -> List[List[Any]]:
        """شموع يومية: [[date, open, high, low, close, volume], ...] تصاعدية."""
        res = self._chart(symbol, rng, "1d")
        if not res:
            return []
        ts = res.get("timestamp") or []
        q = ((res.get("indicators") or {}).get("quote") or [{}])[0]
        rows: List[List[Any]] = []
        for i, t in enumerate(ts):
            c = q.get("close", [None] * len(ts))[i]
            if c is None:
                continue
            o = q.get("open", [None] * len(ts))[i]
            h = q.get("high", [None] * len(ts))[i]
            l = q.get("low", [None] * len(ts))[i]
            v = q.get("volume", [None] * len(ts))[i]
            day = time.strftime("%Y-%m-%d", time.gmtime(t))
            rows.append([day, o, h, l, float(c), float(v or 0)])
        return rows

    def intraday(self, symbol: str, interval: str = "5m", rng: str = "1d") -> List[List[Any]]:
        """شموع لحظية: [[ts_iso, open, high, low, close, volume], ...]."""
        res = self._chart(symbol, rng, interval)
        if not res:
            return []
        ts = res.get("timestamp") or []
        q = ((res.get("indicators") or {}).get("quote") or [{}])[0]
        rows: List[List[Any]] = []
        for i, t in enumerate(ts):
            c = q.get("close", [None] * len(ts))[i]
            if c is None:
                continue
            stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t))
            rows.append([
                stamp,
                q.get("open", [None] * len(ts))[i],
                q.get("high", [None] * len(ts))[i],
                q.get("low", [None] * len(ts))[i],
                float(c),
                float(q.get("volume", [None] * len(ts))[i] or 0),
            ])
        return rows

    def quote(self, symbol: str) -> Optional[Dict[str, Any]]:
        res = self._chart(symbol, "5d", "1d")
        if not res:
            return None
        meta = res.get("meta") or {}
        q = ((res.get("indicators") or {}).get("quote") or [{}])[0]
        closes = [c for c in (q.get("close") or []) if c is not None]
        if not closes:
            return None
        ts = res.get("timestamp") or []
        return {
            "symbol": symbol,
            "price": float(meta.get("regularMarketPrice") or closes[-1]),
            "previous_close": float(meta.get("chartPreviousClose") or closes[0]),
            "currency": meta.get("currency"),
            "last_bar_ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts[-1])) if ts else None,
            "exchange_tz": meta.get("exchangeTimezoneName"),
            "source": self.name,
        }

    def quotes(self, symbols: List[str]) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        for s in symbols:
            try:
                q = self.quote(s)
                if q:
                    out[s] = q
            except Exception:
                continue
            time.sleep(0.2)
        return out
