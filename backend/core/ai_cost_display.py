"""Yuan display for estimated AI charges — a stdlib-only leaf.

Stored estimates remain in USD so existing records and API fields keep their meaning.
People see yuan: DeepSeek's peak CNY card (¥2 input / ¥8 output per million tokens) is
exactly 20/3 times its USD rows ($0.30 / $1.20), so the reverse ratio makes a direct
DeepSeek estimate match its published CNY prices. For providers that bill in USD this
is an approximate yuan equivalent, not a live exchange rate.

The web formatter ``frontend/src/utils/costFormat.ts`` uses the same fixed 20/3 rate.
"""

from __future__ import annotations

import math
from typing import Any

CNY_PER_USD = 20 / 3


def cny_from_usd(usd: float | int | None) -> float:
    """Convert a USD estimate to its yuan display amount (non-finite -> 0)."""
    try:
        value = float(usd) if usd is not None else 0.0
    except (TypeError, ValueError):
        return 0.0
    return value * CNY_PER_USD if math.isfinite(value) else 0.0


def format_cny(usd: float | int | None, digits: int = 2) -> str:
    """Format a stored USD estimate in yuan with grouping and a fixed precision."""
    cny = cny_from_usd(usd)
    sign = "-" if cny < 0 else ""
    return f"{sign}¥{abs(cny):,.{digits}f}"


def cost_summary_in_cny(summary: Any) -> Any:
    """Mirror a cost summary with USD money keys converted and renamed to ``*_cny``.

    This is the Lucius tool's presentation view only. It walks nested breakdowns,
    timeline rows and recent records so no raw ``cost_usd`` field reaches the model to
    be quoted as if it were yuan.
    """
    if isinstance(summary, dict):
        presented: dict[str, Any] = {}
        for key, value in summary.items():
            cny_key = f"{key[:-4]}_cny" if key.endswith("_usd") else key
            if cny_key != key:
                presented[cny_key] = (
                    round(cny_from_usd(value), 6)
                    if isinstance(value, (int, float)) and not isinstance(value, bool)
                    else value
                )
            else:
                presented[key] = cost_summary_in_cny(value)
        return presented
    if isinstance(summary, list):
        return [cost_summary_in_cny(item) for item in summary]
    return summary
