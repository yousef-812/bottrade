"""التعلّم الذاتي: تعديل أوزان القواعد وأداء كل سهم من نتائج الإشارات الفعلية.

الفكرة: بعد كل إشارة تُغلق (نجاح/فشل) يُعاد توزيع «ال peso» على القواعد التي
تحققت فيها — قواعد داخل صفقات ناجحة ترتفع، وقواعد داخل صفقات فاشلة تنخفض.
كل وزن decays تدريجيًا (نصف عمر) حتى لا تتراكم قديمًا. الحد الأدنى للعيّنات
يمنع التعلّم من عينتين فقط.
"""

from __future__ import annotations

import math
import time
from typing import Any, Dict, List, Optional

from ..store import Store


class OnlineLearner:
    SCOPE_RULES = "rules"
    SCOPE_SYMBOL = "symbol"

    def __init__(self, store: Store, cfg: Dict[str, Any], logger=None):
        self.store = store
        self.cfg = cfg or {}
        self.logger = logger
        lc = self.cfg.get("learning", {}) if isinstance(self.cfg, dict) else {}
        self.enabled = bool(lc.get("enabled", True))
        self.min_samples = int(lc.get("min_samples", 25))
        self.lr = float(lc.get("lr", 0.08))
        self.bounds = lc.get("weight_bounds", [0.4, 1.6])
        self.half_life_days = float(lc.get("half_life_days", 60))

    # ------------------------------------------------------------------ #
    def rule_weights(self) -> Dict[str, float]:
        """أوزان القواعد المستخدمة في التقييم (1.0 = محايد)."""
        if not self.enabled:
            return {}
        out: Dict[str, float] = {}
        for key, row in self.store.get_weights(self.SCOPE_RULES).items():
            out[key] = float(row["weight"])
        return out

    def symbol_stats(self) -> Dict[str, Dict[str, Any]]:
        return self.store.get_weights(self.SCOPE_SYMBOL)

    # ------------------------------------------------------------------ #
    def _decayed(self, weight: float, updated_at: str) -> float:
        if not updated_at:
            return weight
        try:
            ts = time.mktime(time.strptime(updated_at, "%Y-%m-%d %H:%M:%S"))
        except Exception:
            return weight
        days = max(0.0, (time.time() - ts) / 86400.0)
        decay = 0.5 ** (days / max(self.half_life_days, 1e-6))
        return float(weight) * decay

    def update_from_signal(self, signal: Dict[str, Any], realized_ret_pct: float) -> None:
        """يحدّث الأوزان بعد إغلاق إشارة بنتيجة فعلية."""
        if not self.enabled:
            return
        import json as _json

        payload: Dict[str, Any] = {}
        raw = signal.get("payload")
        if raw:
            try:
                payload = _json.loads(raw)
            except Exception:
                payload = {}
        satisfied: List[Dict[str, Any]] = payload.get("satisfied") or []
        expected = float(payload.get("forecast", {}).get("expected_move_pct", 0.0) or 0.0)

        weights = self.rule_weights()
        if satisfied:
            total_w = sum(float(w.get("weight", 1.0)) for w in satisfied) or 1.0
            surprise = (realized_ret_pct - expected) / max(abs(expected), 1.0)
            surprise = max(-1.0, min(1.0, surprise))
            for w in satisfied:
                key = w.get("key")
                if not key:
                    continue
                share = float(w.get("weight", 1.0)) / total_w
                cur = self._decayed(float(weights.get(key, 1.0)), self._updated_at(key))
                new = cur * math.exp(self.lr * surprise * share)
                new = max(self.bounds[0], min(self.bounds[1], new))
                samples = int(self.store.get_weights(self.SCOPE_RULES).get(key, {}).get("samples", 0)) + 1
                self.store.set_weight(self.SCOPE_RULES, key, new, samples)

        # أداء السهم نفسه
        ticker = signal.get("ticker")
        if ticker:
            stats = self.symbol_stats().get(ticker, {"weight": 0.0, "samples": 0})
            samples = int(stats.get("samples", 0)) + 1
            win = 1.0 if (realized_ret_pct or 0) > 0 else 0.0
            avg = float(stats.get("weight", 0.0)) * (int(stats.get("samples", 0)) or 1)
            avg = avg + realized_ret_pct if int(stats.get("samples", 0)) else realized_ret_pct
            avg_ret = avg / samples
            hit = win if samples == 1 else (float(stats.get("weight", 0.0)) * 0 + win)
            self.store.set_weight(self.SCOPE_SYMBOL, ticker, avg_ret, samples)

    def _updated_at(self, key: str) -> str:
        cur = self.store.conn.execute(
            "SELECT updated_at FROM weights WHERE scope=? AND key=?", (self.SCOPE_RULES, key)
        ).fetchone()
        return cur["updated_at"] if cur else ""

    # ------------------------------------------------------------------ #
    def adjusted_threshold(self, ticker: str, base: float) -> float:
        """يرفع العتبة للسهم الذي performing سيئًا (بعد عينات كافية)."""
        stats = self.symbol_stats().get(ticker)
        if not stats or int(stats.get("samples", 0)) < self.min_samples:
            return base
        avg_ret = float(stats.get("weight", 0.0))
        if avg_ret < -1.0:
            return min(0.95, base + 0.12)
        if avg_ret > 2.0:
            return max(0.30, base - 0.05)
        return base

    def report(self) -> Dict[str, Any]:
        rules = self.store.get_weights(self.SCOPE_RULES)
        syms = self.symbol_stats()
        top = sorted(rules.items(), key=lambda kv: -float(kv[1]["weight"]))[:8]
        bottom = sorted(rules.items(), key=lambda kv: float(kv[1]["weight"]))[:8]
        return {
            "enabled": self.enabled,
            "rules_scored": len(rules),
            "min_samples": self.min_samples,
            "top_rules": [{"key": k, **v} for k, v in top],
            "bottom_rules": [{"key": k, **v} for k, v in bottom],
            "symbols": {
                k: {"avg_return": round(float(v["weight"]), 3), "samples": v["samples"]}
                for k, v in sorted(syms.items(), key=lambda kv: -int(kv[1]["samples"]))[:20]
            },
        }
