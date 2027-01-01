"""What a mainland OTC fund discloses it holds — the FETCHED look-through for `cn_fund`.

Flag `fund_lookthrough`. A person's look-through (`instrument.constituents`) is never written
here; this module only fills `instrument.lookthrough` for a `cn_fund` instrument:

    {"source": "eastmoney_fund", "fetched_at": iso, "as_of": report period end,
     "fund_type": {"raw", "family", "code"} | null, "skipped": null | reason, "warnings": [...],
     "asset_mix": {"basis": "nav", "as_of", "weights": {"equity", "bond", "cash"},
                   "gross", "leveraged", "other", "net_assets_billion"},
     "industry": {"as_of", "taxonomy": "cn_industry_raw", "rows": [{name, weight}]},
     "top_holdings": [{symbol, market, name, weight}], "top_holdings_as_of",
     "top_holdings_kind": "top10", "top_holdings_covered",
     "coverage": {"asset_known", "industry", "holdings", "undisclosed"},
     "sectors": [], "holdings": []}

`asset_mix` weights are fractions of the fund's NET ASSETS (占净值比) exactly as disclosed —
they may sum above 1 (a leveraged fund); `other = 1 - gross` and `undisclosed = max(0, other)`.
Money-market funds (`skipped="money_market_fund"`) and FOFs (`skipped="fof"`) are classified by
the search endpoint's FTYPE/FUNDTYPE and never get an asset mix; a fund with no usable asset
allocation gets `skipped="no_asset_mix"`. QDII / feeder funds are NOT structurally skipped —
their low coverage is left to the exposure rules. `industry` is the vendor's Chinese raw
classification (never written to `sectors`) and `top_holdings` is display-only (never written to
`holdings`, so single-name concentration keeps ignoring a diversified fund).

Only the latest report period is stored. A failed fetch keeps the previous good part; when the
asset mix was re-read for the SAME `as_of`, a failed/missing industry or top-holdings read keeps
that same-period old sub-part instead of dropping it. Asset-allocation numbers are trusted only
when finite and non-negative; a malformed or negative read is a failure (cooldown, old kept), not
a zero. All parsing is pure; `refresh_now` is the enrichment worker.
"""

from __future__ import annotations

import concurrent.futures
import html
import json
import logging
import math
import re
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from typing import Any

from backend.core.pinned_http import pinned_urlopen
from backend.core.untrusted import sanitize_untrusted
from backend.db.instrument_store import InstrumentStore
from backend.services.cn_fund_nav import (
    InvalidFundCode,
    classify_fund_type,
    lookup_fund_profile,
    normalize_code,
)

_log = logging.getLogger(__name__)

SOURCE = "eastmoney_fund"
PRICE_SOURCE = "cn_fund"
PROVIDER = "eastmoney_fund"

SKIP_MONEY = "money_market_fund"
SKIP_FOF = "fof"
SKIP_NO_ASSET_MIX = "no_asset_mix"
WARN_INDUSTRY = "industry_unavailable"
WARN_HOLDINGS_STALE = "holdings_stale"
WARN_HOLDINGS_UNAVAILABLE = "holdings_unavailable"

# A disclosed report is quarterly; 30 days keeps a page load from re-asking and still picks up
# the next quarter. Permanent skips and fallbacks have their own cadence (below).
REFRESH_AFTER = timedelta(days=30)
# A skipped class (money / FOF) / no asset mix or a partial fallback is re-asked sooner: an
# upstream gap may fill in without waiting a full quarter.
FALLBACK_RETRY_AFTER = timedelta(days=3)
SKIPPED_RETRY_AFTER = timedelta(days=30)
# A failed fetch is re-asked only after this (in-process, like `fund_lookthrough`): the
# frontend fires enrichment on every load, so each failing fund must not be re-asked each time.
FAILED_RETRY_AFTER = timedelta(hours=12)
_FETCH_FAILURES: dict[str, datetime] = {}
_EPOCH = datetime.min.replace(tzinfo=timezone.utc)

_PINGZHONG_URL = "https://fund.eastmoney.com/pingzhongdata/{code}.js"
_HYPZ_URL = "https://api.fund.eastmoney.com/f10/HYPZ/"
_JJCC_URL = "https://fundf10.eastmoney.com/FundArchivesDatas.aspx"
_FUND_REFERER = "https://fundf10.eastmoney.com/"
_UA = "OpenNetWorth/1.0 (+https://opennetworth.ai)"
_TIMEOUT_SECS = 12.0
# pingzhongdata is a 300-700 KB JS file; the other two answers are far smaller. One text getter
# with its own ceiling, so the 256 KB NAV JSON limit never truncates a valid document.
_MAX_TEXT_BYTES = 2 * 1024 * 1024
_MAX_HOLDINGS = 10
_NAME_MAX = 80
_WEIGHT_SLACK = 0.02

_ASSET_VAR_RE = re.compile(r"\bvar\s+Data_assetAllocation\s*=")
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_STAMP_RE = re.compile(r"截止至\s*[：:]?\s*(\d{4}-\d{2}-\d{2})")
_APIDATA_CONTENT_RE = re.compile(r'content\s*:\s*"((?:[^"\\]|\\.)*)"', re.DOTALL)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_ASSET_SERIES = {"equity": "股票占净比", "bond": "债券占净比", "cash": "现金占净比"}
_NET_ASSETS = "净资产"


# ── Generic helpers ─────────────────────────────────────────────────────────────────────


def _headers(referer: str, accept: str = "*/*", *, ajax: bool = False) -> dict[str, str]:
    out = {"User-Agent": _UA, "Accept": accept, "Referer": referer}
    if ajax:
        out["X-Requested-With"] = "XMLHttpRequest"
    return out


def _get_text(url: str, headers: dict[str, str]) -> str:
    """GET one document through the repo's pinned, SSRF-guarded HTTP client."""
    with pinned_urlopen(url, headers=headers, timeout=_TIMEOUT_SECS) as response:
        status = int(getattr(response, "status", None) or getattr(response, "code", 0) or 0)
        body = response.read(_MAX_TEXT_BYTES + 1)
    if status >= 400:
        raise RuntimeError(f"HTTP {status}")
    if len(body) > _MAX_TEXT_BYTES:
        raise RuntimeError("response too large")
    return body.decode("utf-8-sig")


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        text = value.strip().replace(",", "")
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            return None
    else:
        return None
    return number if math.isfinite(number) else None


def _percent(value: Any) -> float | None:
    """A vendor percentage ('45.09' or '5.26%') as a 0-1 fraction; None when not a number."""
    text = str(value or "").strip().replace("%", "").replace(",", "").strip()
    if not text:
        return None
    number = _number(text)
    return None if number is None else number / 100.0


def _clean_text(value: Any, cap: int) -> str:
    """Untrusted vendor text: entity-decode, shared sanitiser, one line, capped."""
    text = html.unescape(str(value or ""))
    text = sanitize_untrusted(text, max_len=cap * 4)
    return " ".join(_CONTROL.sub(" ", text).split())[:cap]


def _dedupe(items: list[str]) -> list[str]:
    out: list[str] = []
    for item in items:
        if item and item not in out:
            out.append(item)
    return out


# ── Fund type ───────────────────────────────────────────────────────────────────────────


def _fund_type(code: str) -> dict | None:
    """The confirmed search row's type, or None when the search endpoint could not confirm it.

    A type failure never blocks the asset-allocation read: an unclassified fund simply has
    `fund_type: null` and is handled by the ordinary rules."""
    try:
        profile = lookup_fund_profile(code)
    except Exception:  # noqa: BLE001 - type is informational; the allocation is the payload
        _log.info("cn fund look-through: type lookup failed for %s", code, exc_info=True)
        return None
    if not profile:
        return None
    return classify_fund_type(profile.get("ftype"), profile.get("fundtype"))


# ── Asset allocation (pingzhongdata) ────────────────────────────────────────────────────


def parse_asset_allocation(text: str) -> dict:
    """Parse `Data_assetAllocation` from the pingzhongdata JS.

    Returns `{"status": "ok", "asset_mix": {...}}`, `{"status": "missing"}` when the fund
    publishes no allocation (variable absent, only the money-market `...Currency` twin, or
    none of the three asset series), or `{"status": "invalid"}` when the variable is
    unreadable or a present series' latest-period number is negative / non-finite /
    non-numeric (a failure: never overwrite good data with it). A single absent asset series
    is recorded as 0 — the exposure coverage thresholds decide whether that is usable, and a
    vendor omission must not wedge the fund into never-refreshing failures."""
    match = _ASSET_VAR_RE.search(text or "")
    if match is None:
        return {"status": "missing"}
    try:
        obj, _ = json.JSONDecoder().raw_decode((text or "")[match.end() :].lstrip())
    except ValueError:
        return {"status": "invalid"}
    if not isinstance(obj, dict):
        return {"status": "invalid"}
    categories = obj.get("categories")
    series = obj.get("series")
    if not isinstance(categories, list) or not categories:
        return {"status": "missing"}
    if not isinstance(series, list):
        return {"status": "invalid"}
    named = {str(item.get("name") or "").strip(): item for item in series if isinstance(item, dict)}
    present = {key: named[name] for key, name in _ASSET_SERIES.items() if name in named}
    if not present:
        return {"status": "missing"}
    valid_dates: list[tuple[int, str]] = []
    for index, raw_date in enumerate(categories):
        stamp = str(raw_date or "").strip()
        if not _DATE_RE.fullmatch(stamp):
            continue
        try:
            date.fromisoformat(stamp)
        except ValueError:
            continue
        valid_dates.append((index, stamp))
    if not valid_dates:
        return {"status": "missing"}
    latest_index, as_of = max(valid_dates, key=lambda pair: pair[1])
    weights: dict[str, float] = {key: 0.0 for key in _ASSET_SERIES}
    for key, item in present.items():
        data = item.get("data")
        if not isinstance(data, list) or latest_index >= len(data):
            return {"status": "invalid"}
        value = _number(data[latest_index])
        if value is None or value < 0:
            return {"status": "invalid"}
        weights[key] = round(value / 100.0, 6)
    net_assets = None
    raw_net = named.get(_NET_ASSETS)
    if isinstance(raw_net, dict) and isinstance(raw_net.get("data"), list):
        data = raw_net["data"]
        if latest_index < len(data):
            value = _number(data[latest_index])
            net_assets = round(value, 4) if value is not None and value >= 0 else None
    gross = round(weights["equity"] + weights["bond"] + weights["cash"], 6)
    return {
        "status": "ok",
        "asset_mix": {
            "basis": "nav",
            "as_of": as_of,
            "weights": weights,
            "gross": gross,
            "leveraged": gross > 1.0,
            "other": round(1.0 - gross, 6),
            "net_assets_billion": net_assets,
        },
    }


# ── Industry allocation (HYPZ) ──────────────────────────────────────────────────────────


def parse_industry(payload: Any, as_of: str) -> dict:
    """The raw Chinese industry split for the report period `as_of`, or `unavailable`.

    ErrCode != 0 (the vendor's -999 included), an empty payload, an unreadable weight or a
    period mismatch all mean "no usable industry data"; only FSRQ == as_of rows count."""
    if not isinstance(payload, dict):
        return {"status": "unavailable"}
    try:
        if int(payload.get("ErrCode", 0) or 0) != 0:
            return {"status": "unavailable"}
    except (TypeError, ValueError):
        return {"status": "unavailable"}
    data = payload.get("Data")
    quarters = data.get("QuarterInfos") if isinstance(data, dict) else None
    if not isinstance(quarters, list):
        return {"status": "unavailable"}
    rows: list[dict] = []
    seen: set[str] = set()
    for quarter in quarters:
        info = quarter.get("HYPZInfo") if isinstance(quarter, dict) else None
        if not isinstance(info, list):
            continue
        for row in info:
            if not isinstance(row, dict):
                continue
            if str(row.get("FSRQ") or "").strip() != as_of:
                continue
            raw_weight = row.get("ZJZBL")
            if raw_weight is None or str(raw_weight).strip() in {"", "--", "-"}:
                continue
            weight = _percent(raw_weight)
            if weight is None or weight < 0:
                return {"status": "unavailable"}
            name = _clean_text(row.get("HYMC"), _NAME_MAX)
            if not name or name in seen or weight == 0:
                continue
            seen.add(name)
            rows.append({"name": name, "weight": round(weight, 6)})
    if not rows:
        return {"status": "unavailable"}
    rows.sort(key=lambda item: item["weight"], reverse=True)
    return {
        "status": "ok",
        "industry": {"as_of": as_of, "taxonomy": "cn_industry_raw", "rows": rows},
    }


# ── Top holdings (jjcc HTML inside a JS object) ─────────────────────────────────────────


class _TablesParser(HTMLParser):
    """Collect each `<h4>截止至：date</h4>` followed by one holdings `<table>`."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[dict] = []
        self._stamp: str | None = None
        self._in_h4 = False
        self._h4: list[str] = []
        self._table: dict | None = None
        self._row: dict | None = None
        self._in_cell = False
        self._cell: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "h4":
            self._in_h4 = True
            self._h4 = []
        elif tag == "table" and self._table is None:
            self._table = {"as_of": self._stamp, "headers": None, "rows": []}
        elif tag == "tr" and self._table is not None and self._row is None:
            self._row = {"cells": [], "header": False}
        elif tag in ("td", "th") and self._row is not None:
            self._in_cell = True
            self._cell = []
            if tag == "th":
                self._row["header"] = True
        elif tag == "br":
            if self._in_cell:
                self._cell.append(" ")
            elif self._in_h4:
                self._h4.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag == "h4":
            self._in_h4 = False
            found = _STAMP_RE.search("".join(self._h4))
            if found:
                self._stamp = found.group(1)
        elif tag in ("td", "th"):
            if self._row is not None and self._in_cell:
                self._row["cells"].append(" ".join("".join(self._cell).split()))
                self._in_cell = False
                self._cell = []
        elif tag == "tr":
            self._finish_row()
        elif tag == "table":
            self._finish_row()
            if self._table is not None and (
                self._table["headers"] is not None or self._table["rows"]
            ):
                self.tables.append(self._table)
            self._table = None

    def handle_data(self, data: str) -> None:
        if self._in_h4:
            self._h4.append(data)
        elif self._in_cell:
            self._cell.append(data)

    def _finish_row(self) -> None:
        row, self._row = self._row, None
        if row is None or self._table is None or not row["cells"]:
            return
        if row["header"] and self._table["headers"] is None:
            self._table["headers"] = row["cells"]
        elif not row["header"]:
            self._table["rows"].append(row["cells"])


def _apidata_content(text: str) -> str | None:
    """The `content` string of `var apidata={ content:"<html>", ...}` (a JS object, not JSON)."""
    match = _APIDATA_CONTENT_RE.search(text or "")
    if match is None:
        return None
    raw = match.group(1)
    try:
        decoded = json.loads('"' + raw + '"')
    except ValueError:
        decoded = raw.replace('\\"', '"').replace("\\/", "/").replace("\\\\", "\\")
    return decoded if isinstance(decoded, str) else None


def _norm_header(value: Any) -> str:
    return re.sub(r"\s+", "", html.unescape(str(value or "")))


def _market_for(symbol: str) -> str:
    """Exchange from the code's own rule; never guess. A-share 6/9 = SH, 0/2/3 = SZ,
    4/8 = Beijing; five digits = HK; letters (NVDA, BRK.B) = US."""
    if re.fullmatch(r"\d{6}", symbol):
        if symbol[0] in "69":
            return "SH"
        if symbol[0] in "023":
            return "SZ"
        if symbol[0] in "48":
            return "BJ"
        return ""
    if re.fullmatch(r"\d{5}", symbol):
        return "HK"
    if re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,11}", symbol):
        return "US"
    return ""


def _holdings_from_table(table: dict) -> list[dict]:
    headers = [_norm_header(cell) for cell in (table.get("headers") or [])]

    def _column(match) -> int:
        return next((i for i, header in enumerate(headers) if match(header)), -1)

    symbol_i = _column(lambda header: "代码" in header)
    name_i = _column(lambda header: "名称" in header)
    weight_i = _column(lambda header: "占净值" in header and "比例" in header)
    if -1 in (symbol_i, name_i, weight_i) or len({symbol_i, name_i, weight_i}) != 3:
        return []
    out: list[dict] = []
    seen: set[str] = set()
    for cells in table.get("rows") or []:
        if max(symbol_i, name_i, weight_i) >= len(cells):
            continue
        symbol = _clean_text(cells[symbol_i], 16).upper().replace(" ", "")
        market = _market_for(symbol)
        if not market or symbol in seen:
            continue
        weight = _percent(cells[weight_i])
        if weight is None or weight < 0 or weight > 1 or weight == 0:
            continue
        seen.add(symbol)
        out.append(
            {
                "symbol": symbol,
                "market": market,
                "name": _clean_text(cells[name_i], _NAME_MAX) or symbol,
                "weight": round(weight, 6),
            }
        )
    out.sort(key=lambda item: item["weight"], reverse=True)
    return out[:_MAX_HOLDINGS]


def parse_top_holdings(text: str, as_of: str) -> dict:
    """The top-10 table whose report date equals `as_of`.

    Only the table stamped with the asset-allocation period is trusted; an older table is
    `stale` (never written as the latest), anything unreadable is `unavailable`."""
    content = _apidata_content(text)
    if content is None:
        return {"status": "unavailable"}
    parser = _TablesParser()
    try:
        parser.feed(content)
        parser.close()
    except Exception:  # noqa: BLE001 - malformed vendor HTML is simply no data
        return {"status": "unavailable"}
    tables = [table for table in parser.tables if table.get("headers")]
    if not tables:
        return {"status": "unavailable"}
    matching = [table for table in tables if table.get("as_of") == as_of]
    if not matching:
        dated = [str(table.get("as_of")) for table in tables if table.get("as_of")]
        stale = any(stamp < as_of for stamp in dated)
        return {"status": "stale" if stale else "unavailable"}
    for table in matching:
        holdings = _holdings_from_table(table)
        if holdings:
            covered = round(sum(item["weight"] for item in holdings), 6)
            return {"status": "ok", "holdings": holdings, "covered": covered}
    return {"status": "unavailable"}


# ── Building, carrying over and parsing the stored part ─────────────────────────────────


def _base_part(stamp: str, fund_type: dict | None) -> dict:
    return {
        "source": SOURCE,
        "fetched_at": stamp,
        "as_of": None,
        "fund_type": fund_type,
        "skipped": None,
        "warnings": [],
        "coverage": {},
        "sectors": [],
        "holdings": [],
    }


def _skipped_part(stamp: str, fund_type: dict | None, reason: str) -> dict:
    part = _base_part(stamp, fund_type)
    part["skipped"] = reason
    return part


def _industry_total(industry: dict) -> float:
    return round(sum(float(row.get("weight") or 0) for row in industry.get("rows") or []), 6)


def parse(raw: dict, *, now: datetime | None = None) -> dict | None:
    """Build the stored part from already-parsed pieces; None = keep the old data.

    `raw` carries `fund_type`, `asset_allocation` (parse_asset_allocation's result), and the
    optional `industry` / `top_holdings` results. Never raises on odd data."""
    stamp = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    fund_type = raw.get("fund_type") or None
    family = (fund_type or {}).get("family") if isinstance(fund_type, dict) else None
    if family in ("money", "fof"):
        return _skipped_part(stamp, fund_type, SKIP_MONEY if family == "money" else SKIP_FOF)
    allocation = raw.get("asset_allocation") or {}
    if allocation.get("status") == "invalid":
        return None
    if allocation.get("status") != "ok" or not isinstance(allocation.get("asset_mix"), dict):
        return _skipped_part(stamp, fund_type, SKIP_NO_ASSET_MIX)
    mix = allocation["asset_mix"]
    as_of = str(mix.get("as_of") or "")
    warnings: list[str] = []
    industry = raw.get("industry") or {}
    if industry.get("status") == "ok" and isinstance(industry.get("industry"), dict):
        found_industry = industry["industry"]
    else:
        found_industry = None
        warnings.append(WARN_INDUSTRY)
    top = raw.get("top_holdings") or {}
    holdings = None
    covered = 0.0
    if top.get("status") == "ok" and top.get("holdings"):
        holdings = top["holdings"]
        covered = round(sum(float(item["weight"]) for item in holdings), 6)
    else:
        warnings.append(
            WARN_HOLDINGS_STALE if top.get("status") == "stale" else WARN_HOLDINGS_UNAVAILABLE
        )
    gross = float(mix.get("gross") or 0.0)
    coverage: dict = {
        "asset_known": gross,
        "undisclosed": round(max(0.0, 1.0 - gross), 6),
    }
    part = _base_part(stamp, fund_type)
    part.update(
        {
            "as_of": as_of,
            "warnings": _dedupe(warnings),
            "asset_mix": mix,
            "coverage": coverage,
        }
    )
    if found_industry is not None:
        part["industry"] = found_industry
        coverage["industry"] = _industry_total(found_industry)
    if holdings is not None:
        part["top_holdings"] = holdings
        part["top_holdings_as_of"] = as_of
        part["top_holdings_kind"] = "top10"
        part["top_holdings_covered"] = covered
        coverage["holdings"] = covered
    return part


def _carry_over(part: dict, old: dict | None) -> dict:
    """Keep a same-period old sub-part when today's read of it failed or was unavailable.

    Only data for the SAME `as_of` as the new asset mix is kept; an older report period is
    never carried forward as current. The warning for a carried sub-part is dropped with it."""
    if not isinstance(old, dict) or old.get("source") != SOURCE:
        return part
    as_of = part.get("as_of")
    if not as_of or old.get("as_of") != as_of:
        return part
    dropped: set[str] = set()
    coverage = part.setdefault("coverage", {})
    if "industry" not in part:
        industry = old.get("industry")
        if (
            isinstance(industry, dict)
            and industry.get("as_of") == as_of
            and isinstance(industry.get("rows"), list)
            and industry["rows"]
        ):
            part["industry"] = industry
            coverage["industry"] = _industry_total(industry)
            dropped.add(WARN_INDUSTRY)
    if "top_holdings" not in part:
        holdings = old.get("top_holdings")
        if old.get("top_holdings_as_of") == as_of and isinstance(holdings, list) and holdings:
            part["top_holdings"] = holdings
            part["top_holdings_as_of"] = as_of
            part["top_holdings_kind"] = old.get("top_holdings_kind") or "top10"
            covered = old.get("top_holdings_covered")
            if not isinstance(covered, (int, float)) or isinstance(covered, bool):
                covered = round(sum(float(item.get("weight") or 0) for item in holdings), 6)
            part["top_holdings_covered"] = covered
            coverage["holdings"] = covered
            dropped.update({WARN_HOLDINGS_STALE, WARN_HOLDINGS_UNAVAILABLE})
    if dropped:
        part["warnings"] = [w for w in part.get("warnings") or [] if w not in dropped]
    return part


# ── Fetching ────────────────────────────────────────────────────────────────────────────


def _fetch_pingzhong(code: str) -> str | None:
    url = _PINGZHONG_URL.format(code=code)
    referer = f"https://fund.eastmoney.com/{code}.html"
    try:
        return _get_text(url, _headers(referer))
    except Exception as exc:  # noqa: BLE001 - keep the last good part on any failure
        _log.info(
            "cn fund look-through: pingzhongdata failed for %s (%s)", code, type(exc).__name__
        )
        return None


def _fetch_hypz(code: str, year: int) -> dict | None:
    query = urllib.parse.urlencode({"fundCode": code, "year": year})
    try:
        text = _get_text(f"{_HYPZ_URL}?{query}", _headers(_FUND_REFERER, "application/json"))
        payload = json.loads(text)
    except Exception as exc:  # noqa: BLE001
        _log.info(
            "cn fund look-through: HYPZ failed for %s/%s (%s)", code, year, type(exc).__name__
        )
        return None
    return payload if isinstance(payload, dict) else None


def _fetch_jjcc(code: str, year: int) -> str | None:
    query = urllib.parse.urlencode(
        {"type": "jjcc", "code": code, "topline": 10, "year": year, "month": ""}
    )
    headers = _headers(
        f"https://fundf10.eastmoney.com/ccmx_{code}.html", "text/html, */*", ajax=True
    )
    try:
        return _get_text(f"{_JJCC_URL}?{query}", headers)
    except Exception as exc:  # noqa: BLE001
        _log.info(
            "cn fund look-through: jjcc failed for %s/%s (%s)", code, year, type(exc).__name__
        )
        return None


def _industry_for(code: str, as_of: str) -> dict:
    year = int(as_of[:4])
    for candidate in (year, year - 1):
        payload = _fetch_hypz(code, candidate)
        if payload is None:
            continue
        result = parse_industry(payload, as_of)
        if result.get("status") == "ok":
            return result
    return {"status": "unavailable"}


def _holdings_for(code: str, as_of: str) -> dict:
    text = _fetch_jjcc(code, int(as_of[:4]))
    if text is None:
        return {"status": "unavailable"}
    return parse_top_holdings(text, as_of)


def _old_has_usable_asset_mix(old: Any) -> bool:
    """Whether the stored part is a good, non-skipped eastmoney asset mix.

    A missing allocation on top of that is a broken answer (a 200 HTML page, an empty JS
    body), never new information — it must keep the old part and cool down instead of
    downgrading a good disclosure to `no_asset_mix`."""
    if not isinstance(old, dict) or old.get("source") != SOURCE or old.get("skipped"):
        return False
    mix = old.get("asset_mix")
    weights = mix.get("weights") if isinstance(mix, dict) else None
    if not isinstance(weights, dict):
        return False
    for key in _ASSET_SERIES:
        value = weights.get(key)
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)) and math.isfinite(float(value)) and value >= 0:
            return True
    return False


def _build_part(code: str, old: dict | None, now: datetime) -> tuple[bool, dict | None]:
    """Fetch one fund. `(False, None)` is a transient failure: keep the old part and cool down.

    `(True, part)` is a completed read (possibly skipped or partial) to store."""
    fund_type = _fund_type(code)
    family = (fund_type or {}).get("family") if isinstance(fund_type, dict) else None
    if family in ("money", "fof"):
        return True, parse({"fund_type": fund_type}, now=now)
    text = _fetch_pingzhong(code)
    if text is None:
        return False, None
    allocation = parse_asset_allocation(text)
    if allocation.get("status") == "invalid":
        return False, None
    if allocation.get("status") != "ok":
        if _old_has_usable_asset_mix(old):
            return False, None
        return True, parse({"fund_type": fund_type, "asset_allocation": allocation}, now=now)
    as_of = str(allocation["asset_mix"]["as_of"])
    raw = {
        "fund_type": fund_type,
        "asset_allocation": allocation,
        "industry": _industry_for(code, as_of),
        "top_holdings": _holdings_for(code, as_of),
    }
    part = parse(raw, now=now)
    if part is None:
        return False, None
    return True, _carry_over(part, old)


# ── Writing (the one choke) ─────────────────────────────────────────────────────────────


def apply_lookthrough(instrument_id: str, part: dict) -> dict | None:
    """Store a fetched CN look-through on a `cn_fund` instrument only; manual is refused."""
    if part.get("source") != SOURCE:
        raise ValueError(
            "only a fetched look-through is stored here; a person's goes to constituents"
        )
    store = InstrumentStore()
    inst = store.find_by_id(instrument_id)
    if inst is None:
        return None
    if (inst.get("price_source") or "").lower() != PRICE_SOURCE:
        raise ValueError("an eastmoney_fund look-through only applies to a cn_fund instrument")
    from backend.services.fund_lookthrough import apply_lookthrough as _store_part

    return _store_part(instrument_id, part)


# ── Refresh seam ────────────────────────────────────────────────────────────────────────


def _is_due(inst: dict, now: datetime) -> bool:
    part = inst.get("lookthrough") or {}
    try:
        fetched = datetime.fromisoformat(part["fetched_at"])
    except (KeyError, TypeError, ValueError):
        return True
    if fetched.tzinfo is None:
        fetched = fetched.replace(tzinfo=timezone.utc)
    age = now - fetched
    if part.get("skipped") in (SKIP_MONEY, SKIP_FOF):
        return age >= SKIPPED_RETRY_AFTER
    if part.get("skipped") == SKIP_NO_ASSET_MIX or part.get("warnings"):
        return age >= FALLBACK_RETRY_AFTER
    return age >= REFRESH_AFTER


def _targets(now: datetime) -> list[dict]:
    out: list[dict] = []
    for inst in InstrumentStore().all():
        if (inst.get("price_source") or "").lower() != PRICE_SOURCE:
            continue
        raw_id = str(inst.get("price_source_id") or "").strip()
        try:
            normalize_code(raw_id)
        except InvalidFundCode:
            continue
        if not _is_due(inst, now):
            continue
        if now - _FETCH_FAILURES.get(raw_id, _EPOCH) < FAILED_RETRY_AFTER:
            continue
        out.append(inst)
    return out


def refresh_now(now: datetime | None = None) -> dict:
    """Fetch every due `cn_fund` fund; the caller (fund_lookthrough.refresh) owns the flag."""
    now = now or datetime.now(timezone.utc)
    targets = _targets(now)
    if not targets:
        return {"checked": 0, "updated": 0}

    def _work(inst: dict) -> tuple[bool, dict | None]:
        return _build_part(
            str(inst.get("price_source_id") or "").strip(), inst.get("lookthrough"), now
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(targets), 8)) as pool:
        results = list(pool.map(_work, targets))
    updated = 0
    for inst, (ok, part) in zip(targets, results):
        code = str(inst.get("price_source_id") or "").strip()
        if not ok or part is None:
            _FETCH_FAILURES[code] = now
            continue
        _FETCH_FAILURES.pop(code, None)
        if apply_lookthrough(inst["id"], part) is not None:
            updated += 1
    _log.info("cn fund look-through: checked %d, updated %d", len(targets), updated)
    return {"checked": len(targets), "updated": updated}


def refresh() -> dict | None:
    """Flag-checked entry (off → None, nothing leaves the machine)."""
    from backend.services.feature_flags import enabled

    if not enabled("fund_lookthrough"):
        return None
    return refresh_now()


def clear_cache() -> None:
    """Reset the in-process failure cooldown map (tests, explicit refresh)."""
    _FETCH_FAILURES.clear()
