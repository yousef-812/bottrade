"""بث الأسعار اللحظي لكل أسهم البورصة المصرية عبر اتصال Younit المفتوح.

- اتصال Lightstreamer واحد (WebSocket) مع عدة اشتراكات MERGE متعددة العناصر.
- كل سهم ليه سطر سعر متحدّث في الكاش، وأي عميل (SSE/Android) بياخر نسخة فورية.
- لا يتم هنا أي عملية شراء أو بيع — القراءة فقط.
"""

from __future__ import annotations

import os
import queue
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

# الفئات اللي تمثل أسهم حقيقية (مش سندات/حقوق/عقود آجلة).
STOCK_CLASSES = {"LocalSecurity_IN", "LocalSecurity_OUT", "OTC"}

_LS_FIELDS = [
    "key", "m_SymbolID", "m_ShortName", "m_StockName", "m_LastUpdated",
    "m_LastTradePrice", "m_LastTradeVolume", "m_OpenPrice", "m_ClosePrice",
    "m_DailyHighPrice", "m_DailyLowPrice", "m_ReferencePrice",
    "m_BidPrice", "m_BidVol", "m_AskPrice", "m_AskVol",
    "m_TradedVolume", "m_TradedValue", "m_TradesCount",
    "m_Change", "m_PercentChange", "m_SymbolStatusUI",
]


def _num(value: Any) -> Optional[float]:
    try:
        if value is None or value == "":
            return None
        return float(str(value).replace(",", ""))
    except Exception:
        return None


class _ChunkListener:
    """مستمع Lightstreamer بيحوّل تحديث العنصر لصف سعر باسم السهم."""

    def __init__(self, manager: "PriceStream", names: Dict[str, str]):
        self.manager = manager
        self.names = names
        self.count = 0

    def onItemUpdate(self, update: Any) -> None:  # noqa: N802
        try:
            item = str(update.getItemName() or "")
            symbol = self.names.get(item)
            if not symbol:
                return
            raw = {field: update.getValue(field) for field in _LS_FIELDS}
            self.count += 1
            self.manager._apply(symbol, raw)
        except Exception:
            # أي خطأ في مستمع LS يجب ما يوقفش باقي التحديثات.
            pass

    def onSubscription(self) -> None:  # noqa: N802
        pass

    def onUnsubscription(self) -> None:  # noqa: N802
        pass

    def onSubscriptionError(self, code: int, message: str) -> None:  # noqa: N802
        self.manager._note_error(f"subscription [{code}] {str(message)[:120]}")

    def onListenStart(self) -> None:  # noqa: N802
        pass

    def onListenEnd(self) -> None:  # noqa: N802
        pass


class PriceStream:
    """مدير بث الأسعار — محصور في القراءة فقط، بدون أي أوامر."""

    def __init__(self, logger=None, chunk_size: int = 100):
        self.logger = logger
        self.chunk_size = max(20, min(int(chunk_size), 150))
        self._lock = threading.RLock()
        self._prices: Dict[str, Dict[str, Any]] = {}
        self._item_to_symbol: Dict[str, str] = {}
        self._subscribers: Dict[int, queue.Queue] = {}
        self._sub_seq = 0
        self._client: Any = None
        self._streaming: Any = None
        self._ls_subs: List[Any] = []
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._connected = False
        self._last_error = ""
        self._last_update_at: Optional[float] = None
        self._updates = 0
        self._universe_loaded = False
        self._token_drop_at = 0.0
        self.recorder = None

    # ------------------------------------------------------------------ #
    def _log(self, msg: str, *args) -> None:
        if self.logger:
            try:
                self.logger.info(msg, *args)
            except Exception:
                pass

    def _note_error(self, msg: str) -> None:
        with self._lock:
            self._last_error = str(msg)[:300]
        self._log("price stream error: %s", msg)

    def _drop_stale_token(self) -> None:
        """توكن مبطل (البوابة بترد HTML بدل 401 بعد دخول من جهاز تاني): نمسح
        التوكن المحفوظ مرة كل دقيقة بالكتير، عشان الـClient الجديد في إعادة
        الاتصال الجاية يسجّل دخول جديد بدل ما يفضل يعيد بنفس التوكن الميت."""
        msg = (self._last_error or "").lower()
        if ("html page" not in msg) and ("request rejected" not in msg) \
                and ("support id" not in msg):
            return
        now = time.time()
        if now - self._token_drop_at < 60:
            return
        self._token_drop_at = now
        try:
            from . import younit_session
            d = younit_session._read()
            d.pop("token", None)
            younit_session._write(d)
            self._log("cached younit token dropped after HTML reply; next reconnect logs in fresh")
        except Exception:
            pass

    # ------------------------------------------------------------------ #
    def _make_client(self):
        from . import younit_session
        younit_session.install()
        from younit import Client
        trading_id = (os.environ.get("YOUNIT_TRADING_ID")
                      or os.environ.get("TRADING_ID") or "")
        api_key = (os.environ.get("YOUNIT_API_KEY")
                   or os.environ.get("API_KEY") or "")
        if not trading_id or not api_key:
            raise RuntimeError("بيانات Younit ناقصة — البث اللحظي متوقف")
        return Client(trading_id=trading_id, api_key=api_key,
                      timeout_seconds=20, lazy_symbols=True)

    def _load_universe(self) -> int:
        """قائمة كل الأسهم (مش EGX33 بس) + تجهيز عناصر البث."""
        if self._universe_loaded:
            return len(self._item_to_symbol)
        rows = self._client.list_stocks(market_id=1) or []
        items: Dict[str, str] = {}
        with self._lock:
            for s in rows:
                cls = str(getattr(s, "security_class_name", "") or "")
                symbol = str(getattr(s, "symbol", "") or "").strip().upper()
                sid = getattr(s, "stock_id", None)
                if (not symbol or sid is None or cls not in STOCK_CLASSES
                        or len(symbol) < 2 or not symbol.replace(".", "").isalnum()):
                    continue
                item = f"sy{sid}"
                items[item] = symbol
                price = _num(getattr(s, "last", None))
                self._prices[symbol] = {
                    "symbol": symbol,
                    "name": str(getattr(s, "name", "") or getattr(s, "short_name", "") or ""),
                    "item": item,
                    "last": price,
                    "bid": None, "ask": None, "change_pct": None,
                    "volume": None, "updated": None,
                }
            self._item_to_symbol = items
            self._universe_loaded = True
        return len(items)

    # ------------------------------------------------------------------ #
    def _apply(self, symbol: str, raw: Dict[str, Any]) -> None:
        now = time.time()
        row = {
            "last": _num(raw.get("m_LastTradePrice")),
            "bid": _num(raw.get("m_BidPrice")),
            "ask": _num(raw.get("m_AskPrice")),
            "change_pct": _num(raw.get("m_PercentChange")),
            "change": _num(raw.get("m_Change")),
            "volume": _num(raw.get("m_TradedVolume") or raw.get("m_LastTradeVolume")),
            "value": _num(raw.get("m_TradedValue")),
            "open": _num(raw.get("m_OpenPrice")),
            "close": _num(raw.get("m_ClosePrice")),
            "ref": _num(raw.get("m_ReferencePrice")),
            "high": _num(raw.get("m_DailyHighPrice")),
            "low": _num(raw.get("m_DailyLowPrice")),
            "updated": now,
        }
        with self._lock:
            current = self._prices.setdefault(symbol, {"symbol": symbol})
            # MERGE: الحقول اللي ما اتبعتش في التحديث لازم تفضل من القديم.
            for k, v in row.items():
                if v is not None:
                    current[k] = v
            name = str(raw.get("m_ShortName") or raw.get("m_StockName") or "").strip()
            if name and not current.get("name"):
                current["name"] = name
            # when the feed gives no percent change, derive it from last vs reference
            if current.get("change_pct") is None:
                lp, rp = current.get("last"), current.get("ref")
                if lp and rp and float(lp) > 0 and float(rp) > 0:
                    current["change_pct"] = round((float(lp) / float(rp) - 1.0) * 100.0, 2)
            self._updates += 1
            self._last_update_at = now
            subscribers = list(self._subscribers.values())
            event = {"symbol": symbol, **current}
            _lp, _cv = current.get("last"), current.get("volume")
        if self.recorder is not None:
            try:
                self.recorder.on_tick(symbol, _lp, _cv, now)
            except Exception:
                pass
        for q in subscribers:
            try:
                q.put_nowait(event)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(event)
                except Exception:
                    pass

    # ------------------------------------------------------------------ #
    def _connect_once(self) -> None:
        from younit.streaming.parsers import SYMBOL_FIELDS
        try:
            from lightstreamer.client import Subscription as LSSubscription
        except ImportError as exc:
            raise RuntimeError("lightstreamer-client-lib غير مثبّت — البث متوقف") from exc

        self._client = self._make_client()
        count = self._load_universe()
        if not count:
            raise RuntimeError("قائمة الأسهم فاضية — البث متوقف")

        streaming = self._client.streaming
        streaming.connect()
        self._streaming = streaming

        with self._lock:
            all_items = list(self._item_to_symbol.keys())
        chunks = [all_items[i:i + self.chunk_size]
                  for i in range(0, len(all_items), self.chunk_size)]
        for chunk in chunks:
            names = {item: self._item_to_symbol[item] for item in chunk}
            ls = LSSubscription("MERGE", chunk, SYMBOL_FIELDS)
            ls.setDataAdapter("PROXY_MarketBeat")
            ls.setRequestedSnapshot("yes")
            ls.addListener(_ChunkListener(self, names))
            streaming._ls_client.subscribe(ls)  # اتصال واحد، اشتراكات متعددة العناصر
            self._ls_subs.append(ls)
        with self._lock:
            self._connected = True
            self._last_error = ""
        self._log("price stream connected: %d stocks / %d subscriptions",
                  count, len(chunks))

    def _disconnect(self) -> None:
        for ls in self._ls_subs:
            try:
                if self._streaming is not None:
                    self._streaming._ls_client.unsubscribe(ls)
            except Exception:
                pass
        self._ls_subs = []
        try:
            if self._streaming is not None:
                self._streaming.disconnect()
        except Exception:
            pass
        self._streaming = None
        self._client = None
        with self._lock:
            self._connected = False

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                if self._connected and self._streaming is not None \
                        and self._streaming.is_connected():
                    time.sleep(5)
                    continue
                self._disconnect()
                self._connect_once()
                self._fails = 0
            except Exception as exc:
                self._note_error(f"{type(exc).__name__}: {exc}")
                self._drop_stale_token()
                self._disconnect()
                self._fails = getattr(self, "_fails", 0) + 1
                msg = str(exc).lower()
                if "429" in msg or "rate" in msg or "too many" in msg:
                    wait = (60, 120, 300)[min(self._fails - 1, 2)]  # 1 / 2 / 5 min
                else:
                    # بدون هذا الـbackoff كان البث يعيد تسجيل الدخول كل 15 ثانية
                    # لما الوسيط يرفض (WAF/JSON فاضي) فيطوّل الحظر. 1/2/4/8/15 دقيقة.
                    wait = min(900, 60 * (2 ** min(self._fails - 1, 4)))
                self._stop.wait(wait)
                continue
            self._stop.wait(15)

    # ------------------------------------------------------------------ #
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name="egx33-price-stream")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._disconnect()

    # ------------------------------------------------------------------ #
    def snapshot(self, limit: int = 600, search: str = "") -> Dict[str, Any]:
        q = str(search or "").strip().upper()
        with self._lock:
            rows = [dict(v) for v in self._prices.values()]
            connected = self._connected and bool(self._streaming and self._streaming.is_connected())
            total = len(rows)
            updates = self._updates
            last_at = self._last_update_at
            error = self._last_error
        if q:
            rows = [r for r in rows if q in str(r.get("symbol") or "").upper()
                    or q in str(r.get("name") or "").upper()]
        rows.sort(key=lambda r: str(r.get("symbol") or ""))
        return {
            "ok": True,
            "source": "younit-lightstream",
            "connected": connected,
            "count": len(rows[:max(1, min(int(limit), 600))]),
            "total": total,
            "updates": updates,
            "last_update_at": last_at,
            "error": error or None,
            "stocks": rows[:max(1, min(int(limit), 600))],
        }

    def subscribe(self) -> Tuple[int, queue.Queue]:
        with self._lock:
            self._sub_seq += 1
            sid = self._sub_seq
            q = queue.Queue(maxsize=500)
            self._subscribers[sid] = q
            snapshot = [dict(v) for v in self._prices.values()]
        for row in snapshot:
            try:
                q.put_nowait({"symbol": row.get("symbol"), **row, "snapshot": True})
            except queue.Full:
                break
        return sid, q

    def unsubscribe(self, sid: int) -> None:
        with self._lock:
            self._subscribers.pop(int(sid), None)
