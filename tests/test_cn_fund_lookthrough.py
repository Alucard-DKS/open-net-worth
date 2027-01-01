"""China OTC fund look-through (flag `fund_lookthrough`): the disclosed asset allocation, raw
industry split, top holdings, the one write and the refresh seam.

Offline: every fixture is synthetic — ACME securities, codes 100001/100002, made-up weights and
shapes copied from the public vendor responses (pingzhongdata JS, HYPZ JSON, jjcc JS+HTML).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from backend.db.instrument_store import InstrumentStore
from backend.services import cn_fund_lookthrough as cfl
from backend.services import cn_fund_nav as funds
from backend.services import fund_lookthrough as flt

NOW = datetime(2027, 1, 2, 9, 0, tzinfo=timezone.utc)

MIXED_TYPE = {"raw": "混合型-灵活", "family": "hybrid", "code": "002"}
BOND_TYPE = {"raw": "债券型-混合二级", "family": "bond", "code": "003"}
MONEY_TYPE = {"raw": "货币型-普通货币", "family": "money", "code": "005"}
FOF_TYPE = {"raw": "FOF-进取型", "family": "fof", "code": "002"}


# ── Synthetic vendor fixtures ────────────────────────────────────────────────────────────


def _pingzhong(
    eq=(10.0, 23.09),
    bond=(20.0, 107.03),
    cash=(1.0, 0.5),
    net=(5.0, 12.5),
    cats=("2026-06-30", "2026-09-30"),
):
    def series(name, values, kind=None):
        return {"name": name, "type": kind, "data": list(values), "yAxis": 0}

    obj = {
        "series": [
            series("股票占净比", eq),
            series("债券占净比", bond),
            series("现金占净比", cash),
            series("净资产", net, "line"),
        ],
        "categories": list(cats),
    }
    return (
        "/* banner */var Data_netWorthTrend = [1,2];var Data_assetAllocation = "
        + json.dumps(obj, ensure_ascii=False)
        + ";"
    )


MIXED_ALLOC = _pingzhong()
CURRENCY_ONLY = (
    "var Data_assetAllocationCurrency = "
    + json.dumps(
        {
            "series": [{"name": "股票占净比", "data": [99.0]}, {"name": "净资产", "data": [1.0]}],
            "categories": ["2026-09-30"],
        }
    )
    + ";"
)


def _hypz(rows, *, as_of="2026-09-30", err=0, total=0):
    return {
        "ErrCode": err,
        "TotalCount": total,
        "Data": {
            "QuarterInfos": [
                {
                    "Quarter": 3,
                    "JZRQ": as_of,
                    "HYPZInfo": [{"FSRQ": as_of, "HYMC": name, "ZJZBL": pct} for name, pct in rows],
                }
            ]
        },
    }


HYPZ_NORMAL = _hypz([("制造业", "45.09"), ("金融业", "12.50"), ("采矿业", "0.0")])

_DEFAULT_HEADERS = [
    "序号",
    "股票代码",
    "股票名称",
    "最新价",
    "涨跌幅",
    "相关资讯",
    "占净值<br />比例",
    "持股数（万股）",
    "持仓市值（万元）",
]


def _table(as_of, rows, headers=None):
    headers = headers or _DEFAULT_HEADERS
    h4 = (
        "<h4 class='t'><label class='left'><a href='#'>ACME Fund</a>"
        "&nbsp;&nbsp;2026年3季度股票投资明细</label>"
        "<label class='right'>来源：天天基金&nbsp;&nbsp;截止至："
        f"<font class='px12'>{as_of}</font></label></h4>"
    )
    head = "<thead><tr>" + "".join(f"<th>{cell}</th>" for cell in headers) + "</tr></thead>"
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return f"<div class='boxitem'>{h4}<table class='w782 comm'>{head}<tbody>{body}</tbody></table></div>"


def _jjcc(tables, *, curyear=2026):
    content = "".join(tables)
    return (
        "var apidata={ content:"
        + json.dumps(content, ensure_ascii=False)
        + f",arryear:[{curyear},2025],curyear:{curyear}}};"
    )


_JJCC_ROWS = [
    ("1", "600519", "ACME 白酒", "--", "--", "详情", "6.37%", "1.00", "100.00"),
    ("2", "000001", "ACME 银行", "--", "--", "详情", "3.50%", "2.00", "80.00"),
    ("3", "300750", "ACME 电池", "--", "--", "详情", "2.50%", "0.50", "50.00"),
    ("4", "00700", "ACME 港股", "--", "--", "详情", "1.20%", "1.00", "30.00"),
    ("5", "NVDA", "ACME &amp; Co", "--", "--", "详情", "1.00%", "1.00", "20.00"),
    ("6", "BRK.B", "ACME 控股", "--", "--", "详情", "0.80%", "1.00", "10.00"),
    ("7", "830799", "ACME 北交所", "--", "--", "详情", "0.60%", "1.00", "9.00"),
    ("8", "1234567", "ACME 坏代码", "--", "--", "详情", "0.50%", "1.00", "8.00"),
    ("9", "ACME$", "ACME 坏代码二", "--", "--", "详情", "0.40%", "1.00", "7.00"),
    ("10", "002594", "ACME 深市", "--", "--", "详情", "0.30%", "1.00", "6.00"),
    ("11", "900901", "ACME B股", "--", "--", "详情", "0.20%", "1.00", "5.00"),
]
JJCC_NORMAL = _jjcc([_table("2026-09-30", _JJCC_ROWS)])

FULL_RAW = {
    "fund_type": MIXED_TYPE,
    "asset_allocation": cfl.parse_asset_allocation(MIXED_ALLOC),
    "industry": cfl.parse_industry(HYPZ_NORMAL, "2026-09-30"),
    "top_holdings": cfl.parse_top_holdings(JJCC_NORMAL, "2026-09-30"),
}
OLD_AT = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _old_part(at=OLD_AT):
    return cfl.parse(FULL_RAW, now=at)


@pytest.fixture(autouse=True)
def _clear_caches():
    funds.clear_cache()
    cfl.clear_cache()
    yield
    funds.clear_cache()
    cfl.clear_cache()


# ── Asset allocation ─────────────────────────────────────────────────────────────────────


def test_asset_allocation_reads_the_latest_period_as_nav_weights():
    result = cfl.parse_asset_allocation(MIXED_ALLOC)
    assert result["status"] == "ok"
    mix = result["asset_mix"]
    assert mix == {
        "basis": "nav",
        "as_of": "2026-09-30",
        "weights": {"equity": 0.2309, "bond": 1.0703, "cash": 0.005},
        "gross": 1.3062,
        "leveraged": True,
        "other": -0.3062,
        "net_assets_billion": 12.5,
    }


def test_exact_variable_name_never_reads_the_currency_twin():
    assert cfl.parse_asset_allocation(CURRENCY_ONLY)["status"] == "missing"
    twin_first = CURRENCY_ONLY + MIXED_ALLOC
    result = cfl.parse_asset_allocation(twin_first)
    assert result["status"] == "ok"
    assert result["asset_mix"]["weights"]["equity"] == 0.2309


@pytest.mark.parametrize(
    "text",
    [
        "var Data_assetAllocation = {not json",
        _pingzhong(eq=(-5.0, -5.0)),
        _pingzhong(cash=("--", "--")),
        _pingzhong(bond=(20.0, "NaN")),
        "var Data_assetAllocation = "
        + json.dumps(
            {"series": [{"name": "股票占净比", "data": ["--"]}], "categories": ["2026-09-30"]}
        ),
        "var Data_assetAllocation = "
        + json.dumps(
            {"series": [{"name": "股票占净比", "data": []}], "categories": ["2026-09-30"]}
        ),
    ],
)
def test_bad_or_negative_allocation_is_invalid_not_zero(text):
    assert cfl.parse_asset_allocation(text)["status"] == "invalid"


def test_a_single_absent_asset_series_is_recorded_as_zero_not_a_failure():
    # The vendor omitting one series must not wedge the fund; the 0.8 coverage threshold in
    # the exposure rules is what decides whether such a partial mix is usable.
    text = "var Data_assetAllocation = " + json.dumps(
        {"series": [{"name": "股票占净比", "data": [10.0]}], "categories": ["2026-09-30"]}
    )
    result = cfl.parse_asset_allocation(text)
    assert result["status"] == "ok"
    mix = result["asset_mix"]
    assert mix["weights"] == {"equity": 0.1, "bond": 0.0, "cash": 0.0}
    assert mix["gross"] == 0.1
    assert mix["leveraged"] is False
    assert mix["other"] == 0.9
    assert mix["net_assets_billion"] is None


def test_missing_allocation_is_reported_separately_from_invalid():
    assert cfl.parse_asset_allocation("var Data_netWorthTrend = [];")["status"] == "missing"
    assert (
        cfl.parse_asset_allocation(
            "var Data_assetAllocation = " + json.dumps({"series": [], "categories": []})
        )["status"]
        == "missing"
    )
    # A variable that carries periods but no asset series has no allocation to report.
    assert (
        cfl.parse_asset_allocation(
            "var Data_assetAllocation = " + json.dumps({"series": [], "categories": ["2026-09-30"]})
        )["status"]
        == "missing"
    )


def test_latest_category_is_picked_even_when_unsorted_and_nav_is_optional():
    text = _pingzhong(
        eq=(23.09, 10.0),
        bond=(107.03, 20.0),
        cash=(0.5, 1.0),
        net=("--", "--"),
        cats=("2026-09-30", "2026-06-30"),
    )
    mix = cfl.parse_asset_allocation(text)["asset_mix"]
    assert mix["as_of"] == "2026-09-30"
    assert mix["weights"] == {"equity": 0.2309, "bond": 1.0703, "cash": 0.005}
    assert mix["net_assets_billion"] is None


@pytest.mark.parametrize(
    "eq,bond,cash",
    [(23.09, 107.03, 0.5), (0.0, 140.0, 5.0), (60.0, 0.0, 5.0), (100.0, 0.0, 0.0)],
)
def test_asset_mix_weight_invariants(eq, bond, cash):
    mix = cfl.parse_asset_allocation(_pingzhong(eq=(eq, eq), bond=(bond, bond), cash=(cash, cash)))[
        "asset_mix"
    ]
    weights = mix["weights"]
    assert set(weights) == {"equity", "bond", "cash"}
    assert sum(weights.values()) == pytest.approx(mix["gross"], abs=1e-9)
    assert mix["other"] == pytest.approx(1.0 - mix["gross"], abs=1e-9)
    assert mix["leveraged"] is (mix["gross"] > 1.0)


def test_a_leveraged_bond_fund_keeps_its_raw_above_one_weights():
    mix = cfl.parse_asset_allocation(_pingzhong(eq=(0.0, 5.0), bond=(0.0, 140.0), cash=(0.0, 5.0)))[
        "asset_mix"
    ]
    assert mix["weights"] == {"equity": 0.05, "bond": 1.4, "cash": 0.05}
    assert mix["gross"] == 1.5
    assert mix["leveraged"] is True
    assert mix["other"] == -0.5


# ── Fund type and default economic class ────────────────────────────────────────────────


@pytest.mark.parametrize(
    "ftype,fundtype,family",
    [
        ("混合型-灵活", "002", "hybrid"),
        ("债券型-混合二级", "003", "bond"),
        ("指数型-海外股票", "007", "qdii"),
        ("FOF-进取型", "002", "fof"),
        ("货币型-普通货币", "005", "money"),
        ("股票型", "001", "equity"),
        ("QDII-普通股票", "007", "qdii"),
        ("指数型-股票", "", "index"),
        ("另类投资", "999", "other"),
    ],
)
def test_fund_type_family_comes_from_ftype_and_the_vendor_code(ftype, fundtype, family):
    got = funds.classify_fund_type(ftype, fundtype)
    assert got == {"raw": ftype, "family": family, "code": fundtype}


def test_only_an_explicit_bond_family_defaults_to_bond():
    assert funds.default_asset_class(funds.classify_fund_type("债券型-混合二级", "003")) == "bond"
    for ftype, code in (
        ("股票型", "001"),
        ("混合型-灵活", "002"),
        ("指数型-股票", "006"),
        ("QDII-普通股票", "007"),
        ("FOF-进取型", "002"),
        ("货币型-普通货币", "005"),
        ("另类投资", "999"),
    ):
        assert funds.default_asset_class(funds.classify_fund_type(ftype, code)) == "equity"


def test_fund_type_reads_the_confirmed_search_row(monkeypatch):
    monkeypatch.setattr(
        cfl,
        "lookup_fund_profile",
        lambda code: {"name": "ACME 债基", "ftype": "债券型-混合二级", "fundtype": "003"},
    )
    assert cfl._fund_type("100001") == {
        "raw": "债券型-混合二级",
        "family": "bond",
        "code": "003",
    }


def test_fund_type_cleans_vendor_text_even_from_an_unclean_profile(monkeypatch):
    monkeypatch.setattr(
        cfl,
        "lookup_fund_profile",
        lambda code: {
            "name": "ACME\r\n债基",
            "ftype": "债券型-混合二级\n\x07" + "y" * 200,
            "fundtype": "003\n\x07",
        },
    )
    got = cfl._fund_type("100001")
    assert got["family"] == "bond"
    assert got["code"] == "003"
    assert got["raw"].startswith("债券型-混合二级")
    assert len(got["raw"]) <= 120
    assert "\n" not in got["raw"] and "\r" not in got["raw"] and "\x07" not in got["raw"]


def test_fund_type_is_unknown_when_the_search_endpoint_fails(monkeypatch):
    def boom(code):
        raise OSError("offline")

    monkeypatch.setattr(cfl, "lookup_fund_profile", boom)
    assert cfl._fund_type("100001") is None


# ── skip classification and the full part ───────────────────────────────────────────────


@pytest.mark.parametrize("fund_type,reason", [(MONEY_TYPE, "money_market_fund"), (FOF_TYPE, "fof")])
def test_money_and_fof_skip_even_if_an_allocation_is_supplied(fund_type, reason):
    part = cfl.parse(
        {"fund_type": fund_type, "asset_allocation": {"status": "ok", "asset_mix": {"as_of": "x"}}},
        now=NOW,
    )
    assert part["skipped"] == reason
    assert part["source"] == "eastmoney_fund"
    assert part["as_of"] is None
    assert "asset_mix" not in part
    assert part["sectors"] == [] and part["holdings"] == []
    assert part["warnings"] == []


def test_no_asset_mix_is_a_skip_not_a_failure():
    part = cfl.parse({"fund_type": MIXED_TYPE, "asset_allocation": {"status": "missing"}}, now=NOW)
    assert part["skipped"] == "no_asset_mix"
    assert "asset_mix" not in part
    assert part["coverage"] == {}


def test_invalid_allocation_makes_parse_refuse_the_whole_part():
    assert (
        cfl.parse({"fund_type": MIXED_TYPE, "asset_allocation": {"status": "invalid"}}, now=NOW)
        is None
    )


def test_normal_mixed_fund_builds_mix_industry_and_top_holdings():
    part = cfl.parse(FULL_RAW, now=NOW)
    assert part["source"] == "eastmoney_fund"
    assert part["fetched_at"] == "2027-01-02T09:00:00+00:00"
    assert part["as_of"] == "2026-09-30"
    assert part["fund_type"] == MIXED_TYPE
    assert part["skipped"] is None and part["warnings"] == []
    assert part["asset_mix"] == cfl.parse_asset_allocation(MIXED_ALLOC)["asset_mix"]
    assert part["industry"] == {
        "as_of": "2026-09-30",
        "taxonomy": "cn_industry_raw",
        "rows": [{"name": "制造业", "weight": 0.4509}, {"name": "金融业", "weight": 0.125}],
    }
    assert part["top_holdings_as_of"] == "2026-09-30"
    assert part["top_holdings_kind"] == "top10"
    assert part["top_holdings_covered"] == 0.1647
    assert part["top_holdings"][0] == {
        "symbol": "600519",
        "market": "SH",
        "name": "ACME 白酒",
        "weight": 0.0637,
    }
    assert part["coverage"] == {
        "asset_known": 1.3062,
        "undisclosed": 0.0,
        "industry": 0.5759,
        "holdings": 0.1647,
    }
    # Matrix-only fields stay empty: CN disclosures never feed Yahoo sectors/holdings readers.
    assert part["sectors"] == [] and part["holdings"] == []


def test_qdii_or_feeder_low_coverage_is_not_structurally_skipped():
    low = _pingzhong(eq=(60.0, 60.0), bond=(0.0, 0.0), cash=(5.0, 5.0))
    raw = {
        "fund_type": {"raw": "指数型-海外股票", "family": "qdii", "code": "007"},
        "asset_allocation": cfl.parse_asset_allocation(low),
        "industry": {"status": "unavailable"},
        "top_holdings": {"status": "stale"},
    }
    part = cfl.parse(raw, now=NOW)
    assert part["skipped"] is None
    assert part["asset_mix"]["weights"] == {"equity": 0.6, "bond": 0.0, "cash": 0.05}
    assert part["asset_mix"]["gross"] == 0.65
    assert part["coverage"] == {"asset_known": 0.65, "undisclosed": 0.35}
    assert part["warnings"] == ["industry_unavailable", "holdings_stale"]


def test_stale_holdings_and_missing_industry_are_omitted_with_warnings():
    raw = {
        "fund_type": MIXED_TYPE,
        "asset_allocation": cfl.parse_asset_allocation(MIXED_ALLOC),
        "industry": {"status": "unavailable"},
        "top_holdings": {"status": "stale"},
    }
    part = cfl.parse(raw, now=NOW)
    assert "industry" not in part and "top_holdings" not in part
    assert "top_holdings_as_of" not in part and "top_holdings_covered" not in part
    assert part["warnings"] == ["industry_unavailable", "holdings_stale"]
    assert part["coverage"] == {"asset_known": 1.3062, "undisclosed": 0.0}


def test_unavailable_holdings_gets_its_own_warning():
    raw = {
        "fund_type": MIXED_TYPE,
        "asset_allocation": cfl.parse_asset_allocation(MIXED_ALLOC),
        "industry": cfl.parse_industry(HYPZ_NORMAL, "2026-09-30"),
        "top_holdings": {"status": "unavailable"},
    }
    part = cfl.parse(raw, now=NOW)
    assert part["warnings"] == ["holdings_unavailable"]
    assert "industry" in part and "top_holdings" not in part


# ── Industry (HYPZ) ─────────────────────────────────────────────────────────────────────


def test_industry_takes_only_the_matching_report_period_and_drops_zero_rows():
    payload = {
        "ErrCode": 0,
        "TotalCount": 0,  # the vendor sends 0 even with rows: never treat it as "no data"
        "Data": {
            "QuarterInfos": [
                {
                    "Quarter": 3,
                    "JZRQ": "2026-09-30",
                    "HYPZInfo": [
                        {"FSRQ": "2026-09-30", "HYMC": "制造业", "ZJZBL": "45.09"},
                        {"FSRQ": "2026-09-30", "HYMC": "采矿业", "ZJZBL": "0.0"},
                    ],
                },
                {
                    "Quarter": 2,
                    "JZRQ": "2026-06-30",
                    "HYPZInfo": [{"FSRQ": "2026-06-30", "HYMC": "金融业", "ZJZBL": "99.0"}],
                },
                {
                    "Quarter": 1,
                    "JZRQ": "2026-03-31",
                    "HYPZInfo": [
                        {"FSRQ": "2026-03-31", "HYMC": "制造业", "ZJZBL": "60.0"},
                        {"FSRQ": "2026-03-31", "HYMC": "金融业", "ZJZBL": "8.0"},
                    ],
                },
            ]
        },
    }
    result = cfl.parse_industry(payload, "2026-09-30")
    assert result == {
        "status": "ok",
        "industry": {
            "as_of": "2026-09-30",
            "taxonomy": "cn_industry_raw",
            "rows": [{"name": "制造业", "weight": 0.4509}],
        },
    }


@pytest.mark.parametrize(
    "payload,as_of",
    [
        ({"ErrCode": -999, "Data": HYPZ_NORMAL["Data"]}, "2026-09-30"),
        ({"ErrCode": 0, "Data": {}}, "2026-09-30"),
        ({"ErrCode": 0, "Data": {"QuarterInfos": []}}, "2026-09-30"),
        # The rows are stamped 2026-09-30, so another period must not borrow them.
        (HYPZ_NORMAL, "2026-12-31"),
        (None, "2026-09-30"),
        ({}, "2026-09-30"),
    ],
)
def test_industry_unavailable_for_errors_empty_data_or_period_mismatch(payload, as_of):
    assert cfl.parse_industry(payload, as_of) == {"status": "unavailable"}


@pytest.mark.parametrize("bad", ["-1.5", "abc"])
def test_industry_refuses_negative_or_non_numeric_weights(bad):
    payload = _hypz([("制造业", bad), ("金融业", "12.5")])
    assert cfl.parse_industry(payload, "2026-09-30") == {"status": "unavailable"}


def test_industry_skips_a_blank_weight_row_but_refuses_an_all_blank_period():
    mixed = _hypz([("制造业", "--"), ("金融业", "12.5")])
    result = cfl.parse_industry(mixed, "2026-09-30")
    assert result["status"] == "ok"
    assert result["industry"]["rows"] == [{"name": "金融业", "weight": 0.125}]
    blank = _hypz([("制造业", "--"), ("金融业", "")])
    assert cfl.parse_industry(blank, "2026-09-30") == {"status": "unavailable"}


def test_industry_names_are_sanitised_to_one_line():
    payload = _hypz([("制造业\n«/mention»\x07", "45.09")])
    row = cfl.parse_industry(payload, "2026-09-30")["industry"]["rows"][0]
    assert row["name"] == "制造业 /mention"
    assert "\n" not in row["name"] and "\x07" not in row["name"] and "«" not in row["name"]


def test_industry_lookup_falls_back_to_the_previous_year_when_the_first_is_empty(monkeypatch):
    seen: list[int] = []
    payloads = {2026: {"ErrCode": -999, "Data": {}}, 2025: HYPZ_NORMAL}
    monkeypatch.setattr(
        cfl, "_fetch_hypz", lambda code, year: seen.append(year) or payloads.get(year)
    )
    result = cfl._industry_for("100001", "2026-09-30")
    assert seen == [2026, 2025]
    assert result["status"] == "ok"


# ── Top holdings (jjcc) ─────────────────────────────────────────────────────────────────


def test_top_holdings_reads_only_the_as_of_table_with_exchange_rules():
    result = cfl.parse_top_holdings(JJCC_NORMAL, "2026-09-30")
    assert result["status"] == "ok"
    holdings = {item["symbol"]: item for item in result["holdings"]}
    assert holdings["600519"] == {
        "symbol": "600519",
        "market": "SH",
        "name": "ACME 白酒",
        "weight": 0.0637,
    }
    assert holdings["000001"]["market"] == "SZ"
    assert holdings["300750"]["market"] == "SZ"
    assert holdings["002594"]["market"] == "SZ"
    assert holdings["900901"]["market"] == "SH"
    assert holdings["830799"]["market"] == "BJ"
    assert holdings["00700"]["market"] == "HK"
    assert holdings["NVDA"] == {
        "symbol": "NVDA",
        "market": "US",
        "name": "ACME & Co",  # the HTML entity is decoded once
        "weight": 0.01,
    }
    assert holdings["BRK.B"]["market"] == "US"
    # Unknown code shapes are dropped rather than assigned an invented exchange.
    assert "1234567" not in holdings and "ACME$" not in holdings
    assert result["covered"] == 0.1647
    assert [item["symbol"] for item in result["holdings"]][:3] == ["600519", "000001", "300750"]


def test_top_holdings_picks_the_report_period_not_curyear_or_the_older_table():
    older = _table(
        "2026-06-30",
        [("1", "600519", "ACME 旧表", "--", "--", "详情", "50.00%", "1.00", "1.00")],
    )
    newer = _table(
        "2026-09-30",
        [("1", "000001", "ACME 新表", "--", "--", "详情", "3.00%", "1.00", "1.00")],
    )
    # curyear is untrusted vendor metadata; only the table's own stamp speaks.
    text = _jjcc([older, newer], curyear=2030)
    result = cfl.parse_top_holdings(text, "2026-09-30")
    assert [item["name"] for item in result["holdings"]] == ["ACME 新表"]
    assert result["covered"] == 0.03


def test_top_holdings_rejects_an_older_table_as_stale():
    older = _table(
        "2026-06-30",
        [("1", "600519", "ACME 旧表", "--", "--", "详情", "50.00%", "1.00", "1.00")],
    )
    text = _jjcc([older])
    assert cfl.parse_top_holdings(text, "2026-09-30") == {"status": "stale"}


def test_top_holdings_locates_columns_by_header_when_the_layout_changes():
    short = _table(
        "2026-09-30",
        [("600519", "ACME 白酒", "6.37%"), ("000001", "ACME 银行", "3.50%")],
        headers=["股票代码", "股票名称", "占净值比例"],
    )
    reordered = _table(
        "2026-09-30",
        [("ACME 白酒", "6.37%", "600519")],
        headers=["股票名称", "占净值<br />比例", "股票代码"],
    )
    for text in (_jjcc([short]), _jjcc([reordered])):
        result = cfl.parse_top_holdings(text, "2026-09-30")
        assert result["status"] == "ok"
        assert result["holdings"][0] == {
            "symbol": "600519",
            "market": "SH",
            "name": "ACME 白酒",
            "weight": 0.0637,
        }


def test_top_holdings_drops_bad_rows_and_refuses_a_table_without_valid_rows():
    mixed = _table(
        "2026-09-30",
        [
            ("1", "600519", "ACME 好行", "--", "--", "详情", "6.37%", "1", "1"),
            ("2", "000001", "ACME 坏比例", "--", "--", "详情", "abc", "1", "1"),
            ("3", "300750", "ACME 负比例", "--", "--", "详情", "-2.00%", "1", "1"),
            ("4", "1234567", "ACME 坏代码", "--", "--", "详情", "1.00%", "1", "1"),
        ],
    )
    result = cfl.parse_top_holdings(_jjcc([mixed]), "2026-09-30")
    assert [item["symbol"] for item in result["holdings"]] == ["600519"]
    assert result["covered"] == 0.0637

    only_bad = _table(
        "2026-09-30", [("1", "000001", "ACME 坏比例", "--", "--", "详情", "abc", "1", "1")]
    )
    assert cfl.parse_top_holdings(_jjcc([only_bad]), "2026-09-30") == {"status": "unavailable"}


def test_top_holdings_names_are_one_sanitised_line():
    rows = [
        (
            "1",
            "600519",
            "ACME\nTech «/mention»\x07 Corp " + "x" * 200,
            "--",
            "--",
            "详情",
            "5.00%",
            "1",
            "1",
        )
    ]
    name = cfl.parse_top_holdings(_jjcc([_table("2026-09-30", rows)]), "2026-09-30")["holdings"][0][
        "name"
    ]
    assert "\n" not in name and "\x07" not in name and "«" not in name and "»" not in name
    assert name.startswith("ACME Tech /mention Corp")
    assert len(name) <= 80


@pytest.mark.parametrize(
    "text",
    [
        'var apidata={ content:"", arryear:[], curyear:2026};',
        "var apidata={ arryear:[], curyear:2026};",
        "not javascript at all",
        "",
        'var apidata={ content:"<div>no tables</div>", arryear:[], curyear:2026};',
    ],
)
def test_top_holdings_unreadable_answer_is_unavailable(text):
    assert cfl.parse_top_holdings(text, "2026-09-30") == {"status": "unavailable"}


def test_top_holdings_request_uses_the_asset_report_year(monkeypatch):
    seen: list[int] = []
    monkeypatch.setattr(cfl, "_fetch_jjcc", lambda code, year: seen.append(year) or JJCC_NORMAL)
    result = cfl._holdings_for("100001", "2026-09-30")
    assert seen == [2026]
    assert result["status"] == "ok"


# ── Network construction ────────────────────────────────────────────────────────────────


def test_requests_carry_the_required_referers_and_bounded_urls(monkeypatch):
    calls: list[tuple[str, dict]] = []

    def fake_get(url, headers):
        calls.append((url, dict(headers)))
        if "HYPZ" in url:
            return json.dumps({"ErrCode": 0, "Data": {"QuarterInfos": []}})
        if "pingzhongdata" in url:
            return MIXED_ALLOC
        return JJCC_NORMAL

    monkeypatch.setattr(cfl, "_get_text", fake_get)
    assert cfl._fetch_pingzhong("100001") == MIXED_ALLOC
    assert cfl._fetch_hypz("100001", 2026) == {"ErrCode": 0, "Data": {"QuarterInfos": []}}
    assert cfl._fetch_jjcc("100001", 2026) == JJCC_NORMAL
    (ping_url, ping_headers), (hypz_url, hypz_headers), (jjcc_url, jjcc_headers) = calls
    assert ping_url == "https://fund.eastmoney.com/pingzhongdata/100001.js"
    assert ping_headers["Referer"] == "https://fund.eastmoney.com/100001.html"
    assert "OpenNetWorth" in ping_headers["User-Agent"]
    assert hypz_url == "https://api.fund.eastmoney.com/f10/HYPZ/?fundCode=100001&year=2026"
    assert hypz_headers["Referer"] == "https://fundf10.eastmoney.com/"
    assert jjcc_url == (
        "https://fundf10.eastmoney.com/FundArchivesDatas.aspx"
        "?type=jjcc&code=100001&topline=10&year=2026&month="
    )
    assert jjcc_headers["Referer"] == "https://fundf10.eastmoney.com/ccmx_100001.html"
    assert jjcc_headers["X-Requested-With"] == "XMLHttpRequest"


class _FakeResponse:
    def __init__(self, body: bytes, status: int = 200):
        self._body = body
        self.status = status

    def read(self, _n: int = -1) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_text_getter_has_its_own_2mb_ceiling_and_decodes_utf8(monkeypatch):
    monkeypatch.setattr(
        cfl,
        "pinned_urlopen",
        lambda url, headers, timeout: _FakeResponse("数据".encode("utf-8-sig")),
    )
    assert cfl._get_text("https://example.invalid/x", {}) == "数据"

    monkeypatch.setattr(
        cfl,
        "pinned_urlopen",
        lambda url, headers, timeout: _FakeResponse(b"x" * (cfl._MAX_TEXT_BYTES + 1)),
    )
    with pytest.raises(RuntimeError, match="too large"):
        cfl._get_text("https://example.invalid/x", {})

    monkeypatch.setattr(
        cfl, "pinned_urlopen", lambda url, headers, timeout: _FakeResponse(b"{}", status=500)
    )
    with pytest.raises(RuntimeError, match="HTTP 500"):
        cfl._get_text("https://example.invalid/x", {})


# ── Due cadence, write choke and refresh seam ───────────────────────────────────────────


def test_due_cadence_for_normal_skipped_and_fallback_parts():
    def part(days_ago, **extra):
        return {
            "lookthrough": {
                "fetched_at": (NOW - timedelta(days=days_ago)).isoformat(),
                **extra,
            }
        }

    assert not cfl._is_due(part(20), NOW)
    assert cfl._is_due(part(31), NOW)
    assert not cfl._is_due(part(10, skipped="money_market_fund"), NOW)
    assert cfl._is_due(part(31, skipped="money_market_fund"), NOW)
    assert not cfl._is_due(part(2, skipped="no_asset_mix"), NOW)
    assert cfl._is_due(part(4, skipped="no_asset_mix"), NOW)
    assert not cfl._is_due(part(2, warnings=["industry_unavailable"]), NOW)
    assert cfl._is_due(part(4, warnings=["industry_unavailable"]), NOW)
    assert cfl._is_due({}, NOW)
    assert cfl._is_due({"lookthrough": {}}, NOW)


@pytest.fixture
def store(db_isolated, monkeypatch):
    monkeypatch.setattr(cfl, "_FETCH_FAILURES", {})
    monkeypatch.setattr(flt, "_FETCH_FAILURES", {})
    return InstrumentStore()


def _cn_fund(store, code="100001", lookthrough=None, **extra):
    inst = store.create(
        {
            "symbol": code,
            "name": f"ACME Fund {code}",
            "asset_class": "equity",
            "quote_currency": "CNY",
            "price_source": "cn_fund",
            "price_source_id": code,
            **extra,
        }
    )
    if lookthrough is not None:
        inst = store.update_by_id(inst["id"], {"lookthrough": lookthrough})
    return inst


def _fake_sources(
    monkeypatch, *, pingzhong=MIXED_ALLOC, hypz=HYPZ_NORMAL, jjcc=JJCC_NORMAL, fund_type=MIXED_TYPE
):
    monkeypatch.setattr(cfl, "_fund_type", lambda code: fund_type)
    monkeypatch.setattr(cfl, "_fetch_pingzhong", lambda code: pingzhong)
    monkeypatch.setattr(cfl, "_fetch_hypz", lambda code, year: hypz)
    monkeypatch.setattr(cfl, "_fetch_jjcc", lambda code, year: jjcc)


def test_apply_only_accepts_the_eastmoney_source_on_a_cn_fund(store):
    cn = _cn_fund(store)
    yahoo = store.create(
        {
            "symbol": "ACME",
            "name": "ACME ETF",
            "asset_class": "equity",
            "asset_subclass": "etf",
            "quote_currency": "USD",
            "price_source": "yahoo",
            "price_source_id": "ACME",
        }
    )
    part = _old_part()
    with pytest.raises(ValueError):
        cfl.apply_lookthrough(cn["id"], {"source": "manual"})
    with pytest.raises(ValueError):
        cfl.apply_lookthrough(yahoo["id"], part)
    assert store.find_by_id(yahoo["id"]).get("lookthrough") is None

    updated = cfl.apply_lookthrough(cn["id"], part)
    assert updated["lookthrough"] == part
    assert updated["asset_class"] == "equity"
    assert updated["asset_subclass"] == "mutual_fund"
    assert updated["quote_currency"] == "CNY"
    assert updated["name"] == "ACME Fund 100001"


def test_the_yahoo_choke_also_accepts_the_cn_source_but_still_refuses_manual(store):
    cn = _cn_fund(store)
    flt.apply_lookthrough(cn["id"], _old_part())
    assert store.find_by_id(cn["id"])["lookthrough"]["source"] == "eastmoney_fund"
    with pytest.raises(ValueError):
        flt.apply_lookthrough(cn["id"], {"source": "manual", "sectors": []})


@pytest.mark.flags(fund_lookthrough=False)
def test_refresh_off_makes_no_request_and_leaves_the_row_untouched(store, monkeypatch):
    inst = _cn_fund(store)
    monkeypatch.setattr(cfl, "_fund_type", lambda code: pytest.fail("no type fetch while off"))
    monkeypatch.setattr(cfl, "_fetch_pingzhong", lambda code: pytest.fail("no fetch while off"))
    monkeypatch.setattr(cfl, "_fetch_hypz", lambda code, year: pytest.fail("no fetch while off"))
    monkeypatch.setattr(cfl, "_fetch_jjcc", lambda code, year: pytest.fail("no fetch while off"))
    monkeypatch.setattr(flt, "_fetch_raw", lambda symbol: pytest.fail("no yahoo fetch while off"))
    assert cfl.refresh() is None
    assert flt.refresh() is None
    assert store.find_by_id(inst["id"]).get("lookthrough") is None


@pytest.mark.flags(fund_lookthrough=True)
def test_refresh_fetches_a_due_cn_fund_and_preserves_every_other_field(store, monkeypatch):
    inst = _cn_fund(store, sector="Technology", note="ACME")
    _fake_sources(monkeypatch)
    assert flt.refresh() == {"checked": 1, "updated": 1}
    assert cfl.refresh_now() == {"checked": 0, "updated": 0}  # a fresh part is not re-asked
    saved = store.find_by_id(inst["id"])
    part = saved["lookthrough"]
    assert part["source"] == "eastmoney_fund"
    assert part["as_of"] == "2026-09-30"
    assert part["asset_mix"]["gross"] == 1.3062
    assert part["industry"]["rows"][0] == {"name": "制造业", "weight": 0.4509}
    assert part["top_holdings"][0] == {
        "symbol": "600519",
        "market": "SH",
        "name": "ACME 白酒",
        "weight": 0.0637,
    }
    assert part["sectors"] == [] and part["holdings"] == []
    assert saved["name"] == "ACME Fund 100001"
    assert saved["asset_class"] == "equity"
    assert saved["asset_subclass"] == "mutual_fund"
    assert saved["sector"] == "Technology"
    assert saved["note"] == "ACME"
    assert not saved.get("constituents")


@pytest.mark.flags(fund_lookthrough=True)
def test_refresh_still_refreshes_yahoo_funds_alongside_cn_funds(store, monkeypatch):
    yahoo_fund = store.create(
        {
            "symbol": "ACMF",
            "name": "ACME ETF",
            "asset_class": "equity",
            "asset_subclass": "etf",
            "quote_currency": "USD",
            "price_source": "yahoo",
            "price_source_id": "ACMF",
        }
    )
    cn_fund = _cn_fund(store)
    yahoo_raw = {
        "category": "Large Blend",
        "asset_classes": {"stockPosition": 1.0, "bondPosition": 0.0, "cashPosition": 0.0},
        "sector_weightings": {"technology": 1.0},
        "holdings": [{"symbol": "ACMT", "name": "ACME Tech", "weight": 0.08}],
    }
    monkeypatch.setattr(flt, "_fetch_raw", lambda symbol: yahoo_raw)
    _fake_sources(monkeypatch)
    assert flt.refresh() == {"checked": 2, "updated": 2}
    kept = store.find_by_id(yahoo_fund["id"])["lookthrough"]
    assert kept["source"] == "yahoo" and kept["sectors"][0]["name"] == "Technology"
    stored = store.find_by_id(cn_fund["id"])["lookthrough"]
    assert stored["source"] == "eastmoney_fund"


@pytest.mark.flags(fund_lookthrough=True)
def test_failed_fetch_keeps_the_old_part_and_cools_down_before_retrying(store, monkeypatch):
    old = _old_part()
    inst = _cn_fund(store, lookthrough=old)
    asked: list[str] = []
    monkeypatch.setattr(cfl, "_fund_type", lambda code: MIXED_TYPE)
    monkeypatch.setattr(cfl, "_fetch_pingzhong", lambda code: asked.append(code) or None)
    assert cfl.refresh_now() == {"checked": 1, "updated": 0}
    assert store.find_by_id(inst["id"])["lookthrough"] == old
    assert cfl.refresh_now() == {"checked": 0, "updated": 0}
    assert asked == ["100001"]
    assert "100001" in cfl._FETCH_FAILURES

    cfl._FETCH_FAILURES["100001"] -= cfl.FAILED_RETRY_AFTER
    monkeypatch.setattr(cfl, "_fetch_pingzhong", lambda code: MIXED_ALLOC)
    monkeypatch.setattr(cfl, "_fetch_hypz", lambda code, year: HYPZ_NORMAL)
    monkeypatch.setattr(cfl, "_fetch_jjcc", lambda code, year: JJCC_NORMAL)
    assert cfl.refresh_now() == {"checked": 1, "updated": 1}
    assert "100001" not in cfl._FETCH_FAILURES
    assert store.find_by_id(inst["id"])["lookthrough"]["fetched_at"] != old["fetched_at"]


@pytest.mark.flags(fund_lookthrough=True)
def test_negative_allocation_is_a_failure_not_a_zero_overwrite(store, monkeypatch):
    old = _old_part()
    inst = _cn_fund(store, lookthrough=old)
    monkeypatch.setattr(cfl, "_fund_type", lambda code: MIXED_TYPE)
    monkeypatch.setattr(cfl, "_fetch_pingzhong", lambda code: _pingzhong(eq=(-5.0, -5.0)))
    assert cfl.refresh_now() == {"checked": 1, "updated": 0}
    assert store.find_by_id(inst["id"])["lookthrough"] == old
    assert "100001" in cfl._FETCH_FAILURES


@pytest.mark.flags(fund_lookthrough=True)
@pytest.mark.parametrize(
    "answer",
    [
        "<html><body>maintenance</body></html>",
        "var Data_netWorthTrend = [];",
        CURRENCY_ONLY,
    ],
)
def test_a_missing_allocation_never_overwrites_a_good_old_part(store, monkeypatch, answer):
    old = _old_part()
    inst = _cn_fund(store, lookthrough=old)
    monkeypatch.setattr(cfl, "_fund_type", lambda code: MIXED_TYPE)
    monkeypatch.setattr(cfl, "_fetch_pingzhong", lambda code: answer)
    monkeypatch.setattr(cfl, "_fetch_hypz", lambda code, year: pytest.fail("no industry fetch"))
    monkeypatch.setattr(cfl, "_fetch_jjcc", lambda code, year: pytest.fail("no holdings fetch"))
    assert cfl.refresh_now() == {"checked": 1, "updated": 0}
    assert store.find_by_id(inst["id"])["lookthrough"] == old
    assert "100001" in cfl._FETCH_FAILURES  # the broken answer enters the failure cooldown


@pytest.mark.flags(fund_lookthrough=True)
def test_missing_allocation_is_recorded_as_no_asset_mix_without_industry_fetches(
    store, monkeypatch
):
    inst = _cn_fund(store)
    monkeypatch.setattr(cfl, "_fund_type", lambda code: MIXED_TYPE)
    monkeypatch.setattr(cfl, "_fetch_pingzhong", lambda code: CURRENCY_ONLY)
    monkeypatch.setattr(cfl, "_fetch_hypz", lambda code, year: pytest.fail("no industry fetch"))
    monkeypatch.setattr(cfl, "_fetch_jjcc", lambda code, year: pytest.fail("no holdings fetch"))
    assert cfl.refresh_now() == {"checked": 1, "updated": 1}
    part = store.find_by_id(inst["id"])["lookthrough"]
    assert part["skipped"] == "no_asset_mix"
    assert part["fund_type"] == MIXED_TYPE
    assert "asset_mix" not in part
    assert part["warnings"] == []


@pytest.mark.flags(fund_lookthrough=True)
def test_missing_allocation_replaces_an_old_skip_that_had_no_usable_mix(store, monkeypatch):
    old = cfl.parse({"fund_type": MONEY_TYPE}, now=OLD_AT)  # a skip, no usable asset mix
    inst = _cn_fund(store, lookthrough=old)
    monkeypatch.setattr(cfl, "_fund_type", lambda code: MIXED_TYPE)
    monkeypatch.setattr(cfl, "_fetch_pingzhong", lambda code: CURRENCY_ONLY)
    monkeypatch.setattr(cfl, "_fetch_hypz", lambda code, year: pytest.fail("no industry fetch"))
    monkeypatch.setattr(cfl, "_fetch_jjcc", lambda code, year: pytest.fail("no holdings fetch"))
    assert cfl.refresh_now() == {"checked": 1, "updated": 1}
    part = store.find_by_id(inst["id"])["lookthrough"]
    assert part["skipped"] == "no_asset_mix"
    assert "asset_mix" not in part


@pytest.mark.flags(fund_lookthrough=True)
@pytest.mark.parametrize(
    "fund_type,skip",
    [(MONEY_TYPE, "money_market_fund"), (FOF_TYPE, "fof")],
)
def test_money_and_fof_are_stored_as_skips_without_reading_pingzhongdata(
    store, monkeypatch, fund_type, skip
):
    inst = _cn_fund(store)
    monkeypatch.setattr(cfl, "_fund_type", lambda code: fund_type)
    monkeypatch.setattr(
        cfl, "_fetch_pingzhong", lambda code: pytest.fail("no allocation read for skipped class")
    )
    monkeypatch.setattr(cfl, "_fetch_hypz", lambda code, year: pytest.fail("no industry fetch"))
    monkeypatch.setattr(cfl, "_fetch_jjcc", lambda code, year: pytest.fail("no holdings fetch"))
    assert cfl.refresh_now() == {"checked": 1, "updated": 1}
    part = store.find_by_id(inst["id"])["lookthrough"]
    assert part["skipped"] == skip
    assert "asset_mix" not in part
    assert part["sectors"] == [] and part["holdings"] == []
    assert part["warnings"] == []


@pytest.mark.flags(fund_lookthrough=True)
def test_same_period_failure_keeps_the_old_industry_and_top_holdings(store, monkeypatch):
    old = _old_part()
    inst = _cn_fund(store, lookthrough=old)
    _fake_sources(monkeypatch, hypz=None, jjcc=None)
    assert cfl.refresh_now() == {"checked": 1, "updated": 1}
    part = store.find_by_id(inst["id"])["lookthrough"]
    assert part["as_of"] == "2026-09-30"
    assert part["industry"] == old["industry"]
    assert part["top_holdings"] == old["top_holdings"]
    assert part["top_holdings_as_of"] == "2026-09-30"
    assert part["top_holdings_covered"] == 0.1647
    assert part["warnings"] == []
    assert part["fetched_at"] != old["fetched_at"]
    assert part["coverage"]["industry"] == 0.5759
    assert part["coverage"]["holdings"] == 0.1647


@pytest.mark.flags(fund_lookthrough=True)
def test_new_period_never_carries_the_previous_periods_subparts_forward(store, monkeypatch):
    old = _old_part()
    inst = _cn_fund(store, lookthrough=old)
    new_alloc = _pingzhong(
        eq=(10.0, 0.0),
        bond=(20.0, 0.0),
        cash=(1.0, 1.0),
        net=(5.0, 9.0),
        cats=("2026-06-30", "2026-12-31"),
    )
    monkeypatch.setattr(cfl, "_fund_type", lambda code: MIXED_TYPE)
    monkeypatch.setattr(cfl, "_fetch_pingzhong", lambda code: new_alloc)
    monkeypatch.setattr(cfl, "_fetch_hypz", lambda code, year: HYPZ_NORMAL)  # only 09-30 rows
    monkeypatch.setattr(cfl, "_fetch_jjcc", lambda code, year: JJCC_NORMAL)  # only 09-30 table
    assert cfl.refresh_now() == {"checked": 1, "updated": 1}
    part = store.find_by_id(inst["id"])["lookthrough"]
    assert part["as_of"] == "2026-12-31"
    assert "industry" not in part and "top_holdings" not in part
    assert "top_holdings_as_of" not in part
    assert part["warnings"] == ["industry_unavailable", "holdings_stale"]
    assert part["coverage"] == {"asset_known": 0.01, "undisclosed": 0.99}


@pytest.mark.flags(fund_lookthrough=True)
def test_unknown_fund_type_still_stores_the_allocation(store, monkeypatch):
    inst = _cn_fund(store)
    _fake_sources(monkeypatch, fund_type=None)
    assert cfl.refresh_now() == {"checked": 1, "updated": 1}
    part = store.find_by_id(inst["id"])["lookthrough"]
    assert part["fund_type"] is None
    assert part["skipped"] is None
    assert part["asset_mix"]["as_of"] == "2026-09-30"


@pytest.mark.flags(fund_lookthrough=True)
def test_a_fresh_part_is_not_re_asked(store, monkeypatch):
    fresh = _old_part(at=NOW - timedelta(days=1))
    _cn_fund(store, lookthrough=fresh)
    monkeypatch.setattr(cfl, "_fetch_pingzhong", lambda code: pytest.fail("fresh part re-asked"))
    assert cfl.refresh_now(now=NOW) == {"checked": 0, "updated": 0}


@pytest.mark.flags(fund_lookthrough=True)
def test_permanently_skipped_part_is_only_re_asked_after_thirty_days(store, monkeypatch):
    recent = cfl.parse({"fund_type": MONEY_TYPE}, now=NOW - timedelta(days=10))
    inst = _cn_fund(store, lookthrough=recent)
    monkeypatch.setattr(cfl, "_fund_type", lambda code: MONEY_TYPE)
    assert cfl.refresh_now(now=NOW) == {"checked": 0, "updated": 0}
    monkeypatch.setattr(cfl, "_fetch_pingzhong", lambda code: pytest.fail("money fund read"))
    assert cfl.refresh_now(now=NOW + timedelta(days=21)) == {"checked": 1, "updated": 1}
    assert store.find_by_id(inst["id"])["lookthrough"]["skipped"] == "money_market_fund"
