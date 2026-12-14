"""البيانات الرسمية من موقع البورصة المصرية (beta.egx.com.eg).

المصدر الرسمي المعتمد لقائمة مؤشر الشريعة EGX33:
  https://www.egx.com.eg/ar/currentindexconstituntes.aspx?type=22&nav=22
  https://beta.egx.com.eg/ar/market/indices/constituents?index=EGX_SHARIAH

الـAPI الداخلي:
  GET https://beta.egx.com.eg/api/bff/egx/index-constituents?indexName=EGX_SHARIAH
  GET https://beta.egx.com.eg/api/bff/egx/market-status
  GET https://beta.egx.com.eg/api/bff/egx/index-since-inception?indexName=EGX_SHARIAH

ملاحظة: الـAPI محمي بـWAF؛ المترجم هنا يحاول:
  1) طلب HTTP مباشر (قد ينجح من شبكة المستخدم)؛
  2) متصفح بلا واجهة (Playwright) لو مثبّت؛
  3) لقطة مخزّنة محليًا (data/universe/*.json) كملاذ أخير.
"""

from __future__ import annotations

import json
import ssl
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
BASE = "https://beta.egx.com.eg"
PAGE = f"{BASE}/ar/market/indices/constituents?index=EGX_SHARIAH"


class EgxOfficial:
    name = "egx_official"

    def __init__(self, cache_dir: Path | str = "data/universe", timeout: int = 40):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.timeout = timeout
        self.ctx = ssl.create_default_context()
        self.ctx.check_hostname = False
        self.ctx.verify_mode = ssl.CERT_NONE
        self.last_source: Optional[str] = None
        self.last_error: Optional[str] = None

    # ------------------------------------------------------------------ #
    def _http_json(self, path: str) -> Optional[Dict[str, Any]]:
        url = f"{BASE}/api/bff/egx/{path}"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": UA,
                "Accept": "application/json, text/plain, */*",
                "Referer": PAGE,
                "Sec-Fetch-Dest": "empty",
                "Sec-Fetch-Mode": "cors",
                "Sec-Fetch-Site": "same-origin",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self.ctx) as resp:
                return json.loads(resp.read().decode("utf-8", "replace"))
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            return None

    def _browser_json(self, path: str, key: str) -> Optional[Dict[str, Any]]:
        """يعمل عبر متصفح بلا واجهة (يلغي حماية WAF)."""
        try:
            from playwright.sync_api import sync_playwright  # type: ignore
        except Exception:
            return None
        exe = None
        for candidate in ("/usr/local/bin/chromium", "/usr/bin/chromium",
                          "/usr/bin/chromium-browser", "/usr/bin/google-chrome"):
            if Path(candidate).exists():
                exe = candidate
                break
        captured: Dict[str, Any] = {}
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(
                    executable_path=exe,
                    args=["--no-sandbox", "--disable-dev-shm-usage"],
                )
                ctx = browser.new_context(user_agent=UA, viewport={"width": 1440, "height": 1000})
                page = ctx.new_page()

                def on_response(resp):
                    if "/api/bff/egx/" in resp.url:
                        name = resp.url.split("/api/bff/egx/")[1].split("?")[0]
                        try:
                            captured.setdefault(name, resp.json())
                        except Exception:
                            pass

                page.on("response", on_response)
                page.goto(PAGE, wait_until="networkidle", timeout=90000)
                page.wait_for_timeout(4000)
                browser.close()
        except Exception as exc:
            self.last_error = f"playwright: {type(exc).__name__}: {exc}"
            return None
        if key in captured:
            return captured[key]
        return None

    def _fetch(self, path: str, key: str) -> Optional[Dict[str, Any]]:
        payload = self._http_json(path)
        if payload:
            self.last_source = "egx_api"
            return payload
        payload = self._browser_json(path, key)
        if payload:
            self.last_source = "egx_browser"
            try:
                (self.cache_dir / f"{key}.json").write_text(
                    json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8"
                )
            except Exception:
                pass
            return payload
        cached = self.cache_dir / f"{key}.json"
        if cached.exists():
            try:
                self.last_source = "cached"
                return json.loads(cached.read_text(encoding="utf-8"))
            except Exception:
                return None
        return None

    # ------------------------------------------------------------------ #
    def constituents(self, index: str = "EGX_SHARIAH") -> List[Dict[str, Any]]:
        payload = self._fetch(f"index-constituents?indexName={index}", "index-constituents")
        if not payload:
            return []
        data = payload.get("data") or []
        out: List[Dict[str, Any]] = []
        for row in data:
            # مفاتيح البورصة غير موحّدة الكتابة (namE_A / sectoR_A / lasT_CP ...)
            n = {str(k).lower(): v for k, v in row.items()}
            out.append(
                {
                    "isin": n.get("isin"),
                    "ticker": (n.get("reuters") or "").replace(".CA", ""),
                    "name_ar": n.get("name_a") or n.get("name_ar") or "",
                    "name_en": n.get("name") or "",
                    "sector_ar": n.get("sector_a") or n.get("sector") or "",
                    "listed_shares": n.get("listed_shares"),
                    "par_value": n.get("par_value"),
                    "market_cap": n.get("market_cap"),
                    "last_close": n.get("last_cp"),
                    "last_value": n.get("last_val"),
                    "last_volume": n.get("last_vol"),
                    "last_trade_date": (n.get("last_trade_date") or "")[:10],
                    "pe": n.get("pe"),
                    "shariah": n.get("shariah"),
                    "free_float": n.get("cwpc"),
                }
            )
        return out

    def market_status(self) -> Optional[Dict[str, Any]]:
        payload = self._fetch("market-status", "market-status")
        if not payload:
            return None
        data = payload.get("data") or {}
        return {
            "status": data.get("status"),
            "status_ar": data.get("statusAr") or data.get("status_ar"),
            "status_date": data.get("statusDate") or data.get("status_date"),
        }

    def index_history(self, index: str = "EGX_SHARIAH") -> List[Dict[str, Any]]:
        payload = self._fetch(f"index-since-inception?indexName={index}", "index-since-inception")
        if not payload:
            return []
        rows = []
        for r in payload.get("data") or []:
            rows.append(
                {
                    "date": (r.get("indexDay") or "")[:10],
                    "close": r.get("indexClose"),
                    "open": r.get("indexOpen"),
                    "high": r.get("high"),
                    "low": r.get("low"),
                    "change_pct": r.get("changePer"),
                }
            )
        rows = [r for r in rows if r["date"] and r["close"] is not None]
        rows.sort(key=lambda r: r["date"])
        return rows
