"""Yahoo quote health covers ordinary stock/ETF/FX quotes, separately from crypto's circuit."""

from __future__ import annotations

import time

import pytest

from backend.db.market_provider_circuit_store import MarketProviderCircuitStore
from backend.services import market_data_settings, prices


@pytest.fixture(autouse=True)
def _clear_quote_caches():
    prices._price_cache.clear()
    prices._market_cache.clear()
    yield
    prices._price_cache.clear()
    prices._market_cache.clear()


def _stub_quote_io(monkeypatch):
    monkeypatch.setattr(prices, "save_fx_cache", lambda *a, **k: None)
    monkeypatch.setattr(prices, "load_fx_cache", lambda: {})
    monkeypatch.setattr(prices, "_cache_market_from_quotes", lambda batch: None)


def _quote() -> dict:
    return {
        "regularMarketPrice": 100.0,
        "regularMarketPreviousClose": 99.0,
        "regularMarketTime": int(time.time()),
        "marketState": "REGULAR",
    }


def test_ordinary_quote_success_restores_health_without_closing_crypto_history_circuit(
    db_isolated, monkeypatch
):
    reservation = market_data_settings.acquire_yahoo_history()
    market_data_settings.record_yahoo_failure(generation=reservation["generation"])
    before = market_data_settings.get_public_status()["yahoo"]
    assert before["last_ok_at"] is None
    assert before["failure_streak"] == 1
    assert before["cooldown_until"] is not None

    _stub_quote_io(monkeypatch)
    monkeypatch.setattr(prices, "_yf_batch_quote", lambda symbols: {"ACME": _quote()})

    result = prices.fetch_live(["ACME"], [], False, record_history=False)

    assert result["states"]["ACME"] == "live"
    after = market_data_settings.get_public_status()["yahoo"]
    assert after["last_ok_at"] is not None
    assert after["failure_streak"] == 0
    assert after["cooldown_until"] == before["cooldown_until"]
    history = MarketProviderCircuitStore("yahoo_history").public_state(time.time())
    assert history["failure_streak"] == 1
    assert history["cooldown_until"] > time.time()


def test_ordinary_quote_miss_counts_as_yahoo_failure_without_a_history_reservation(
    db_isolated, monkeypatch
):
    _stub_quote_io(monkeypatch)
    monkeypatch.setattr(prices, "_yf_batch_quote", lambda symbols: {})
    monkeypatch.setattr(prices, "_fetch_one", lambda symbol: (symbol, None, None))

    result = prices.fetch_live(["ACME"], [], False, record_history=False)

    assert result["states"]["ACME"] == "unavailable"
    status = market_data_settings.get_public_status()["yahoo"]
    assert status["last_ok_at"] is None
    assert status["failure_streak"] == 1
    assert status["cooldown_until"] is None
    history = MarketProviderCircuitStore("yahoo_history").public_state(time.time())
    assert history["failure_streak"] == 0


def test_direct_yahoo_quote_lookup_updates_provider_health(db_isolated, monkeypatch):
    _stub_quote_io(monkeypatch)
    market_data_settings.record_yahoo_failure()
    assert market_data_settings.get_public_status()["yahoo"]["last_ok_at"] is None

    monkeypatch.setattr(prices, "_yf_batch_quote", lambda symbols: {"ACME": _quote()})
    prices.fetch_yahoo_quotes(["ACME"])
    after_success = market_data_settings.get_public_status()["yahoo"]
    assert after_success["last_ok_at"] is not None
    assert after_success["failure_streak"] == 0

    monkeypatch.setattr(prices, "_yf_batch_quote", lambda symbols: {})
    monkeypatch.setattr(prices, "_fetch_one", lambda symbol: (symbol, None, None))
    prices.fetch_yahoo_quotes(["ACME"])
    after_failure = market_data_settings.get_public_status()["yahoo"]
    assert after_failure["last_ok_at"] == after_success["last_ok_at"]
    assert after_failure["failure_streak"] == 1
