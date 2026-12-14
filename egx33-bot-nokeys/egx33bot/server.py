"""خادم محلي يقدّم واجهة الروبوت + واجهة الأندرويد (API + ملفات الويب)."""

from __future__ import annotations

import json
import mimetypes
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import parse_qs, urlparse

from .alerts.formatter import DISCLAIMER
from .analysis.engine import analyze
from .approvals import ApprovalDesk
from .clock import now_cairo
from .learning.online import OnlineLearner
from .report import signal_stats
from .runner import Bot
from .session import SessionGuard
from .store import Store
from .universe import load_universe


class Api:
    """منطق الـAPI منفصل عن طبقة HTTP لسهولة الاختبار."""

    def __init__(self, bot: Bot, cfg):
        self.bot = bot
        self.cfg = cfg
        self.guard = SessionGuard(cfg.data)
        self.desk = ApprovalDesk(bot.store, bot.logger, float(cfg.get("approval.auto_expire_hours", 8)))
        self.learner = bot.learner

    # ------------------------------------------------------------------ #
    def status(self) -> Dict[str, Any]:
        now = now_cairo()
        state = self.guard.state(now)
        stocks, info = load_universe(self.cfg)
        fresh = {}
        for st in stocks:
            last = self.bot.store.last_daily_date(st.ticker)
            fresh[st.ticker] = last
        dates = [d for d in fresh.values() if d]
        return {
            "app": "محترف تداول EGX33 - الشريعة",
            "version": self.cfg.get("meta.version", "1.0.0"),
            "now_cairo": now.strftime("%Y-%m-%d %H:%M:%S"),
            "weekday": now.strftime("%A"),
            "market_state": state,
            "market_state_ar": self.guard.state_ar(now),
            "session_progress": round(self.guard.progress(now), 3),
            "universe": {
                "index": info.index,
                "index_name_ar": info.index_name_ar,
                "count": info.count,
                "as_of": info.as_of,
                "stale_days": info.stale_days,
                "source": info.source,
                "warnings": info.warnings,
            },
            "telegram": self.bot.telegram.status(),
            "data": {
                "latest_bar": max(dates) if dates else None,
                "oldest_bar": min(dates) if dates else None,
                "per_ticker": fresh,
            },
            "counts": self.bot.store.stats(),
            "disclaimer": DISCLAIMER,
        }

    def signals(self, status: Optional[str] = None, limit: int = 100) -> Dict[str, Any]:
        rows = self.bot.store.signals(status=status, limit=limit)
        for r in rows:
            for key in ("resistances", "supports", "tools"):
                if isinstance(r.get(key), str):
                    try:
                        r[key] = json.loads(r[key])
                    except Exception:
                        pass
        return {"signals": rows}

    def approve(self, signal_id: int, by: str = "app") -> Dict[str, Any]:
        res = self.desk.approve(signal_id, by=by)
        if res.get("ok"):
            self.bot.broker.submit_order(res["signal"])
            self.bot.store.update_signal(signal_id, status="executed")
        return res

    def reject(self, signal_id: int, by: str = "app", note: str = "") -> Dict[str, Any]:
        return self.desk.reject(signal_id, by=by, note=note)

    def scan(self) -> Dict[str, Any]:
        state = self.guard.state()
        if state != "open" and not self.cfg.get("approval.allow_scan_anytime", False):
            return {"ok": False, "error": f"السوق {self.guard.state_ar()} — المسح متاح أثناء الجلسة فقط"}
        res = self.bot.scan()
        return {"ok": True, **res}

    def analyze_ticker(self, ticker: str) -> Dict[str, Any]:
        ticker = ticker.strip().upper()
        candles = self.bot.candles(ticker)
        if len(candles) < 60:
            return {"ok": False, "error": "بيانات غير كافية"}
        stocks, _ = load_universe(self.cfg)
        name = next((s.name_ar for s in stocks if s.ticker == ticker), ticker)
        a = analyze(candles, ticker=ticker, name_ar=name, cfg=self.cfg.data)
        return {"ok": True, "analysis": a.to_dict()}

    def universe(self) -> Dict[str, Any]:
        stocks, info = load_universe(self.cfg)
        return {
            "as_of": info.as_of,
            "source": info.source,
            "count": len(stocks),
            "stocks": [
                {"ticker": s.ticker, "name_ar": s.name_ar, "name_en": s.name_en,
                 "sector": s.sector_ar, "isin": s.isin,
                 "last_bar": self.bot.store.last_daily_date(s.ticker)}
                for s in stocks
            ],
        }

    def performance(self) -> Dict[str, Any]:
        stats = signal_stats(self.bot.store)
        return {
            "signals": stats,
            "learning": self.learner.report(),
            "session": self.guard.state_ar(),
        }


def local_ips() -> list[str]:
    """عناوين IP المحلية للجهاز — انسخ واحد منها في التطبيق."""
    ips: set[str] = set()
    try:
        import socket
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ips.add(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    try:
        import subprocess
        out = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=3).stdout
        for ip in out.split():
            if ip.count(".") == 3 and not ip.startswith("127."):
                ips.add(ip)
    except Exception:
        pass
    ips.add("127.0.0.1")
    return sorted(ips)


def make_handler(api: Api, web_dir: Path):
    class Handler(BaseHTTPRequestHandler):
        server_version = "EGX33Bot/1.0"

        def log_message(self, fmt, *args):  # quieter logs
            if api.bot.logger:
                api.bot.logger.debug("HTTP %s", fmt % args)

        # ---------------------------------------------------------------- #
        def _json(self, payload: Dict[str, Any], code: int = 200) -> None:
            body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
            self.end_headers()
            self.wfile.write(body)

        def _static(self, rel: str) -> None:
            path = (web_dir / rel).resolve()
            if not str(path).startswith(str(web_dir.resolve())) or not path.exists():
                self.send_error(404)
                return
            ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
            body = path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        # ---------------------------------------------------------------- #
        def do_OPTIONS(self):
            self._json({})

        def do_GET(self):
            parsed = urlparse(self.path)
            q = parse_qs(parsed.query)
            path = parsed.path
            try:
                if path == "/api/status":
                    return self._json(api.status())
                if path == "/api/signals":
                    return self._json(api.signals(status=(q.get("status") or [None])[0],
                                                  limit=int((q.get("limit") or [100])[0])))
                if path == "/api/universe":
                    return self._json(api.universe())
                if path == "/api/performance":
                    return self._json(api.performance())
                if path == "/api/analyze":
                    return self._json(api.analyze_ticker((q.get("ticker") or [""])[0]))
                if path == "/api/scan":
                    return self._json(api.scan())
                if path in ("/", "/index.html"):
                    return self._static("index.html")
                if path.startswith("/static/"):
                    return self._static(path[len("/static/"):])
                self.send_error(404)
            except Exception as exc:
                api.bot.store.log_error("api", f"{path}: {exc}")
                self._json({"ok": False, "error": str(exc)}, 500)

        def do_POST(self):
            parsed = urlparse(self.path)
            path = parsed.path
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8") or "{}")
            except Exception:
                payload = {}
            try:
                if path == "/api/approve":
                    sid = int(payload.get("id"))
                    return self._json(api.approve(sid, by=payload.get("by", "app")))
                if path == "/api/reject":
                    sid = int(payload.get("id"))
                    return self._json(api.reject(sid, by=payload.get("by", "app"),
                                                 note=payload.get("note", "")))
                if path == "/api/scan":
                    return self._json(api.scan())
                self.send_error(404)
            except Exception as exc:
                api.bot.store.log_error("api", f"POST {path}: {exc}")
                self._json({"ok": False, "error": str(exc)}, 500)

    return Handler


def serve(cfg, bot: Optional[Bot] = None, block: bool = True) -> ThreadingHTTPServer:
    bot = bot or Bot(cfg)
    bot.load_universe()
    api = Api(bot, cfg)
    web_dir = cfg.root / "web"
    host = cfg.get("approval.server_host", "0.0.0.0")
    port = int(cfg.get("approval.server_port", 8765))
    httpd = ThreadingHTTPServer((host, port), make_handler(api, web_dir))
    if bot.logger:
        bot.logger.info("الخادم يعمل على http://%s:%d", host, port)
        for ip in local_ips():
            bot.logger.info("  ➜ افتح في التليفون (نفس الشبكة): http://%s:%d", ip, port)
        bot.logger.info("  ➜ في التطبيق: الإعدادات ← العنوان: http://<IP-فوق>:%d", port)
    if block:
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            httpd.server_close()
    else:
        import threading
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
    return httpd
