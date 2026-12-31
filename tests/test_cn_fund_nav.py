"""China OTC fund NAV source: parsing, pinning, rebinding, fetching and history."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from backend.core.errors import ValidationError
from backend.services import cn_fund_nav as funds
from backend.services import portfolio_rows

_QUOTE = {
    "code": "009690",
    "nav": 1.3686,
    "nav_date": "2026-12-31",
    "prev_nav": 1.3677,
    "prev_nav_date": "2026-12-30",
    "currency": "CNY",
    "accumulated_nav": 1.4086,
}

_PAYLOAD = {
    "ErrCode": 0,
    "Data": {
        "LSJZList": [
            {"FSRQ": "2026-12-31", "DWJZ": "1.3686", "LJJZ": "1.4086", "JZZZL": "0.07"},
            {"FSRQ": "2026-12-30", "DWJZ": "1.3677", "LJJZ": "1.4077"},
            {"FSRQ": "2026-12-29", "DWJZ": "abc", "LJJZ": "1.4052"},
            {"FSRQ": "2026-12-31", "DWJZ": "9.9999", "LJJZ": "9.9999"},
        ]
    },
}


@pytest.fixture(autouse=True)
def _clear_fund_cache():
    funds.clear_cache()
    yield
    funds.clear_cache()


class TestFundParsing:
    def test_code_is_exactly_six_digits_and_keeps_leading_zeroes(self):
        assert funds.normalize_code(" 009690 ") == "009690"
        for bad in ("9690", "0096900", "../009690", "00969A", "", None):
            with pytest.raises(funds.InvalidFundCode):
                funds.normalize_code(bad)

    def test_uses_unit_nav_and_prior_confirmed_nav(self, monkeypatch):
        captured = {}

        def _json(url):
            captured["url"] = url
            return _PAYLOAD

        monkeypatch.setattr(funds, "_get_json", _json)
        quote = funds.latest_quote("009690")
        assert "fundCode=009690" in captured["url"]
        assert quote["nav"] == 1.3686
        assert quote["accumulated_nav"] == 1.4086
        assert quote["nav_date"] == "2026-12-31"
        assert quote["prev_nav"] == 1.3677
        assert quote["currency"] == "CNY"

    def test_no_usable_row_is_a_miss_not_zero(self, monkeypatch):
        for payload in (
            {"ErrCode": 1, "Data": {"LSJZList": _PAYLOAD["Data"]["LSJZList"]}},
            {"ErrCode": 0, "Data": {}},
            {"ErrCode": 0, "Data": {"LSJZList": [{"FSRQ": "2026-12-31", "DWJZ": "0"}]}},
            None,
        ):
            monkeypatch.setattr(funds, "_get_json", lambda url, p=payload: p)
            assert funds.latest_quote("009690") is None

    def test_network_failure_degrades_to_none(self, monkeypatch):
        def _boom(url):
            raise OSError("offline")

        monkeypatch.setattr(funds, "_get_json", _boom)
        assert funds.fetch_latest("009690") is None

    def test_facts_confirm_currency_wrapper_and_name(self, monkeypatch):
        monkeypatch.setattr(funds, "fetch_latest", lambda code: dict(_QUOTE))
        monkeypatch.setattr(funds, "lookup_name", lambda code: "测试基金C")
        facts = funds.fetch_facts("009690")
        assert facts == {
            "quote_currency": "CNY",
            "asset_subclass": "mutual_fund",
            "precision": 4,
            "name": "测试基金C",
        }
        assert funds.fetch_facts("not-a-code") is None

    def test_fetch_many_skips_invalid_and_unavailable(self, monkeypatch):
        monkeypatch.setattr(
            funds, "fetch_latest", lambda code: dict(_QUOTE) if code == "009690" else None
        )
        assert funds.fetch_many(["009690", "bad", "123456"]) == {"009690": dict(_QUOTE)}


class TestFundInstrument:
    def test_store_forces_cny_and_requires_six_digit_identity(self, db_isolated):
        from backend.db.instrument_store import InstrumentStore

        store = InstrumentStore()
        inst = store.create(
            {
                "symbol": "009690",
                "name": "测试基金C",
                "asset_class": "equity",
                "asset_subclass": "mutual_fund",
                "quote_currency": "USD",
                "price_source": "cn_fund",
                "price_source_id": "009690",
            }
        )
        assert inst["quote_currency"] == "CNY"
        assert inst["price_source"] == "cn_fund"
        with pytest.raises(ValidationError):
            store.create(
                {
                    "symbol": "ABC",
                    "quote_currency": "CNY",
                    "price_source": "cn_fund",
                    "price_source_id": "ABC",
                }
            )

    def test_explicit_resolution_confirms_the_fund(self, db_isolated, monkeypatch):
        from backend.services.instruments import resolve_instrument

        monkeypatch.setattr(funds, "fetch_latest", lambda code: dict(_QUOTE))
        monkeypatch.setattr(funds, "lookup_name", lambda code: "测试基金C")
        inst, created = resolve_instrument(
            "009690", price_source="cn_fund", price_source_id="009690"
        )
        assert created is True
        assert inst["name"] == "测试基金C"
        assert inst["quote_currency"] == "CNY"
        assert inst["price_source"] == "cn_fund"
        assert inst["price_source_id"] == "009690"
        assert inst["asset_subclass"] == "mutual_fund"

    def test_rebind_from_manual_fund_confirms_cny_and_keeps_fallback(
        self, db_isolated, monkeypatch
    ):
        from backend.db.instrument_store import InstrumentStore
        from backend.services.instruments import update_instrument

        store = InstrumentStore()
        old = store.create(
            {
                "symbol": "009690",
                "name": "测试基金C",
                "asset_class": "equity",
                "asset_subclass": "mutual_fund",
                "quote_currency": "CNY",
                "price_source": "manual",
                "manual_price": 1.3652,
            }
        )
        monkeypatch.setattr(funds, "fetch_latest", lambda code: dict(_QUOTE))
        result = update_instrument(
            old["id"], {"price_source": "cn_fund", "price_source_id": "009690"}
        )
        assert result["ok"] is True
        bound = result["instrument"]
        assert bound["price_source"] == "cn_fund"
        assert bound["price_source_id"] == "009690"
        assert bound["quote_currency"] == "CNY"
        assert bound["asset_subclass"] == "mutual_fund"
        assert bound["manual_price"] == 1.3652

    def test_unconfirmed_rebind_is_refused(self, db_isolated, monkeypatch):
        from backend.db.instrument_store import InstrumentStore
        from backend.services.instruments import update_instrument

        store = InstrumentStore()
        old = store.create(
            {
                "symbol": "009690",
                "name": "测试基金C",
                "asset_class": "equity",
                "asset_subclass": "mutual_fund",
                "quote_currency": "CNY",
                "price_source": "manual",
                "manual_price": 1.3652,
            }
        )
        monkeypatch.setattr(funds, "fetch_latest", lambda code: None)
        result = update_instrument(
            old["id"], {"price_source": "cn_fund", "price_source_id": "009690"}
        )
        assert "could not confirm" in result["error"]
        assert store.find_by_id(old["id"])["price_source"] == "manual"


def test_fetch_live_routes_fund_codes_and_records_nav_under_its_date(db_isolated, monkeypatch):
    from backend.db.price_history_store import PriceHistoryStore
    from backend.services import prices

    monkeypatch.setattr(funds, "fetch_many", lambda codes: {"009690": dict(_QUOTE)})
    monkeypatch.setattr(prices, "save_fx_cache", lambda fx: None)
    prices._price_cache.clear()

    result = prices.fetch_live([], [], fund_codes=["009690"], record_history=True)

    assert result["prices"]["009690"] == 1.3686
    assert result["prev_prices"]["009690"] == 1.3677
    assert result["resolved"]["009690"] == 1.3686
    assert result["providers"]["009690"] == funds.PROVIDER
    assert result["states"]["009690"] == "live"
    assert result["as_of"]["009690"] == "2026-12-31"
    points = PriceHistoryStore().series("009690")
    assert points[-1]["date"] == "2026-12-31"
    assert points[-1]["price"] == 1.3686
    # Daily NAV is chartable without ever asking Yahoo for the OTC fund code.
    monkeypatch.setattr(
        funds,
        "fetch_history",
        lambda code, timeframe: {
            "provider": funds.PROVIDER,
            "state": "live",
            "as_of": "2026-12-31",
            "degraded_reason": None,
            "points": [
                {"date": "2026-12-30", "price": 1.3677},
                {"date": "2026-12-31", "price": 1.3686},
            ],
        },
    )
    chart = prices.fetch_history_result("009690", "1M", "cn_fund", "CNY")
    assert chart["points"][-1] == {"date": "2026-12-31", "price": 1.3686}
    assert chart["provider"] == funds.PROVIDER
    prices._price_cache.clear()


def test_portfolio_refresh_sends_funds_separately_from_yahoo(db_isolated, monkeypatch):
    from backend.services import prices as prices_service

    captured = {}

    def _fake_fetch(tickers, currencies, include_names=False, **kwargs):
        captured.update(tickers=tickers, currencies=currencies, **kwargs)
        return {
            "prices": {"009690": 1.3686},
            "extended": {},
            "fx": {"CNY": 1.0},
        }

    monkeypatch.setattr(prices_service, "fetch_live", _fake_fetch)
    rows = [
        {
            "ticker": "009690",
            "price_source": "cn_fund",
            "price_source_id": "009690",
            "quote_currency": "CNY",
        }
    ]
    price_map, extended, fx = portfolio_rows._refresh_prices(rows)
    assert captured["tickers"] == []
    assert captured["fund_codes"] == ["009690"]
    assert "CNY" in captured["currencies"]
    assert price_map == {"009690": 1.3686}
    assert extended == {}
    assert fx == {"CNY": 1.0}


def test_fund_nav_outranks_manual_and_falls_back_to_recorded_then_manual():
    from backend.services.positions import _resolve_price

    inst = {
        "price_source": "cn_fund",
        "price_source_id": "009690",
        "manual_price": 1.3652,
    }
    assert _resolve_price(inst, {"009690": 1.3686}, {}) == 1.3686
    assert _resolve_price(inst, {}, {"009690": 1.3686}) == 1.3686
    assert _resolve_price(inst, {}, {}) == 1.3652


def test_get_live_prices_tool_accepts_fund_codes_only(monkeypatch):
    import backend.ai.tools as tools_root
    from backend.ai.tools.prices import get_live_prices

    captured = {}

    def _fake_fetch(tickers, currencies, include_names=False, **kwargs):
        captured.update(
            tickers=tickers, currencies=currencies, include_names=include_names, **kwargs
        )
        return {"prices": {"009690": 1.3686}, "states": {"009690": "live"}}

    monkeypatch.setattr(tools_root, "fetch_live", _fake_fetch)
    raw, _ = asyncio.run(get_live_prices({"tickers": [], "fund_codes": ["009690"]}))
    assert '"009690": 1.3686' in raw
    assert captured["tickers"] == []
    assert captured["fund_codes"] == ["009690"]
    assert captured["currencies"] == ["CNY"]
    assert captured["record_history"] is False


class TestFundHistory:
    @staticmethod
    def _rows(count: int) -> list[tuple[str, float]]:
        today = datetime.now(timezone.utc).date()
        return [
            ((today - timedelta(days=offset)).isoformat(), round(1.0 + (count - offset) / 10000, 4))
            for offset in range(count)
        ]

    @classmethod
    def _paged_json(cls, monkeypatch, rows: list[tuple[str, float]]):
        calls: list[int] = []

        def fake(url):
            page = int(url.split("pageIndex=")[1].split("&")[0])
            calls.append(page)
            chunk = rows[(page - 1) * funds.PAGE_SIZE : page * funds.PAGE_SIZE]
            return {
                "ErrCode": 0,
                "TotalCount": len(rows),
                "Data": {
                    "LSJZList": [
                        {"FSRQ": day, "DWJZ": str(nav), "LJJZ": str(nav + 1)} for day, nav in chunk
                    ]
                },
            }

        monkeypatch.setattr(funds, "_get_json", fake)
        return calls

    def test_one_day_uses_latest_two_confirmed_navs_not_intraday(self, monkeypatch):
        monkeypatch.setattr(funds, "fetch_latest", lambda code: dict(_QUOTE))
        result = funds.fetch_history("009690", "1D")
        assert result["provider"] == funds.PROVIDER
        assert result["state"] == "live"
        assert result["as_of"] == "2026-12-31"
        assert result["points"] == [
            {"date": "2026-12-30", "price": 1.3677},
            {"date": "2026-12-31", "price": 1.3686},
        ]

    def test_history_paginates_confirmed_nav_and_cache_is_shared_by_root(self, monkeypatch):
        rows = self._rows(45)
        calls = self._paged_json(monkeypatch, rows)
        recorded = {}
        monkeypatch.setattr(
            funds, "_record_history", lambda code, points: recorded.update(points=points)
        )

        result = funds.fetch_history("009690", "MAX")

        assert sorted(calls) == [1, 2, 3]
        assert len(calls) == 3
        assert result["provider"] == funds.PROVIDER
        assert result["state"] == "live"
        assert len(result["points"]) == 45
        assert result["points"][0] == {"date": rows[-1][0], "price": rows[-1][1]}
        assert result["points"][-1] == {"date": rows[0][0], "price": rows[0][1]}
        assert recorded["points"] == result["points"]
        # Within the cache TTL neither a fresh provider call nor another network page is needed.
        calls.clear()
        again = funds.fetch_history("009690", "MAX")
        assert calls == []
        assert again["points"] == result["points"]

    def test_month_range_filters_history_and_limits_pages(self, monkeypatch):
        rows = self._rows(60)
        self._paged_json(monkeypatch, rows)
        monkeypatch.setattr(funds, "_record_history", lambda code, points: None)

        result = funds.fetch_history("009690", "1M")

        assert len(result["points"]) == 32  # today through 31 days ago, inclusive
        oldest = datetime.now(timezone.utc).date() - timedelta(days=31)
        assert result["points"][0]["date"] == oldest.isoformat()
        assert result["points"] == sorted(result["points"], key=lambda p: p["date"])

    def test_history_is_saved_as_missing_backfill_points(self, db_isolated, monkeypatch):
        from backend.db.price_history_store import PriceHistoryStore

        rows = self._rows(2)
        points = [{"date": day, "price": nav} for day, nav in reversed(rows)]
        monkeypatch.setattr(funds, "_fetch_network_history", lambda code, timeframe: points)

        funds.fetch_history("009690", "1M")

        stored = PriceHistoryStore().series("009690")
        assert [(p["date"], p["price"]) for p in stored] == [
            (p["date"], p["price"]) for p in points
        ]

    def test_failed_refresh_keeps_recorded_history_as_stale(self, monkeypatch):
        local = [{"date": "2026-12-30", "price": 1.3677}, {"date": "2026-12-31", "price": 1.3686}]
        calls = {"network": 0, "local": 0}

        def _boom(code, timeframe):
            calls["network"] += 1
            raise OSError("offline")

        def _local(code, timeframe):
            calls["local"] += 1
            return local

        monkeypatch.setattr(funds, "_fetch_network_history", _boom)
        monkeypatch.setattr(funds, "_local_history", _local)

        first = funds.fetch_history("009690", "1M")
        again = funds.fetch_history("009690", "1M")

        assert calls == {"network": 1, "local": 2}
        for result in (first, again):
            assert result["provider"] == funds.PROVIDER
            assert result["state"] == "stale"
            assert result["degraded_reason"] == "local_history"
            assert result["points"] == local

    def test_failed_refresh_without_recorded_history_is_unavailable(self, monkeypatch):
        monkeypatch.setattr(
            funds,
            "_fetch_network_history",
            lambda code, timeframe: (_ for _ in ()).throw(OSError("offline")),
        )
        monkeypatch.setattr(funds, "_local_history", lambda code, timeframe: [])
        result = funds.fetch_history("009690", "1M")
        assert result["state"] == "unavailable"
        assert result["degraded_reason"] == "upstream_unavailable"
        assert result["points"] == []
        assert funds.provider_health()["failure_streak"] >= 1

    def test_provider_health_records_success_and_failure(self, monkeypatch):
        monkeypatch.setattr(funds, "_get_json", lambda url: _PAYLOAD)
        assert funds.fetch_latest("009690")["nav"] == 1.3686
        assert funds.provider_health()["last_ok_at"]
        assert funds.provider_health()["failure_streak"] == 0
        monkeypatch.setattr(
            funds, "_get_json", lambda url: (_ for _ in ()).throw(OSError("offline"))
        )
        assert funds.fetch_latest("000000") is None
        assert funds.provider_health()["failure_streak"] == 1
        assert funds.provider_health()["last_error"] == "offline"
