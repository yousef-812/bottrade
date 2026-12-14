"""محرك التحليل الشامل: يجمع كل الأدوات في كائن واحد قابل للقراءة."""

from . import indicators as ind
from . import patterns as patterns_mod
from . import levels as levels_mod
from . import elliott as elliott_mod
from . import liquidity as liquidity_mod
from . import forecast as forecast_mod

__all__ = ["analyze", "Analysis"]
