"""مزود بديل: stockanalysis.com — يغطي الأسهم غير المتوفرة على Yahoo (مثل GOUR).

المصدر: https://stockanalysis.com/quote/egx/{SYMBOL}/history/
ملاحظة: البيانات هنا أقل عمقًا (~6 أشهر) وبها تأخير، وتُستخدم كـfallback فقط
مع تسجيل المصدر في قاعدة البيانات (`source` column) حتى يبقىappen واضحًا.
"""

from __future__ import annotations

import json
import re
import ssl
import time
import urllib.request
from typing import Any, Dict, List, Optional

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
BASE = "https://stockanalysis.com/quote/egx/{sym}/history/"

_JS_KEY_RE = re.compile(r"([{,]\s*)([A-Za-z_$][\w$]*)\s*:")
_JS_LEAD_DOT_RE = re.compile(r"([:\[,]\s*)(-?)\.(\d)")


def _js_literal_to_json(raw: str) -> str:
    out = _JS_KEY_RE.sub(r'\1"\2":', raw)
    out = _JS_LEAD_DOT_RE.sub(r"\1\g<2>0.\3", out)
    return out


def _balanced(text: str, start: int) -> Optional[str]:
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    return None


def extract_js_array(html: str, key: str) -> List[Dict[str, Any]]:
    idx = html.find(key)
    if idx < 0:
        return []
    start = html.find("[", idx)
    if start < 0:
        return []
    block = _balanced(html, start)
    if not block:
        return []
    try:
        return json.loads(_js_literal_to_json(block))
    except json.JSONDecodeError:
        rows: List[Dict[str, Any]] = []
        for chunk in re.split(r"\},\s*\{", block[1:-1]):
            chunk = chunk.strip().strip("{}")
            if not chunk:
                continue
            try:
                rows.append(json.loads("{" + _js_literal_to_json(chunk) + "}"))
            except json.JSONDecodeError:
                continue
        return rows


class StockAnalysis:
    name = "stockanalysis"

    def __init__(self, timeout: int = 30, retries: int = 2):
        self.timeout = timeout
        self.retries = retries
        self.ctx = ssl.create_default_context()
        self.ctx.check_hostname = False
        self.ctx.verify_mode = ssl.CERT_NONE
        self.last_error: Optional[str] = None

    def _get(self, url: str) -> Optional[str]:
        last: Optional[Exception] = None
        for attempt in range(self.retries):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html"})
                with urllib.request.urlopen(req, timeout=self.timeout, context=self.ctx) as resp:
                    return resp.read().decode("utf-8", "replace")
            except Exception as exc:
                last = exc
                time.sleep(1.5 ** attempt)
        self.last_error = f"{type(last).__name__}: {last}" if last else "unknown"
        return None

    def daily(self, symbol: str) -> List[List[Any]]:
        html = self._get(BASE.format(sym=symbol))
        if not html:
            return []
        raw = extract_js_array(html, "data:[{t:")
        rows: List[List[Any]] = []
        for r in raw:
            try:
                ts = r.get("t")
                if isinstance(ts, (int, float)):
                    day = time.strftime("%Y-%m-%d", time.gmtime(ts))
                else:
                    day = str(ts)[:10]
                close = r.get("c")
                if close is None:
                    continue
                rows.append([day, r.get("o"), r.get("h"), r.get("l"), float(close), float(r.get("v") or 0)])
            except Exception:
                continue
        rows.sort(key=lambda x: x[0])
        return rows
