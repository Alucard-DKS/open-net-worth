"""Economic asset-class exposure (flag `fund_lookthrough`) — the one authority.

Offline, synthetic instruments only: CN fund codes 000000 / 999001 / 999002 / 999003 and an
ACME ETF, with made-up weights. CNY is 1.0 in the synthetic FX cache only so a fund's base
value equals its quantity × price and the arithmetic is easy to read.

Covers: the pure rules (fall back, low coverage, leverage, undisclosed residual, negative /
non-numeric weights, cash absorption, Σ = 1), flag off (no store read, no `lookthrough` key,
bit-for-bit old class totals) and flag on (the same split in rebalance, drift, Investments
sections and the risk class finding; trades still close to `new_cash`; no targets / partial
targets; Yahoo and unusable funds fall back).
"""

from __future__ import annotations

import pytest

from backend.services import asset_exposure, risk_signals
from backend.services import portfolio_analytics as pa
from backend.services import rebalance as rb
from backend.services.investments_book import investments_book

BASE = "SGD"
FLAG_OFF = pytest.mark.flags(fund_lookthrough=False)
FLAG_ON = pytest.mark.flags(fund_lookthrough=True)


def _mix(
    equity: float = 0.0,
    bond: float = 0.0,
    cash: float = 0.0,
    *,
    source: str = "eastmoney_fund",
    skipped: str | None = None,
    as_of: str | None = "2026-09-30",
) -> dict:
    return {
        "source": source,
        "skipped": skipped,
        "as_of": as_of,
        "asset_mix": {"basis": "nav", "weights": {"equity": equity, "bond": bond, "cash": cash}},
    }


def _inst(
    symbol: str,
    *,
    source: str = "cn_fund",
    subclass: str = "mutual_fund",
    asset_class: str = "equity",
    lookthrough: dict | None = None,
) -> dict:
    return {
        "id": f"inst-{symbol}",
        "symbol": symbol,
        "price_source": source,
        "asset_subclass": subclass,
        "asset_class": asset_class,
        "lookthrough": lookthrough,
    }


# ── the pure rules ──────────────────────────────────────────────────────────────────────


def test_slices_absorb_cash_and_sum_to_one():
    slices = asset_exposure.fund_slices("equity", _mix(equity=0.6, bond=0.3, cash=0.1))
    got = dict(slices)
    assert set(got) == {"equity", "bond"}
    assert sum(weight for _, weight in slices) == pytest.approx(1.0)
    assert got["equity"] == pytest.approx(0.6 / 0.9)
    assert got["bond"] == pytest.approx(0.3 / 0.9)


def test_leveraged_mix_is_normalised_by_its_gross_exposure():
    # Contract example: weights are fractions of NAV and sum above 1 (gross 1.3062).
    part = _mix(equity=0.2309, bond=1.0703, cash=0.005)
    slices = dict(asset_exposure.fund_slices("equity", part))
    assert sum(slices.values()) == pytest.approx(1.0)
    non_cash = 0.2309 + 1.0703
    assert slices["equity"] == pytest.approx(0.2309 / non_cash)
    assert slices["bond"] == pytest.approx(1.0703 / non_cash)


def test_undisclosed_residual_goes_to_the_declared_class():
    # S = 0.9 → residual 0.1 is added to the declared bond class before cash is removed.
    slices = dict(asset_exposure.fund_slices("bond", _mix(equity=0.2, bond=0.6, cash=0.1)))
    assert slices["equity"] == pytest.approx(0.2 / 0.9)
    assert slices["bond"] == pytest.approx(0.7 / 0.9)
    assert sum(slices.values()) == pytest.approx(1.0)


def test_undisclosed_residual_added_to_a_cash_declared_class_is_absorbed():
    slices = dict(asset_exposure.fund_slices("cash", _mix(equity=0.3, bond=0.3, cash=0.2)))
    assert slices == pytest.approx({"equity": 0.5, "bond": 0.5})


def test_cash_is_absorbed_into_the_non_cash_split():
    # S = 0.95, residual 0.05 to equity, then 0.9 cash is removed: 0.05 / 0.05.
    slices = dict(asset_exposure.fund_slices("equity", _mix(equity=0.0, bond=0.05, cash=0.9)))
    assert slices == pytest.approx({"equity": 0.5, "bond": 0.5})


def test_a_pure_cash_mix_has_no_non_cash_exposure_and_falls_back():
    assert asset_exposure.fund_slices("equity", _mix(cash=1.0)) is None


@pytest.mark.parametrize(
    "declared,lookthrough",
    [
        ("equity", _mix(equity=0.4, bond=0.2, cash=0.1)),  # S = 0.7 < 0.8
        ("equity", _mix(equity=3.5)),  # S = 3.5 > 3.0
        ("equity", _mix(equity=0.5, bond=0.3, skipped="money_market_fund")),
        ("equity", _mix(equity=0.5, bond=0.3, skipped="fof")),
        ("equity", _mix(equity=0.5, bond=0.3, source="yahoo")),
        ("equity", {"source": "eastmoney_fund", "skipped": None}),  # no asset_mix at all
        ("equity", {"source": "eastmoney_fund", "asset_mix": {"weights": None}}),
        ("equity", _mix(equity=-0.1, bond=0.9)),  # negative weight
        ("equity", _mix(equity="n/a", bond=0.5)),  # non-numeric weight
        ("equity", _mix(equity=None, bond=0.5)),  # missing number
        ("crypto", _mix(equity=0.6, bond=0.2, cash=0.2)),  # S <= 1 and declared not a fund class
        ("equity", None),
    ],
)
def test_unusable_or_unsupported_mix_falls_back(declared, lookthrough):
    assert asset_exposure.fund_slices(declared, lookthrough) is None


@pytest.mark.parametrize("covered", [0.8, 1.0, 3.0])
def test_coverage_bounds_are_inclusive(covered):
    # One class at the bound: S = covered, the residual (if any) goes to the declared equity.
    assert asset_exposure.fund_slices("equity", _mix(equity=covered)) == (("equity", 1.0),)


def test_multi_value_sum_at_the_0_8_boundary_is_covered():
    """0.35 + 0.35 + 0.10 is 0.7999999999999999 in binary floating point; the 0.8 bound is
    inclusive, so this covered mix must be looked through (residual 0.2 to the declared class)."""
    part = _mix(equity=0.35, bond=0.35, cash=0.10)
    assert sum(part["asset_mix"]["weights"].values()) < 0.8
    slices = asset_exposure.fund_slices("equity", part)
    assert slices is not None
    got = dict(slices)
    assert got == pytest.approx({"equity": 0.55 / 0.9, "bond": 0.35 / 0.9})
    assert sum(got.values()) == pytest.approx(1.0)


def test_multi_value_sum_just_above_the_3_0_boundary_is_covered():
    """1.0000000000000002 + 1.0000000000000002 + 1.0 sums to 3.0000000000000004 — inside the
    float tolerance of the inclusive 3.0 upper bound, so it is leveraged and normalised."""
    part = _mix(equity=1.0000000000000002, bond=1.0000000000000002, cash=1.0)
    assert sum(part["asset_mix"]["weights"].values()) > 3.0
    slices = asset_exposure.fund_slices("equity", part)
    assert slices is not None
    assert dict(slices) == pytest.approx({"equity": 0.5, "bond": 0.5})


@pytest.mark.parametrize(
    "declared,equity,bond,cash",
    [
        ("equity", 0.0, 0.9, 0.1),
        ("equity", 0.6, 0.3, 0.1),
        ("bond", 0.2, 0.6, 0.1),
        ("equity", 0.2309, 1.0703, 0.005),
        ("bond", 0.0, 0.05, 0.9),
        ("cash", 0.3, 0.3, 0.2),
    ],
)
def test_slices_only_contain_equity_and_bond_and_sum_to_one(declared, equity, bond, cash):
    slices = asset_exposure.fund_slices(declared, _mix(equity=equity, bond=bond, cash=cash))
    assert slices is not None
    assert {cls for cls, _ in slices} <= {"equity", "bond"}
    assert all(weight > 0 for _, weight in slices)
    assert sum(weight for _, weight in slices) == pytest.approx(1.0)


def test_declared_class_is_case_insensitive_for_the_residual():
    slices = asset_exposure.fund_slices("Bond", _mix(equity=0.2, bond=0.6, cash=0.1))
    assert dict(slices)["bond"] == pytest.approx(0.7 / 0.9)


# ── which instruments are looked through ────────────────────────────────────────────────


@pytest.mark.parametrize(
    "inst,looked_through",
    [
        (_inst("000000", lookthrough=_mix(equity=0.6, bond=0.3, cash=0.1)), True),
        (
            _inst(
                "ACME",
                source="manual",
                subclass="mutual_fund",
                lookthrough=_mix(equity=0.6, bond=0.3, cash=0.1),
            ),
            True,
        ),
        (
            _inst(
                "ACMEETF", source="yahoo", subclass="etf", lookthrough=_mix(equity=0.1, bond=0.9)
            ),
            False,
        ),
        (_inst("ACMEETF", source="yahoo", subclass="etf", lookthrough={"source": "yahoo"}), False),
        (_inst("000001", lookthrough=None), False),
        (_inst("000002", lookthrough=_mix(equity=0.4, bond=0.2, cash=0.1)), False),
        (_inst("000003", lookthrough=_mix(equity=0.6, skipped="money_market_fund")), False),
    ],
)
def test_only_a_cn_fund_with_an_eastmoney_mix_is_looked_through(inst, looked_through):
    slices = asset_exposure.instrument_slices(inst)
    assert (slices is not None) is looked_through
    if looked_through:
        assert sum(weight for _, weight in slices) == pytest.approx(1.0)


# ── the context: flag off reads nothing, flag on counts only funds actually used ─────────


@FLAG_OFF
def test_flag_off_context_never_reads_the_instrument_store(db_isolated, monkeypatch):
    from backend.db.instrument_store import InstrumentStore

    def boom(*args, **kwargs):
        raise AssertionError("InstrumentStore read while fund_lookthrough is off")

    monkeypatch.setattr(InstrumentStore, "all", boom)
    monkeypatch.setattr(InstrumentStore, "find_by_id", boom)
    ctx = asset_exposure.context()
    assert ctx.enabled is False
    row = {"instrument_id": "inst-000000", "asset_class": "bond"}
    assert ctx.slices(row) == (("bond", 1.0),)
    assert ctx.slices({"instrument_id": "inst-000000", "cls": "equity"}) == (("equity", 1.0),)
    assert ctx.slices(row, declared="crypto") == (("crypto", 1.0),)
    assert ctx.meta() is None


@FLAG_ON
def test_flag_on_context_counts_only_funds_that_actually_contributed(db_isolated):
    growth = _inst("000000", lookthrough=_mix(equity=0.6, bond=0.3, cash=0.1, as_of="2026-06-30"))
    income = _inst(
        "999001",
        asset_class="bond",
        lookthrough=_mix(equity=0.2, bond=0.6, cash=0.1, as_of="2026-09-30"),
    )
    unused = _inst("999002", lookthrough=_mix(equity=0.5, bond=0.4, cash=0.1, as_of="2027-01-01"))
    ctx = asset_exposure.context(insts=[growth, income, unused])
    assert ctx.enabled is True
    assert ctx.meta() is None  # nothing used yet
    growth_slices = dict(ctx.slices({"instrument_id": growth["id"], "asset_class": "equity"}))
    assert growth_slices == pytest.approx({"equity": 0.6 / 0.9, "bond": 0.3 / 0.9})
    assert ctx.meta() == {"funds": 1, "as_of": "2026-06-30"}
    income_slices = dict(ctx.slices({"instrument_id": income["id"], "asset_class": "bond"}))
    assert income_slices == pytest.approx({"equity": 0.2 / 0.9, "bond": 0.7 / 0.9})
    # An unused fund in the store never inflates the count or the report date.
    assert ctx.slices({"instrument_id": "nope", "asset_class": "equity"}) == (("equity", 1.0),)
    assert ctx.meta() == {"funds": 2, "as_of": "2026-09-30"}


@FLAG_ON
def test_flag_on_meta_has_no_report_date_when_the_mix_has_none(db_isolated):
    fund = _inst("000000", lookthrough=_mix(equity=0.6, bond=0.3, cash=0.1, as_of=None))
    ctx = asset_exposure.context(insts=[fund])
    ctx.slices({"instrument_id": fund["id"], "asset_class": "equity"})
    assert ctx.meta() == {"funds": 1, "as_of": None}


# ── the isolated book: two CN funds + one direct stock ──────────────────────────────────


@pytest.fixture
def book(tmp_path, monkeypatch, db_isolated, fx_rates):
    """A 3,000 SGD book: ACME Growth Fund (declared equity), ACME Income Fund (declared bond)
    and one direct ACME stock. On look-through the funds split 300/700 and 222.22/777.78."""
    fx_rates(extra={"CNY": 1.0})
    from backend.db.instrument_store import InstrumentStore
    from backend.db.position_store import PositionStore
    from backend.services import accounts as accounts_service
    from backend.services import prices as prices_service

    quotes = {code: 1.0 for code in ("000000", "999001", "999002", "999003", "ACMEETF")}
    monkeypatch.setattr(
        prices_service, "fetch_live", lambda *a, **k: {"prices": dict(quotes), "fx": {}}
    )
    account = accounts_service.create_account(
        {
            "name": "ACME Broker",
            "kind": "asset",
            "type": "investment",
            "currency": BASE,
            "initial_balance": 0.0,
            "initial_balance_date": "2026-01-01",
        }
    )
    store = InstrumentStore()

    def hold(payload: dict, qty: float) -> dict:
        inst = store.create(payload)
        PositionStore().create(
            {
                "instrument_id": inst["id"],
                "account_id": account["id"],
                "quantity": qty,
                "cost_basis": 1.0,
                "cost_currency": inst["quote_currency"],
                "bucket": "liquid",
            }
        )
        return inst

    def fund(code: str, *, declared: str, lookthrough: dict) -> dict:
        inst = hold(
            {
                "symbol": code,
                "name": f"ACME Fund {code}",
                "asset_class": declared,
                "price_source": "cn_fund",
                "price_source_id": code,
            },
            1000,
        )
        return store.update_by_id(inst["id"], {"lookthrough": lookthrough})

    growth = fund(
        "000000",
        declared="equity",
        lookthrough=_mix(equity=0.30, bond=0.70, cash=0.05, as_of="2026-06-30"),
    )
    income = fund(
        "999001",
        declared="bond",
        lookthrough=_mix(equity=0.20, bond=0.60, cash=0.10, as_of="2026-09-30"),
    )
    stock = hold(
        {
            "symbol": "ACME",
            "name": "ACME Corp",
            "asset_class": "equity",
            "price_source": "manual",
            "price_source_id": "ACME",
            "quote_currency": BASE,
            "manual_price": 1.0,
        },
        1000,
    )
    return {
        "store": store,
        "account_id": account["id"],
        "growth": growth,
        "income": income,
        "stock": stock,
        "hold": hold,
    }


def _projected_rows() -> list[dict]:
    from backend.services.investments_book import is_invested
    from backend.services.portfolio_rows import projected_rows

    return [r for r in projected_rows(BASE)["rows"] if is_invested(r)]


def _set_targets(monkeypatch, targets: dict) -> None:
    from backend.services import profile as profile_service

    monkeypatch.setattr(
        profile_service,
        "read_profile",
        lambda: {"target_allocation": targets, "base_currency": BASE, "risk_tolerance": "moderate"},
    )
    monkeypatch.setattr(rb, "_read_profile", lambda: {"target_allocation": targets})


def _sections(book_payload: dict) -> dict[str, dict]:
    return {s["cls"]: s for s in book_payload["sections"]}


def _allocations(plan: dict) -> dict[str, dict]:
    return {a["asset_class"]: a for a in plan["allocations"]}


def _signed_trades(plan: dict) -> float:
    return sum((-t["amount"] if t["direction"] == "sell" else t["amount"]) for t in plan["trades"])


# ── flag off: payload and numbers are the old ones ──────────────────────────────────────


@FLAG_OFF
def test_flag_off_book_and_plan_are_unchanged_and_have_no_lookthrough(book, monkeypatch):
    _set_targets(monkeypatch, {"equity": 0.6, "bond": 0.4})
    payload = investments_book(base=BASE)
    assert "lookthrough" not in payload
    sections = _sections(payload)
    assert sections["equity"]["subtotal"] == pytest.approx(2000.0, abs=0.02)
    assert sections["bond"]["subtotal"] == pytest.approx(1000.0, abs=0.02)
    assert sum(s["subtotal"] for s in payload["sections"]) == pytest.approx(
        payload["grand"], abs=0.02
    )

    rows = _projected_rows()
    plan = rb.rebalance_plan(rows=rows, base=BASE)
    assert "lookthrough" not in plan
    alloc = _allocations(plan)
    assert alloc["equity"]["current_value"] == pytest.approx(2000.0, abs=0.02)
    assert alloc["bond"]["current_value"] == pytest.approx(1000.0, abs=0.02)

    drift = pa._drift(rows, {"equity": 0.6, "bond": 0.4})
    by_key = {r["key"]: r for r in drift["rows"]}
    assert by_key["equity"]["current_pct"] == pytest.approx(2000 / 3000 * 100, abs=0.01)
    assert by_key["bond"]["current_pct"] == pytest.approx(1000 / 3000 * 100, abs=0.01)


@FLAG_OFF
def test_flag_off_risk_class_groups_use_the_declared_classes(book):
    rows = _projected_rows()
    grand = sum(r["base_value"] for r in rows)
    thresholds = {"class_pct": 1.0, "sector_pct": 1000.0}
    findings = risk_signals._class_and_sector(rows, grand, thresholds)
    classes = {f["label"]: f["metric_pct"] for f in findings if f["kind"] == "asset_class"}
    assert classes == {
        "Equity": pytest.approx(2000 / 3000 * 100, abs=0.01),
        "Bond": pytest.approx(1000 / 3000 * 100, abs=0.01),
    }
    assert sum(classes.values()) == pytest.approx(100.0, abs=0.02)


# ── flag on: one look-through, every consumer sees the same split ───────────────────────


@FLAG_ON
def test_flag_on_book_sections_use_the_disclosed_mix_and_keep_grand(book, monkeypatch):
    _set_targets(monkeypatch, {"equity": 0.6, "bond": 0.4})
    payload = investments_book(base=BASE)
    assert payload["lookthrough"] == {"funds": 2, "as_of": "2026-09-30"}
    assert payload["grand"] == pytest.approx(3000.0, abs=0.02)
    # The row values, weights, P&L and today's move are untouched by look-through.
    assert sum(r["value"] for r in payload["rows"]) == pytest.approx(3000.0, abs=0.02)
    assert sum(r["weight"] for r in payload["rows"]) == pytest.approx(100.0, abs=0.05)

    sections = _sections(payload)
    assert set(sections) == {"equity", "bond"}
    assert sections["equity"]["subtotal"] == pytest.approx(1522.22, abs=0.02)
    assert sections["bond"]["subtotal"] == pytest.approx(1477.78, abs=0.02)
    assert sum(s["subtotal"] for s in payload["sections"]) == pytest.approx(
        payload["grand"], abs=0.02
    )

    # One fund keys BOTH sections (`row_keys` may repeat); the direct stock keys equity only.
    growth_row = next(r for r in payload["rows"] if r["instrument_id"] == book["growth"]["id"])
    income_row = next(r for r in payload["rows"] if r["instrument_id"] == book["income"]["id"])
    stock_row = next(r for r in payload["rows"] if r["instrument_id"] == book["stock"]["id"])
    assert growth_row["row_key"] in sections["equity"]["row_keys"]
    assert growth_row["row_key"] in sections["bond"]["row_keys"]
    assert income_row["row_key"] in sections["bond"]["row_keys"]
    assert income_row["row_key"] in sections["equity"]["row_keys"]
    assert sections["equity"]["row_keys"].count(stock_row["row_key"]) == 1
    assert sections["bond"]["row_keys"].count(stock_row["row_key"]) == 0

    # Allocation mirrors the sections and keeps the drift/trade formula.
    alloc = {a["cls"]: a for a in payload["allocation"]}
    assert alloc["equity"]["current_pct"] == pytest.approx(1522.22 / 3000 * 100, abs=0.01)
    assert alloc["equity"]["drift_pp"] == pytest.approx(
        round(1522.22 / 3000 * 100 - 60.0, 4), abs=0.02
    )
    assert alloc["bond"]["trade_base"] == pytest.approx(
        round(-(alloc["bond"]["drift_pp"] / 100) * payload["grand"], 2), abs=0.01
    )


@FLAG_ON
def test_flag_on_rebalance_and_drift_agree_with_the_book(book, monkeypatch):
    targets = {"equity": 0.6, "bond": 0.4}
    _set_targets(monkeypatch, targets)
    payload = investments_book(base=BASE)
    rows = _projected_rows()
    plan = rb.rebalance_plan(rows=rows, base=BASE)
    assert plan["lookthrough"] == payload["lookthrough"] == {"funds": 2, "as_of": "2026-09-30"}
    assert plan["current_total"] == pytest.approx(payload["grand"], abs=0.02)

    alloc = _allocations(plan)
    sections = _sections(payload)
    drift = pa._drift(rows, targets)
    drift_by = {r["key"]: r for r in drift["rows"]}
    assert drift["total"] == pytest.approx(plan["current_total"], abs=0.02)
    assert set(drift_by) == {"equity", "bond"}

    for cls, value in (("equity", 1522.22), ("bond", 1477.78)):
        want_pct = value / 3000 * 100
        assert alloc[cls]["current_value"] == pytest.approx(value, abs=0.02)
        assert sections[cls]["subtotal"] == pytest.approx(value, abs=0.02)
        assert alloc[cls]["current_pct"] == pytest.approx(want_pct, abs=0.01)
        assert sections[cls]["current_pct"] == pytest.approx(want_pct, abs=0.01)
        assert drift_by[cls]["current_pct"] == pytest.approx(want_pct, abs=0.01)
        assert drift_by[cls]["drift_pp"] == pytest.approx(alloc[cls]["drift_pct"], abs=0.01)


@FLAG_ON
def test_flag_on_risk_class_groups_use_the_same_split_and_sum_to_one_hundred(book):
    rows = _projected_rows()
    grand = sum(r["base_value"] for r in rows)
    thresholds = {"class_pct": 1.0, "sector_pct": 1000.0}
    findings = risk_signals._class_and_sector(rows, grand, thresholds)
    classes = {f["label"]: f for f in findings if f["kind"] == "asset_class"}
    assert set(classes) == {"Equity", "Bond"}
    assert classes["Equity"]["metric_pct"] == pytest.approx(1522.22 / 3000 * 100, abs=0.01)
    assert classes["Bond"]["metric_pct"] == pytest.approx(1477.78 / 3000 * 100, abs=0.01)
    assert sum(f["metric_pct"] for f in classes.values()) == pytest.approx(100.0, abs=0.02)
    # Each fund contributes to both class findings; the direct stock only to equity.
    assert set(classes["Equity"]["affected_instrument_ids"]) == {
        book["growth"]["id"],
        book["income"]["id"],
        book["stock"]["id"],
    }
    assert set(classes["Bond"]["affected_instrument_ids"]) == {
        book["growth"]["id"],
        book["income"]["id"],
    }


@FLAG_ON
def test_flag_on_trades_close_to_new_cash(book, monkeypatch):
    _set_targets(monkeypatch, {"equity": 0.6, "bond": 0.4})
    rows = _projected_rows()
    # new_cash = 0: 1522.22 / 1477.78 vs 60/40 → buy 277.78 equity, sell 277.78 bond.
    plan = rb.rebalance_plan(rows=rows, base=BASE, new_cash=0.0)
    assert plan["lookthrough"]["funds"] == 2
    alloc = _allocations(plan)
    assert alloc["equity"]["target_value"] == pytest.approx(1800.0, abs=0.02)
    assert alloc["equity"]["current_value"] == pytest.approx(1522.22, abs=0.02)
    assert _signed_trades(plan) == pytest.approx(0.0, abs=0.05)
    by_cls = {t["asset_class"]: t for t in plan["trades"]}
    assert by_cls["equity"]["direction"] == "buy"
    assert by_cls["equity"]["amount"] == pytest.approx(277.78, abs=0.02)
    assert by_cls["bond"]["direction"] == "sell"
    assert by_cls["bond"]["amount"] == pytest.approx(277.78, abs=0.02)

    # new_cash = 1000: targets over 4000 → buy 877.78 equity + 122.22 bond = 1000.
    plan = rb.rebalance_plan(rows=rows, base=BASE, new_cash=1000.0)
    assert plan["target_total"] == pytest.approx(4000.0, abs=0.02)
    alloc = _allocations(plan)
    assert alloc["equity"]["target_value"] == pytest.approx(2400.0, abs=0.02)
    assert alloc["bond"]["target_value"] == pytest.approx(1600.0, abs=0.02)
    by_cls = {t["asset_class"]: t for t in plan["trades"]}
    assert by_cls["equity"]["direction"] == "buy"
    assert by_cls["equity"]["amount"] == pytest.approx(877.78, abs=0.02)
    assert by_cls["bond"]["direction"] == "buy"
    assert by_cls["bond"]["amount"] == pytest.approx(122.22, abs=0.02)
    assert _signed_trades(plan) == pytest.approx(1000.0, abs=0.05)
    assert sum(t["amount"] for t in plan["trades"]) == pytest.approx(1000.0, abs=0.05)


@FLAG_ON
def test_flag_on_cash_only_still_only_buys(book, monkeypatch):
    _set_targets(monkeypatch, {"equity": 0.6, "bond": 0.4})
    rows = _projected_rows()
    plan = rb.rebalance_plan(rows=rows, base=BASE, new_cash=0.0, mode="cash_only")
    assert plan["trades"] == []
    assert plan["lookthrough"]["funds"] == 2

    plan = rb.rebalance_plan(rows=rows, base=BASE, new_cash=1000.0, mode="cash_only")
    assert plan["trades"] and all(t["direction"] == "buy" for t in plan["trades"])
    by_cls = {t["asset_class"]: t for t in plan["trades"]}
    assert by_cls["equity"]["amount"] == pytest.approx(877.78, abs=0.05)
    assert by_cls["bond"]["amount"] == pytest.approx(122.22, abs=0.05)
    assert _signed_trades(plan) == pytest.approx(1000.0, abs=0.05)

    # Overweight equity is never sold in cash_only; new cash goes to the underweight bond.
    _set_targets(monkeypatch, {"equity": 0.3, "bond": 0.7})
    plan = rb.rebalance_plan(rows=rows, base=BASE, new_cash=500.0, mode="cash_only")
    assert [t["asset_class"] for t in plan["trades"]] == ["bond"]
    assert plan["trades"][0]["direction"] == "buy"
    assert plan["trades"][0]["amount"] == pytest.approx(500.0, abs=0.02)
    assert _signed_trades(plan) == pytest.approx(500.0, abs=0.05)


@FLAG_ON
def test_flag_on_no_targets_is_still_no_targets(book, monkeypatch):
    _set_targets(monkeypatch, {})
    rows = _projected_rows()
    plan = rb.rebalance_plan(rows=rows, base=BASE)
    assert plan["status"] == "no_targets"
    assert plan["trades"] == [] and plan["allocations"] == []
    assert plan["current_total"] == pytest.approx(3000.0, abs=0.02)
    assert plan["lookthrough"] == {"funds": 2, "as_of": "2026-09-30"}


@FLAG_ON
def test_flag_on_partial_targets_are_still_renormalized(book, monkeypatch):
    _set_targets(monkeypatch, {"equity": 0.6})  # only equity targeted → renormalized to 100%
    rows = _projected_rows()
    plan = rb.rebalance_plan(rows=rows, base=BASE)
    alloc = _allocations(plan)
    assert alloc["equity"]["target_pct"] == pytest.approx(100.0, abs=0.01)
    assert alloc["equity"]["current_pct"] == pytest.approx(1522.22 / 3000 * 100, abs=0.01)
    assert alloc["bond"]["target_pct"] == pytest.approx(0.0, abs=0.01)
    assert alloc["bond"]["current_pct"] == pytest.approx(1477.78 / 3000 * 100, abs=0.01)
    by_cls = {t["asset_class"]: t for t in plan["trades"]}
    assert by_cls["equity"]["direction"] == "buy"
    assert by_cls["bond"]["direction"] == "sell"
    assert by_cls["bond"]["amount"] == pytest.approx(1477.78, abs=0.02)
    assert _signed_trades(plan) == pytest.approx(0.0, abs=0.05)


@FLAG_ON
def test_flag_on_yahoo_and_unusable_funds_fall_back(book, monkeypatch):
    store = book["store"]

    def hold_fallback(payload: dict, lookthrough: dict | None) -> dict:
        inst = book["hold"](payload, 1000)
        if lookthrough is not None:
            inst = store.update_by_id(inst["id"], {"lookthrough": lookthrough})
        return inst

    etf = hold_fallback(
        {
            "symbol": "ACMEETF",
            "name": "ACME ETF",
            "asset_class": "equity",
            "asset_subclass": "etf",
            "price_source": "yahoo",
            "price_source_id": "ACMEETF",
            "quote_currency": BASE,
        },
        {
            "source": "yahoo",
            "skipped": None,
            "as_of": "2026-09-30",
            "sectors": [],
            "holdings": [],
            # Even an asset_mix under a non-eastmoney source is never consumed.
            "asset_mix": {"weights": {"equity": 0.1, "bond": 0.9, "cash": 0.0}},
        },
    )
    money_market = hold_fallback(
        {
            "symbol": "999002",
            "name": "ACME Money Fund",
            "asset_class": "equity",
            "price_source": "cn_fund",
            "price_source_id": "999002",
        },
        _mix(equity=0.1, bond=0.1, cash=0.8, skipped="money_market_fund"),
    )
    low_coverage = hold_fallback(
        {
            "symbol": "999003",
            "name": "ACME Low Coverage Fund",
            "asset_class": "equity",
            "price_source": "cn_fund",
            "price_source_id": "999003",
        },
        _mix(equity=0.3, bond=0.2, cash=0.1),
    )
    _set_targets(monkeypatch, {"equity": 0.6, "bond": 0.4})
    payload = investments_book(base=BASE)
    assert payload["grand"] == pytest.approx(6000.0, abs=0.02)
    # Only the two funds with usable eastmoney mixes count; the ETF / skipped / low-coverage
    # fund keep their declared equity class.
    assert payload["lookthrough"] == {"funds": 2, "as_of": "2026-09-30"}
    sections = _sections(payload)
    assert sections["equity"]["subtotal"] == pytest.approx(1522.22 + 3000.0, abs=0.02)
    assert sections["bond"]["subtotal"] == pytest.approx(1477.78, abs=0.02)
    assert sum(s["subtotal"] for s in payload["sections"]) == pytest.approx(
        payload["grand"], abs=0.02
    )
    for inst in (etf, money_market, low_coverage):
        row = next(r for r in payload["rows"] if r["instrument_id"] == inst["id"])
        assert row["row_key"] in sections["equity"]["row_keys"]
        assert row["row_key"] not in sections["bond"]["row_keys"]


@FLAG_ON
def test_flag_on_a_fund_held_at_two_accounts_is_one_fund_and_repeats_row_keys(book):
    from backend.db.position_store import PositionStore
    from backend.services import accounts as accounts_service

    second = accounts_service.create_account(
        {
            "name": "ACME Second Broker",
            "kind": "asset",
            "type": "investment",
            "currency": BASE,
            "initial_balance": 0.0,
            "initial_balance_date": "2026-01-01",
        }
    )
    PositionStore().create(
        {
            "instrument_id": book["growth"]["id"],
            "account_id": second["id"],
            "quantity": 500,
            "cost_basis": 1.0,
            "cost_currency": "CNY",
            "bucket": "liquid",
        }
    )
    payload = investments_book(base=BASE)
    # 1,500 of growth + 1,000 of income + 1,000 of stock = 3,500; funds still counts the two
    # instruments, not the three positions.
    assert payload["grand"] == pytest.approx(3500.0, abs=0.02)
    assert payload["lookthrough"] == {"funds": 2, "as_of": "2026-09-30"}
    sections = _sections(payload)
    growth_keys = [
        r["row_key"] for r in payload["rows"] if r["instrument_id"] == book["growth"]["id"]
    ]
    assert len(growth_keys) == 2
    assert all(k in sections["equity"]["row_keys"] for k in growth_keys)
    assert all(k in sections["bond"]["row_keys"] for k in growth_keys)
    # 1,500 × 0.30 = 450 equity and 1,050 bond from the growth fund; total still adds up.
    assert sum(s["subtotal"] for s in payload["sections"]) == pytest.approx(
        payload["grand"], abs=0.02
    )
    assert sections["equity"]["subtotal"] == pytest.approx(450 + 2 / 9 * 1000 + 1000, abs=0.02)
    assert sections["bond"]["subtotal"] == pytest.approx(1050 + 7 / 9 * 1000, abs=0.02)
