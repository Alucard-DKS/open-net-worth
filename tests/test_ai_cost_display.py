"""Yuan presentation of AI-cost estimates: fixed rate, formatting, and tool shape."""

from __future__ import annotations

import pytest

from backend.core.ai_cost_display import (
    CNY_PER_USD,
    cny_from_usd,
    cost_summary_in_cny,
    format_cny,
)


class TestYuanFormatting:
    def test_uses_the_fixed_deepseek_implied_rate(self):
        assert CNY_PER_USD == pytest.approx(20 / 3, abs=1e-12)
        assert cny_from_usd(1) == pytest.approx(20 / 3, abs=1e-12)
        assert cny_from_usd(None) == 0
        assert cny_from_usd(float("inf")) == 0
        assert cny_from_usd(float("nan")) == 0

    def test_deepseek_flash_estimates_match_published_yuan_prices(self):
        # Same usage as tests/test_deepseek_pricing.py: peak $0.078918108, off-peak $0.039459054.
        assert format_cny(0.078918108, 4) == "¥0.5261"
        assert format_cny(0.039459054, 4) == "¥0.2631"
        # Historical estimates are displayed at the same rate, never rewritten.
        assert format_cny(0.1748751, 2) == "¥1.17"

    def test_formats_grouping_precision_and_negative_sign(self):
        assert format_cny(0, 4) == "¥0.0000"
        assert format_cny(0.0023, 4) == "¥0.0153"
        assert format_cny(1.2345, 4) == "¥8.2300"
        assert format_cny(1000, 2) == "¥6,666.67"
        assert format_cny(-0.1, 2) == "-¥0.67"
        assert format_cny(float("inf"), 2) == "¥0.00"


def test_cost_summary_view_converts_nested_money_and_leaves_the_source_untouched():
    summary = {
        "total": {"cost_usd": 0.12, "turns": 3, "cache_read_tokens": 50},
        "by_model": {"flash": {"cost_usd": 0.12, "turns": 3}},
        "recent": [{"model": "flash", "cost_usd": 0.01, "cost_reported": True}],
        "projected_monthly_usd": 0.3,
        "target_monthly_usd": 10.0,
        "window_days": 30,
    }

    view = cost_summary_in_cny(summary)

    assert view["total"] == {"cost_cny": 0.8, "turns": 3, "cache_read_tokens": 50}
    assert view["by_model"]["flash"]["cost_cny"] == 0.8
    assert view["recent"] == [{"model": "flash", "cost_cny": 0.066667, "cost_reported": True}]
    assert view["projected_monthly_cny"] == 2.0
    assert view["target_monthly_cny"] == pytest.approx(66.666667, abs=1e-6)
    assert view["window_days"] == 30
    assert "cost_usd" in summary["total"]
    assert "cost_usd" in summary["recent"][0]
