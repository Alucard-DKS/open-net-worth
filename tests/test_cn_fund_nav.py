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


def _search_payload(
    code: str, ftype: str = "债券型-混合二级", fundtype: str = "003", name: str = "测试债券基金A"
):
    """A fuzzy search answer: a same-code stock row first, then the exact fund row."""
    return {
        "ErrCode": 0,
        "Datas": [
            {"CODE": code, "NAME": "示例银行", "CATEGORYDESC": "深市", "FundBaseInfo": None},
            {
                "CODE": code,
                "NAME": name,
                "CATEGORYDESC": "基金",
                "FundBaseInfo": {"FTYPE": ftype, "FUNDTYPE": fundtype},
            },
        ],
    }


def _cn_fund_row(code: str) -> dict:
    return {
        "symbol": code,
        "name": f"ACME Fund {code}",
        "asset_class": "equity",
        "quote_currency": "CNY",
        "price_source": "cn_fund",
        "price_source_id": code,
    }


def _cn_lookthrough_part() -> dict:
    return {
        "source": "eastmoney_fund",
        "fetched_at": "2026-01-01T00:00:00+00:00",
        "as_of": "2026-09-30",
        "fund_type": {"raw": "混合型-灵活", "family": "hybrid", "code": "002"},
        "skipped": None,
        "warnings": [],
        "asset_mix": {
            "basis": "nav",
            "as_of": "2026-09-30",
            "weights": {"equity": 0.5, "bond": 0.5, "cash": 0.0},
            "gross": 1.0,
            "leveraged": False,
            "other": 0.0,
        },
        "sectors": [],
        "holdings": [],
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

    def test_search_profile_requires_the_exact_fund_row(self):
        payload = _search_payload("000000")
        assert funds.parse_search_profile(payload, "000000") == {
            "name": "测试债券基金A",
            "ftype": "债券型-混合二级",
            "fundtype": "003",
        }
        # A same-code stock row and a fuzzy fund row (different code) are never the fund.
        stock_only = {
            "Datas": [
                {"CODE": "000000", "NAME": "示例银行", "CATEGORYDESC": "深市"},
                {
                    "CODE": "0000001",
                    "NAME": "模糊匹配基金",
                    "CATEGORYDESC": "基金",
                    "FundBaseInfo": {"FTYPE": "股票型", "FUNDTYPE": "001"},
                },
            ]
        }
        assert funds.parse_search_profile(stock_only, "000000") is None
        assert funds.parse_search_profile(None, "000000") is None

    def test_search_profile_is_cached_with_name_and_type(self, monkeypatch):
        calls: list[str] = []

        def fake_get_json(url):
            calls.append(url)
            return _search_payload("000000")

        monkeypatch.setattr(funds, "_get_json", fake_get_json)
        assert funds.lookup_name("000000") == "测试债券基金A"
        assert funds.lookup_fund_type("000000") == {
            "raw": "债券型-混合二级",
            "family": "bond",
            "code": "003",
        }
        assert funds.lookup_name("000000") == "测试债券基金A"
        assert len(calls) == 1
        assert "key=000000" in calls[0]

    def test_search_profile_cleans_untrusted_name_and_type(self):
        dirty = {
            "ErrCode": 0,
            "Datas": [
                {"CODE": "000000", "NAME": "示例银行", "CATEGORYDESC": "深市"},
                {
                    "CODE": "000000",
                    "NAME": "ACME &amp; 债基\n\x07" + "x" * 120,
                    "CATEGORYDESC": "基金",
                    "FundBaseInfo": {
                        "FTYPE": "债券型-混合二级\n\x07" + "y" * 200,
                        "FUNDTYPE": "003\n\x07",
                    },
                },
            ],
        }
        profile = funds.parse_search_profile(dirty, "000000")
        assert profile["name"].startswith("ACME & 债基 ")
        assert len(profile["name"]) <= 80
        assert profile["ftype"].startswith("债券型-混合二级")
        assert len(profile["ftype"]) <= 120
        assert profile["fundtype"] == "003"
        for text in profile.values():
            assert "\n" not in text and "\t" not in text and "\x07" not in text
        # Cleaning happens before the family match, so the type still classifies correctly.
        assert funds.classify_fund_type(profile["ftype"], profile["fundtype"])["family"] == "bond"

    def test_classify_fund_type_cleans_raw_vendor_text_on_its_own(self):
        dirty = "混合型-灵活\n\x07" + "z" * 300
        got = funds.classify_fund_type(dirty, "002\n")
        assert got["family"] == "hybrid"
        assert got["code"] == "002"
        assert got["raw"].startswith("混合型-灵活")
        assert len(got["raw"]) <= 120
        assert "\n" not in got["raw"] and "\x07" not in got["raw"]
        assert funds.classify_fund_type("FOF-\x07进取型", "")["family"] == "fof"
        assert funds.classify_fund_type("货币型-&amp;普通货币", "")["family"] == "money"

    def test_facts_name_stored_and_returned_is_cleaned(self, monkeypatch):
        dirty = _search_payload("000000", "债券型-混合二级", "003", "ACME &amp; 债基\n" + "x" * 120)
        monkeypatch.setattr(funds, "fetch_latest", lambda code: dict(_QUOTE))
        monkeypatch.setattr(funds, "_get_json", lambda url: dirty)
        facts = funds.fetch_facts("000000")
        assert facts["name"].startswith("ACME & 债基")
        assert len(facts["name"]) <= 80
        assert "\n" not in facts["name"] and "\x07" not in facts["name"]

    def test_facts_carry_the_confirmed_type_and_the_bond_default(self, monkeypatch):
        monkeypatch.setattr(funds, "fetch_latest", lambda code: dict(_QUOTE))
        monkeypatch.setattr(funds, "_get_json", lambda url: _search_payload("000000"))
        facts = funds.fetch_facts("000000")
        assert facts == {
            "quote_currency": "CNY",
            "asset_subclass": "mutual_fund",
            "precision": 4,
            "name": "测试债券基金A",
            "fund_type": {"raw": "债券型-混合二级", "family": "bond", "code": "003"},
            "asset_class": "bond",
        }

    def test_facts_without_a_confirmed_type_keep_the_old_shape(self, monkeypatch):
        monkeypatch.setattr(funds, "fetch_latest", lambda code: dict(_QUOTE))
        monkeypatch.setattr(funds, "_get_json", lambda url: {"ErrCode": 0, "Datas": []})
        facts = funds.fetch_facts("000000")
        assert facts == {
            "quote_currency": "CNY",
            "asset_subclass": "mutual_fund",
            "precision": 4,
        }

    def test_a_confirmed_equity_type_still_defaults_to_equity(self, monkeypatch):
        monkeypatch.setattr(funds, "fetch_latest", lambda code: dict(_QUOTE))
        monkeypatch.setattr(
            funds,
            "_get_json",
            lambda url: _search_payload("000000", "股票型", "001", "测试股票基金B"),
        )
        facts = funds.fetch_facts("000000")
        assert facts["fund_type"] == {"raw": "股票型", "family": "equity", "code": "001"}
        assert facts["asset_class"] == "equity"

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

    def test_store_create_forces_mutual_fund_wrapper_for_cn_fund(self, db_isolated):
        from backend.db.instrument_store import InstrumentStore

        inst = InstrumentStore().create(
            {
                "symbol": "009690",
                "name": "测试基金C",
                "asset_class": "equity",
                "asset_subclass": "stock",
                "quote_currency": "USD",
                "price_source": "cn_fund",
                "price_source_id": "009690",
            }
        )
        assert inst["asset_subclass"] == "mutual_fund"
        assert inst["quote_currency"] == "CNY"

    def test_bare_six_digit_code_auto_resolves_a_new_otc_fund(self, db_isolated, monkeypatch):
        from backend.services import instruments as instruments_service
        from backend.services.instruments import resolve_instrument

        monkeypatch.setattr(instruments_service, "_resolve_yahoo", lambda _q: None)
        monkeypatch.setattr(instruments_service, "_resolve_coingecko", lambda _q: None)
        monkeypatch.setattr(funds, "fetch_latest", lambda code: dict(_QUOTE))
        monkeypatch.setattr(funds, "lookup_name", lambda code: "测试基金C")

        inst, created = resolve_instrument("009690")

        assert created is True
        assert inst["symbol"] == "009690"
        assert inst["name"] == "测试基金C"
        assert inst["price_source"] == "cn_fund"
        assert inst["price_source_id"] == "009690"
        assert inst["asset_class"] == "equity"
        assert inst["asset_subclass"] == "mutual_fund"
        assert inst["quote_currency"] == "CNY"

        again, created_again = resolve_instrument("009690")
        assert created_again is False
        assert again["id"] == inst["id"]

    def test_new_bond_fund_defaults_to_bond_and_explicit_class_wins(self, db_isolated, monkeypatch):
        from backend.services import instruments as instruments_service
        from backend.services.instruments import resolve_instrument

        monkeypatch.setattr(instruments_service, "_resolve_yahoo", lambda _q: None)
        monkeypatch.setattr(instruments_service, "_resolve_coingecko", lambda _q: None)
        monkeypatch.setattr(funds, "fetch_latest", lambda code: dict(_QUOTE))
        monkeypatch.setattr(funds, "_get_json", lambda url: _search_payload("000000"))

        inst, created = resolve_instrument("000000")

        assert created is True
        assert inst["asset_class"] == "bond"
        assert inst["asset_subclass"] == "mutual_fund"
        assert inst["quote_currency"] == "CNY"
        assert inst["name"] == "测试债券基金A"

        monkeypatch.setattr(
            funds,
            "_get_json",
            lambda url: _search_payload("100002", "债券型-混合一级", "003", "测试债券基金B"),
        )
        explicit, created_explicit = resolve_instrument("100002", asset_class="equity")

        assert created_explicit is True
        assert explicit["asset_class"] == "equity"
        assert explicit["asset_subclass"] == "mutual_fund"

    def test_existing_fund_keeps_its_declared_class_when_the_type_now_says_bond(
        self, db_isolated, monkeypatch
    ):
        from backend.db.instrument_store import InstrumentStore
        from backend.services import instruments as instruments_service
        from backend.services.instruments import resolve_instrument

        store = InstrumentStore()
        old = store.create(
            {
                "symbol": "100003",
                "name": "测试基金D",
                "asset_class": "equity",
                "asset_subclass": "mutual_fund",
                "quote_currency": "CNY",
                "price_source": "cn_fund",
                "price_source_id": "100003",
            }
        )
        monkeypatch.setattr(instruments_service, "_resolve_yahoo", lambda _q: None)
        monkeypatch.setattr(instruments_service, "_resolve_coingecko", lambda _q: None)
        monkeypatch.setattr(funds, "fetch_latest", lambda code: dict(_QUOTE))
        monkeypatch.setattr(
            funds,
            "_get_json",
            lambda url: _search_payload("100003", "债券型-混合二级", "003", "测试债券基金D"),
        )

        inst, created = resolve_instrument("100003")

        assert created is False
        assert inst["id"] == old["id"]
        assert inst["asset_class"] == "equity"

    def test_yahoo_confirmed_stock_keeps_priority_over_fund_fallback(
        self, db_isolated, monkeypatch
    ):
        from backend.services import instruments as instruments_service
        from backend.services.instruments import resolve_instrument

        stock = {
            "symbol": "000001",
            "name": "示例银行",
            "asset_class": "equity",
            "asset_subclass": "stock",
            "quote_currency": "CNY",
            "price_source": "yahoo",
            "price_source_id": "000001.SZ",
            "precision": 4,
            "identifiers": {},
        }
        monkeypatch.setattr(instruments_service, "_resolve_yahoo", lambda _q: dict(stock))
        monkeypatch.setattr(instruments_service, "_resolve_coingecko", lambda _q: None)
        monkeypatch.setattr(
            funds,
            "fetch_facts",
            lambda _code: (_ for _ in ()).throw(AssertionError("fund lookup must not run")),
        )

        inst, created = resolve_instrument("000001")

        assert created is True
        assert inst["price_source"] == "yahoo"
        assert inst["asset_subclass"] == "stock"

    @pytest.mark.parametrize(
        "hint",
        [{"asset_subclass": "mutual_fund"}, {"price_source": "cn_fund"}],
    )
    def test_explicit_fund_hint_uses_cn_fund_even_when_yahoo_knows_the_code(
        self, db_isolated, monkeypatch, hint
    ):
        from backend.services import instruments as instruments_service
        from backend.services.instruments import resolve_instrument

        monkeypatch.setattr(
            instruments_service,
            "_resolve_yahoo",
            lambda _q: (_ for _ in ()).throw(AssertionError("fund hint must skip Yahoo")),
        )
        monkeypatch.setattr(funds, "fetch_latest", lambda code: dict(_QUOTE))
        monkeypatch.setattr(funds, "lookup_name", lambda code: "测试基金C")

        inst, created = resolve_instrument("009690", **hint)

        assert created is True
        assert inst["price_source"] == "cn_fund"
        assert inst["asset_subclass"] == "mutual_fund"
        assert inst["quote_currency"] == "CNY"

    def test_rebinding_plain_wrapper_to_cn_fund_sets_mutual_fund(self, db_isolated, monkeypatch):
        from backend.db.instrument_store import InstrumentStore
        from backend.services.instruments import update_instrument

        old = InstrumentStore().create(
            {
                "symbol": "009690",
                "name": "测试基金C",
                "asset_class": "equity",
                "asset_subclass": "stock",
                "quote_currency": "CNY",
                "price_source": "manual",
                "manual_price": 1.3652,
            }
        )
        assert old["asset_subclass"] == "stock"
        monkeypatch.setattr(funds, "fetch_latest", lambda code: dict(_QUOTE))

        result = update_instrument(
            old["id"], {"price_source": "cn_fund", "price_source_id": "009690"}
        )

        assert result["ok"] is True
        assert result["instrument"]["asset_subclass"] == "mutual_fund"
        assert result["instrument"]["price_source"] == "cn_fund"
        assert result["instrument"]["quote_currency"] == "CNY"

    def test_cn_fund_update_cannot_override_wrapper_back_to_stock(self, db_isolated, monkeypatch):
        from backend.db.instrument_store import InstrumentStore
        from backend.services.instruments import update_instrument

        old = InstrumentStore().create(
            {
                "symbol": "009690",
                "name": "测试基金C",
                "asset_class": "equity",
                "asset_subclass": "mutual_fund",
                "quote_currency": "CNY",
                "price_source": "cn_fund",
                "price_source_id": "009690",
            }
        )
        monkeypatch.setattr(funds, "fetch_latest", lambda code: dict(_QUOTE))

        result = update_instrument(old["id"], {"asset_subclass": "stock"})

        assert result["ok"] is True
        assert result["instrument"]["asset_subclass"] == "mutual_fund"

    def test_rebinding_a_cn_fund_to_another_code_drops_the_old_lookthrough(
        self, db_isolated, monkeypatch
    ):
        from backend.db.instrument_store import InstrumentStore
        from backend.services.instruments import update_instrument

        store = InstrumentStore()
        old = store.create(_cn_fund_row("100004"))
        part = _cn_lookthrough_part()
        manual_map = [{"weight": 1.0, "sector": "Technology", "region": "China", "label": "ACME"}]
        store.update_by_id(old["id"], {"lookthrough": part, "constituents": manual_map})
        monkeypatch.setattr(funds, "fetch_latest", lambda code: dict(_QUOTE))
        monkeypatch.setattr(funds, "lookup_name", lambda code: "测试基金E")

        result = update_instrument(old["id"], {"price_source_id": "100005"})

        assert result["ok"] is True
        stored = store.find_by_id(old["id"])
        assert stored["price_source"] == "cn_fund"
        assert stored["price_source_id"] == "100005"
        assert stored.get("lookthrough") is None
        assert stored["constituents"] == manual_map  # a person's own map is never touched
        assert stored["asset_class"] == "equity"
        assert stored["asset_subclass"] == "mutual_fund"

    def test_rebinding_a_cn_fund_to_yahoo_drops_the_old_lookthrough(self, db_isolated, monkeypatch):
        from backend.db.instrument_store import InstrumentStore
        from backend.services import instruments as instruments_service
        from backend.services import prices
        from backend.services.instruments import update_instrument

        store = InstrumentStore()
        old = store.create(_cn_fund_row("100006"))
        store.update_by_id(old["id"], {"lookthrough": _cn_lookthrough_part()})
        monkeypatch.setattr(
            instruments_service,
            "_resolve_yahoo",
            lambda _id: {
                "symbol": "ACMY",
                "name": "ACME ETF",
                "asset_class": "equity",
                "asset_subclass": "etf",
                "quote_currency": "USD",
                "price_source": "yahoo",
                "price_source_id": "ACMY",
                "precision": 4,
                "identifiers": {},
            },
        )
        monkeypatch.setattr(prices, "backfill_history", lambda _id: 0)

        result = update_instrument(old["id"], {"price_source": "yahoo", "price_source_id": "ACMY"})

        assert result["ok"] is True
        stored = store.find_by_id(old["id"])
        assert stored["price_source"] == "yahoo"
        assert stored["price_source_id"] == "ACMY"
        assert stored["quote_currency"] == "USD"
        assert stored.get("lookthrough") is None

    def test_quote_currency_only_change_keeps_the_lookthrough(self, db_isolated):
        from backend.db.instrument_store import InstrumentStore
        from backend.services.instruments import update_instrument

        store = InstrumentStore()
        old = store.create(
            {
                "symbol": "ACMEQ",
                "name": "ACME ETF",
                "asset_class": "equity",
                "asset_subclass": "etf",
                "quote_currency": "USD",
                "price_source": "yahoo",
                "price_source_id": "ACMEQ",
            }
        )
        part = {
            "source": "yahoo",
            "fetched_at": "2026-01-01T00:00:00+00:00",
            "skipped": None,
            "sectors": [{"name": "Technology", "weight": 1.0}],
            "holdings": [],
        }
        store.update_by_id(old["id"], {"lookthrough": part})

        result = update_instrument(old["id"], {"quote_currency": "EUR"})

        assert result["ok"] is True
        stored = store.find_by_id(old["id"])
        assert stored["quote_currency"] == "EUR"
        assert stored["lookthrough"] == part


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
