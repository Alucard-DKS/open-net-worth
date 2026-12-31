"""DeepSeek direct API estimates: cache-hit prices and Beijing-time peak/off-peak rates.

Regression for a heavily cached ``deepseek-flash`` turn: the estimator fell through to the
conservative 50% cache default, while DeepSeek bills cache hits at 2% of the input rate.
It also ignored DeepSeek's published off-peak half price (Beijing time, Monday-Friday
09:00-12:00 and 14:00-18:00 are peak; weekends and all other hours are off-peak).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from backend.ai.models.pricing import _is_deepseek_offpeak, cache_read_discount, cost_usd_openai

_BEIJING = timezone(timedelta(hours=8))
_DIRECT = "https://api.deepseek.com/v1"

# Token totals from one warm DeepSeek Flash exchange: most of the prompt is a cache hit.
_FLASH_TURN = {
    "model": "deepseek-flash",
    "input_tokens": 849_649,
    "output_tokens": 16_613,
    "cached_tokens": 666_368,
    "base_url": _DIRECT,
}


class TestDeepSeekCacheReadDiscount:
    @pytest.mark.parametrize(
        "model",
        [
            "deepseek-flash",
            "deepseek-v4-flash",
            "deepseek-v4-flash-vision-exp",
            "deepseek/deepseek-flash",
        ],
    )
    def test_flash_line_cache_hits_cost_two_percent_of_input(self, model):
        assert cache_read_discount(model) == pytest.approx(0.02)

    @pytest.mark.parametrize("model", ["deepseek-v4-pro", "deepseek/deepseek-v4-pro"])
    def test_pro_cache_hits_cost_one_thirtieth_of_input(self, model):
        assert cache_read_discount(model) == pytest.approx(1 / 30)


class TestDeepSeekOffPeakSchedule:
    @pytest.mark.parametrize(
        ("hour", "minute", "off_peak"),
        [
            (8, 59, True),
            (9, 0, False),
            (11, 59, False),
            (12, 0, True),
            (13, 59, True),
            (14, 0, False),
            (17, 59, False),
            (18, 0, True),
            (23, 30, True),
        ],
    )
    def test_weekday_beijing_boundaries(self, hour, minute, off_peak):
        # 2026-12-24 was a Thursday, so only the clock decides.
        at = datetime(2026, 12, 24, hour, minute, tzinfo=_BEIJING)
        assert _is_deepseek_offpeak("deepseek-flash", _DIRECT, at=at) is off_peak

    @pytest.mark.parametrize("day", [26, 27])  # Saturday, Sunday
    def test_weekends_are_off_peak_all_day(self, day):
        at = datetime(2026, 12, day, 10, 0, tzinfo=_BEIJING)
        assert _is_deepseek_offpeak("deepseek-flash", _DIRECT, at=at) is True

    @pytest.mark.parametrize("model", ["deepseek-flash", "deepseek-v4-flash", "deepseek-v4-pro"])
    def test_timed_models_use_deepseek_schedule(self, model):
        off_peak = datetime(2026, 12, 24, 23, 30, tzinfo=_BEIJING)
        assert _is_deepseek_offpeak(model, _DIRECT, at=off_peak) is True

    def test_non_timed_model_does_not_get_the_discount(self):
        at = datetime(2026, 12, 24, 23, 30, tzinfo=_BEIJING)
        assert _is_deepseek_offpeak("deepseek-chat", _DIRECT, at=at) is False

    def test_aware_utc_instants_are_converted_to_beijing_time(self):
        peak = datetime(2026, 12, 24, 2, 0, tzinfo=timezone.utc)  # 10:00 in Beijing
        off_peak = datetime(2026, 12, 24, 15, 30, tzinfo=timezone.utc)  # 23:30 in Beijing
        assert _is_deepseek_offpeak("deepseek-flash", _DIRECT, at=peak) is False
        assert _is_deepseek_offpeak("deepseek-flash", _DIRECT, at=off_peak) is True

    @pytest.mark.parametrize(
        "base_url",
        [
            "",
            "https://api.openai.com/v1",
            "https://proxy.example/v1",
            "https://api.deepseek.com.example/v1",
        ],
    )
    def test_only_the_direct_deepseek_host_gets_time_of_day_pricing(self, base_url):
        at = datetime(2026, 12, 24, 23, 30, tzinfo=_BEIJING)
        assert _is_deepseek_offpeak("deepseek-flash", base_url, at=at) is False


class TestDeepSeekCostEstimate:
    def test_peak_warm_flash_turn_uses_the_two_percent_cache_rate(self):
        """The old 50% fallback produced $0.174875; DeepSeek's peak rate card gives $0.078918."""
        at = datetime(2026, 12, 24, 10, 0, tzinfo=_BEIJING)
        assert cost_usd_openai(at=at, **_FLASH_TURN) == pytest.approx(0.078918108)

    def test_off_peak_warm_flash_turn_is_half_the_peak_estimate(self):
        peak = datetime(2026, 12, 24, 10, 0, tzinfo=_BEIJING)
        off_peak = datetime(2026, 12, 31, 23, 30, tzinfo=_BEIJING)
        assert cost_usd_openai(at=off_peak, **_FLASH_TURN) == pytest.approx(0.039459054)
        assert cost_usd_openai(at=off_peak, **_FLASH_TURN) == pytest.approx(
            cost_usd_openai(at=peak, **_FLASH_TURN) / 2
        )

    def test_cache_hits_are_not_charged_the_old_default_rate(self):
        at = datetime(2026, 12, 24, 10, 0, tzinfo=_BEIJING)
        old_estimate = (
            (_FLASH_TURN["input_tokens"] - _FLASH_TURN["cached_tokens"]) * 0.30
            + _FLASH_TURN["cached_tokens"] * 0.30 * 0.50
            + _FLASH_TURN["output_tokens"] * 1.20
        ) / 1_000_000
        assert old_estimate == pytest.approx(0.1748751)
        peak_estimate = cost_usd_openai(at=at, **_FLASH_TURN)
        assert old_estimate / peak_estimate == pytest.approx(2.2159, abs=1e-4)
        assert old_estimate / (peak_estimate / 2) == pytest.approx(4.4318, abs=1e-4)

    def test_other_deepseek_models_use_their_own_cache_ratio_and_same_half_price_window(self):
        peak = datetime(2026, 12, 24, 10, 0, tzinfo=_BEIJING)
        off_peak = datetime(2026, 12, 24, 23, 30, tzinfo=_BEIJING)
        kwargs = {
            "model": "deepseek-v4-pro",
            "input_tokens": 1_000_000,
            "cached_tokens": 900_000,
            "output_tokens": 100_000,
            "base_url": _DIRECT,
        }
        assert cost_usd_openai(at=peak, **kwargs) == pytest.approx(0.5676)
        assert cost_usd_openai(at=off_peak, **kwargs) == pytest.approx(0.2838)

    def test_a_proxy_endpoint_keeps_its_peak_estimate_at_off_peak_hours(self):
        peak = datetime(2026, 12, 24, 10, 0, tzinfo=_BEIJING)
        off_peak = datetime(2026, 12, 24, 23, 30, tzinfo=_BEIJING)
        kwargs = {
            "model": "deepseek-flash",
            "input_tokens": 1_000_000,
            "output_tokens": 100_000,
            "base_url": "https://proxy.example/v1",
        }
        at_peak = cost_usd_openai(at=peak, **kwargs)
        at_off_peak = cost_usd_openai(at=off_peak, **kwargs)
        assert at_off_peak == pytest.approx(at_peak)
