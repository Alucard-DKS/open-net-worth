"""The one authority for a holding's economic asset-class exposure (flag `fund_lookthrough`).

Every consumer of the investment book needs the same answer to "which asset classes is this
holding": rebalancing and drift (`rebalance`, `portfolio_analytics`), the Investments sections and
allocation (`investments_book`) and the asset-class risk finding (`risk_signals`). Without
look-through that answer is the row's own `asset_class`. A Chinese OTC mutual fund reports a
disclosed asset mix (`instrument.lookthrough`, `source == "eastmoney_fund"`) and, while the flag
is on, it is split by that mix instead of sitting entirely in its declared class.

The flag is read ONCE per context, here. Off: no InstrumentStore read and every row is one slice
at weight 1.0 — bit-for-bit the old answer. On: an instrument that is a CN fund (`price_source
== "cn_fund"` or `asset_subclass == "mutual_fund"`) with an `eastmoney_fund` look-through and a
usable `asset_mix.weights` gets its look-through slices; everything else (Yahoo ETFs, funds with
no/skipped data, non-funds) falls back to its declared class.

Rules for the disclosed mix (`asset_mix.weights` are fractions of NAV and may sum above 1):
  * only `equity`/`bond`/`cash` are read; any negative or non-numeric value → fall back;
  * S = equity + bond + cash; S < 0.8 or S > 3.0 → fall back (too little data / implausible).
    The bounds are inclusive; they are compared with a tiny float tolerance because decimal
    weights summed in binary floating point can land just outside (0.35 + 0.35 + 0.10);
  * S > 1 → normalise by S (the fund is leveraged; the raw mix stays on the instrument);
  * S <= 1 → the undisclosed residual 1 − S is added to the fund's declared `asset_class`, only
    when that class is equity/bond/cash (otherwise fall back);
  * cash is removed and the non-cash exposure is scaled to 1; no non-cash exposure → fall back.
The result is always `equity`/`bond` slices whose weights sum to 1 (within float tolerance).
A row's value, the book total (`grand`), its weight, P&L and today's move are never changed here.

`context()` builds the per-instrument map and `ExposureContext.slices()` hands out a row's
slices while recording which funds were actually used — so `meta()` reports only funds that
contributed to this book (`{"funds": n, "as_of": latest | None}`), which is the optional
`lookthrough` field on the Investments book and rebalance plan. No contribution → no field.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from typing import Any

SOURCE_EASTMONEY = "eastmoney_fund"
_FUND_CLASSES = ("equity", "bond", "cash")
_OUT_CLASSES = ("equity", "bond")
_MIN_COVERED = 0.8
_MAX_COVERED = 3.0
# Decimal weights summed in binary floating point: 0.35 + 0.35 + 0.10 = 0.7999999999999999.
# The coverage bounds are inclusive, so compare with a tolerance well below one basis point.
_COVERED_EPS = 1e-9
_MISSING = object()

Slice = tuple[str, float]
Slices = tuple[Slice, ...]


def declared_class(row: Mapping[str, Any]) -> str:
    """The holding's own asset class — book rows carry `cls`, every other row `asset_class`."""
    cls = row.get("asset_class")
    if not cls:
        cls = row.get("cls")
    return cls or "equity"


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def fund_slices(declared: str | None, lookthrough: Mapping[str, Any] | None) -> Slices | None:
    """The look-through slices of a CN fund's disclosed asset mix, or None to fall back.

    Pure. See the module docstring for the rules; the returned weights sum to 1 and contain
    only `equity`/`bond` (cash is absorbed and removed)."""
    part = lookthrough or {}
    if part.get("source") != SOURCE_EASTMONEY or part.get("skipped"):
        return None
    mix = (part.get("asset_mix") or {}).get("weights")
    if not isinstance(mix, Mapping):
        return None
    weights: dict[str, float] = {}
    for cls in _FUND_CLASSES:
        number = _number(mix.get(cls, 0.0))
        if number is None or number < 0:
            return None
        weights[cls] = number
    covered = sum(weights.values())
    if covered < _MIN_COVERED - _COVERED_EPS or covered > _MAX_COVERED + _COVERED_EPS:
        return None
    if covered > 1 + _COVERED_EPS:
        weights = {cls: weight / covered for cls, weight in weights.items()}
    else:
        owner = str(declared or "").strip().lower()
        if owner not in _FUND_CLASSES:
            return None
        weights[owner] += max(0.0, 1 - covered)
    non_cash = weights["equity"] + weights["bond"]
    if non_cash <= 0:
        return None
    out: Slices = tuple((cls, weights[cls] / non_cash) for cls in _OUT_CLASSES if weights[cls] > 0)
    return out or None


def _is_cn_fund(inst: Mapping[str, Any]) -> bool:
    return (
        str(inst.get("price_source") or "").lower() == "cn_fund"
        or str(inst.get("asset_subclass") or "").lower() == "mutual_fund"
    )


def instrument_slices(inst: Mapping[str, Any]) -> Slices | None:
    """Look-through slices for one instrument, or None when it falls back to its own class."""
    if not _is_cn_fund(inst):
        return None
    return fund_slices(inst.get("asset_class"), inst.get("lookthrough"))


def _report_date(part: Mapping[str, Any] | None) -> str | None:
    lt = part or {}
    for raw in (lt.get("as_of"), (lt.get("asset_mix") or {}).get("as_of")):
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return None


class ExposureContext:
    """Per-row slices for one computation.

    `slices()` records which funds were actually used, so `meta()` reports only funds that
    contributed to this book — not every fund sitting in the instrument store."""

    __slots__ = ("enabled", "_slices", "_as_of", "_used")

    def __init__(
        self,
        enabled: bool = False,
        slices_by_instrument: Mapping[str, Slices] | None = None,
        as_of_by_instrument: Mapping[str, str] | None = None,
    ) -> None:
        self.enabled = enabled
        self._slices: dict[str, Slices] = dict(slices_by_instrument or {})
        self._as_of: dict[str, str] = dict(as_of_by_instrument or {})
        self._used: set[str] = set()

    def slices(self, row: Mapping[str, Any], declared: Any = _MISSING) -> Slices:
        """A row's (class, weight) slices. `declared` defaults to the row's own class; a caller
        that already derived its class key passes it so the flag-off answer is unchanged."""
        if declared is _MISSING:
            declared = declared_class(row)
        if not self.enabled:
            return ((declared, 1.0),)
        iid = row.get("instrument_id") or ""
        slices = self._slices.get(iid) if iid else None
        if slices:
            self._used.add(iid)
            return slices
        return ((declared, 1.0),)

    def meta(self) -> dict | None:
        """`{"funds": n, "as_of": latest}` when at least one fund was actually used, else None."""
        if not self._used:
            return None
        dates = [self._as_of[iid] for iid in self._used if iid in self._as_of]
        return {"funds": len(self._used), "as_of": max(dates) if dates else None}


def context(
    insts: Iterable[Mapping[str, Any]] | Mapping[str, Any] | None = None,
) -> ExposureContext:
    """The exposure context. Reads `fund_lookthrough` once; off → no instrument read at all.

    `insts` lets a caller that already loaded the instruments pass them (mapping by id or a
    list); None loads the store only while the flag is on."""
    from backend.services.feature_flags import enabled

    if not enabled("fund_lookthrough"):
        return ExposureContext(enabled=False)
    if insts is None:
        from backend.db.instrument_store import InstrumentStore

        insts = InstrumentStore().all()
    items = insts.values() if isinstance(insts, Mapping) else insts
    slices_by_instrument: dict[str, Slices] = {}
    as_of_by_instrument: dict[str, str] = {}
    for inst in items or ():
        iid = inst.get("id")
        if not iid:
            continue
        slices = instrument_slices(inst)
        if not slices:
            continue
        slices_by_instrument[iid] = slices
        when = _report_date(inst.get("lookthrough"))
        if when:
            as_of_by_instrument[iid] = when
    return ExposureContext(True, slices_by_instrument, as_of_by_instrument)
