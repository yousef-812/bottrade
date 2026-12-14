"""Reuse the Younit bearer token across restarts, and back off hard after HTTP 429.

The SDK keeps its token only in memory and logs in again on every start (and the price stream
logs in separately), which trips the broker's rate limit (HTTP 429) after each restart.
This patches IdentityProvider._fetch_token so that:
  * a still-valid token saved in state/younit_session.json is reused (no login request);
  * after a successful login the token is saved (file mode 600, on the private state volume);
  * after a 401 refresh the cache is dropped and a real login is made;
  * after an HTTP 429 further login attempts are skipped until a cooldown ends
    (10 min, doubling to 30 min on repeated 429s), instead of hammering the endpoint.
The API key/secret is never written to this file.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

_lock = threading.Lock()
_installed = False
MIN_LEFT = 600  # reuse a cached token only if it has >10 min left


def _path() -> Path:
    base = os.environ.get("EGX33_STATE_DIR", "") or str(Path(__file__).resolve().parent.parent / "state")
    return Path(base) / "younit_session.json"


def _read() -> dict:
    try:
        d = json.loads(_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _write(d: dict) -> None:
    p = _path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(d, fh)
        os.replace(tmp, p)
    except Exception:
        pass


def install() -> bool:
    global _installed
    if _installed:
        return True
    try:
        from younit import auth as A
    except Exception:
        return False
    cls = A.IdentityProvider
    orig_fetch = cls._fetch_token
    orig_401 = cls.handle_401

    def _fetch(self):
        with _lock:
            d = _read()
            now = time.time()
            if d.get("token") and d.get("expires_wall", 0) - now > MIN_LEFT and not getattr(self, "_force_login", False):
                self._token = A._TokenRecord(d["token"], int(d["expires_wall"] - now), d.get("type") or "Bearer")
                return
            self._force_login = False
            if d.get("cooldown_until", 0) > now:
                raise A.AuthError("Token request skipped: cooling down after HTTP 429 for %d more seconds."
                                  % int(d["cooldown_until"] - now), status_code=429)
            try:
                orig_fetch(self)
            except Exception as exc:
                if "non-JSON" in str(exc):
                    snip = ""
                    for k in ("body", "text", "content", "response_text", "raw"):
                        v = getattr(exc, k, None)
                        if v:
                            snip = (v.decode("utf-8", "replace") if isinstance(v, bytes) else str(v))[:300]
                            break
                    import logging
                    logging.getLogger("egx33.younit").warning("token non-JSON reply (first 300 chars): %r", snip or "<body not exposed by SDK>")
                if getattr(exc, "status_code", None) == 429:
                    n = int(d.get("n429", 0)) + 1
                    d.pop("token", None)
                    d["n429"] = n
                    d["cooldown_until"] = now + min(1800, 600 * (2 ** (n - 1)) if n < 3 else 1800)
                    _write(d)
                raise
            tok = self._token
            left = max(0.0, tok.expires_at - time.monotonic())
            _write({"token": tok.value, "type": tok.token_type, "expires_wall": now + left,
                    "saved_at": now, "n429": 0, "cooldown_until": 0})

    def _h401(self):
        self._force_login = True
        d = _read(); d.pop("token", None); _write(d)
        return orig_401(self)

    cls._fetch_token = _fetch
    cls.handle_401 = _h401
    _installed = True
    return True
