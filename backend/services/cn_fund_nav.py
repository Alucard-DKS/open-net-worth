"""Built-in daily NAV provider for mainland China public open-end funds.

This module owns every Eastmoney/Fund detail: request construction, parsing, cache TTLs,
pagination and health. The rest of the app only uses the ordinary quote/history shapes.

    GET https://api.fund.eastmoney.com/f10/lsjz?fundCode=<6 digits>&pageIndex=1&pageSize=20

Only the confirmed unit NAV (``DWJZ``) values a holding; the accumulated NAV (``LJJZ``)
never substitutes for it. These funds publish once per valuation day, so there is no
intraday tape: the 1D view compares the latest two confirmed NAVs, and longer windows use
the confirmed daily series (backfilled through the same history endpoint). The public
endpoint is undocumented and has no availability guarantee; a failed refresh keeps a
clearly marked last-known result and never fabricates zero.
"""

from __future__ import annotations

import html
import json
import logging
import math
import re
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from typing import Any

from backend.core.pinned_http import pinned_urlopen
from backend.core.untrusted import sanitize_untrusted

log = logging.getLogger(__name__)

PRICE_SOURCE = "cn_fund"
PROVIDER = "eastmoney_fund"
CURRENCY = "CNY"
PAGE_SIZE = 20
_MAX_PAGES = 120  # a safety fuse for MAX; the normal response's TotalCount is the real cap

_CODE_RE = re.compile(r"\d{6}")
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_LSJZ_URL = "https://api.fund.eastmoney.com/f10/lsjz"
_SEARCH_URL = "https://fundsuggest.eastmoney.com/FundSearch/api/FundSearchAPI.ashx"
_HEADERS = {
    "User-Agent": "OpenNetWorth/1.0 (+https://opennetworth.ai)",
    "Accept": "application/json",
    "Referer": "https://fundf10.eastmoney.com/",
}
_TIMEOUT_SECS = 8.0
_MAX_BODY_BYTES = 256 * 1024
_QUOTE_TTL_SECS = 300.0
_HISTORY_TTL_SECS = 1800.0
_FAILURE_TTL_SECS = 60.0
_PROFILE_TTL_SECS = 24 * 3600.0
_HISTORY_PAGE_WORKERS = 4

# Timeframes the app charts. 1D is the latest two confirmed NAVs, never an intraday claim.
_TIMEFRAMES = {"1D", "5D", "1M", "6M", "YTD", "1Y", "5Y", "MAX"}
_CALENDAR_DAYS = {"5D": 7, "1M": 31, "6M": 183, "1Y": 366, "5Y": 1827}

_cache_lock = threading.Lock()
_quote_cache: dict[str, tuple[float, dict | None]] = {}
_history_cache: dict[tuple[str, str], tuple[float, list[dict]]] = {}
_profile_cache: dict[str, tuple[float, dict]] = {}
_health: dict[str, Any] = {
    "last_ok_at": None,
    "last_error_at": None,
    "failure_streak": 0,
    "last_error": None,
}


class InvalidFundCode(ValueError):
    """The supplied value is not a six-digit mainland public-fund code."""


def normalize_code(code: Any) -> str:
    """Canonical six-digit fund code, or ``InvalidFundCode`` (never a URL fragment)."""
    value = str(code or "").strip()
    if not _CODE_RE.fullmatch(value):
        raise InvalidFundCode("a mainland public fund code must be exactly six digits")
    return value


def clean_untrusted_text(value: Any, cap: int = 120) -> str:
    """Vendor text that may reach the UI/model (fund name, type): entity-decode, the shared
    untrusted-text sanitiser, then one line capped at `cap` characters."""
    text = html.unescape(str(value or ""))
    text = sanitize_untrusted(text, max_len=cap * 4)
    return " ".join(_CONTROL_RE.sub(" ", text).split())[:cap]


def _get_json(url: str) -> dict:
    """GET one small JSON document via the repo's pinned, SSRF-guarded HTTP client."""
    with pinned_urlopen(url, headers=_HEADERS, timeout=_TIMEOUT_SECS) as response:
        status = int(getattr(response, "status", None) or getattr(response, "code", 0) or 0)
        body = response.read(_MAX_BODY_BYTES + 1)
    if status >= 400:
        raise RuntimeError(f"HTTP {status}")
    if len(body) > _MAX_BODY_BYTES:
        raise RuntimeError("response too large")
    payload = json.loads(body.decode("utf-8-sig"))
    if not isinstance(payload, dict):
        raise RuntimeError("expected a JSON object")
    return payload


def _record_success() -> None:
    now = datetime.now(timezone.utc).isoformat()
    with _cache_lock:
        _health.update(last_ok_at=now, failure_streak=0, last_error=None)


def _record_failure(exc: Exception | str) -> None:
    now = datetime.now(timezone.utc).isoformat()
    text = exc if isinstance(exc, str) else str(exc) or type(exc).__name__
    with _cache_lock:
        _health.update(
            last_error_at=now,
            failure_streak=int(_health.get("failure_streak") or 0) + 1,
            last_error=text[:160],
        )


def provider_health() -> dict:
    """The built-in data source's call health, for the connector card."""
    with _cache_lock:
        return dict(_health)


def _positive_number(raw: Any) -> float | None:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value > 0 else None


def parse_nav_rows(payload: Any, code: str) -> list[dict]:
    """Valid ``{nav_date, nav, ...}`` rows, newest first as published."""
    if not isinstance(payload, dict):
        return []
    try:
        if int(payload.get("ErrCode", 0) or 0) != 0:
            return []
    except (TypeError, ValueError):
        return []
    data = payload.get("Data")
    if not isinstance(data, dict) or not isinstance(data.get("LSJZList"), list):
        return []
    out: list[dict] = []
    seen: set[str] = set()
    for row in data["LSJZList"]:
        if not isinstance(row, dict):
            continue
        nav_date = str(row.get("FSRQ") or "").strip()
        if not _DATE_RE.fullmatch(nav_date) or nav_date in seen:
            continue
        nav = _positive_number(row.get("DWJZ"))
        if nav is None:
            continue
        try:
            if date.fromisoformat(nav_date) is None:
                continue
        except ValueError:
            continue
        seen.add(nav_date)
        item: dict = {"code": code, "nav": nav, "nav_date": nav_date, "currency": CURRENCY}
        accumulated = _positive_number(row.get("LJJZ"))
        if accumulated is not None:
            item["accumulated_nav"] = accumulated
        out.append(item)
    return out


def _page_url(code: str, page: int) -> str:
    query = urllib.parse.urlencode({"fundCode": code, "pageIndex": page, "pageSize": PAGE_SIZE})
    return f"{_LSJZ_URL}?{query}"


def _page(code: str, page: int) -> tuple[list[dict], int | None]:
    payload = _get_json(_page_url(code, page))
    rows = parse_nav_rows(payload, code)
    raw_total = payload.get("TotalCount")
    try:
        total = int(raw_total) if raw_total is not None else None
    except (TypeError, ValueError):
        total = None
    return rows, total


def _latest_uncached(code: str) -> dict | None:
    try:
        rows, _total = _page(code, 1)
    except Exception as exc:  # noqa: BLE001 - a price provider degrades to last-known
        _record_failure(exc)
        log.warning("cn_fund_nav: NAV fetch failed for %s (%s)", code, type(exc).__name__)
        return None
    if not rows:
        _record_failure("no usable confirmed NAV")
        return None
    _record_success()
    latest = rows[0]
    quote = dict(latest)
    for older in rows[1:]:
        if older["nav_date"] < latest["nav_date"]:
            quote["prev_nav"] = older["nav"]
            quote["prev_nav_date"] = older["nav_date"]
            break
    return quote


def latest_quote(code: str) -> dict | None:
    """One uncached read of the latest confirmed NAV (validates the fund code first)."""
    try:
        normalized = normalize_code(code)
    except InvalidFundCode:
        return None
    return _latest_uncached(normalized)


def fetch_latest(code: str) -> dict | None:
    """Latest confirmed quote, cached briefly (NAV changes at most once a valuation day)."""
    normalized = normalize_code(code)
    now = time.monotonic()
    with _cache_lock:
        hit = _quote_cache.get(normalized)
    if hit is not None:
        age = now - hit[0]
        if (hit[1] is not None and age < _QUOTE_TTL_SECS) or (
            hit[1] is None and age < _FAILURE_TTL_SECS
        ):
            return dict(hit[1]) if hit[1] is not None else None
    quote = latest_quote(normalized)
    with _cache_lock:
        _quote_cache[normalized] = (now, quote)
    return dict(quote) if quote is not None else None


def fetch_many(codes: list[str]) -> dict[str, dict]:
    """Valid codes mapped to fetched quotes; invalid or unavailable codes are simply absent."""
    out: dict[str, dict] = {}
    for raw in codes or []:
        try:
            code = normalize_code(raw)
        except InvalidFundCode:
            continue
        quote = fetch_latest(code)
        if quote is not None:
            out[code] = quote
    return out


def _since_for(timeframe: str, today: date | None = None) -> date | None:
    today = today or datetime.now(timezone.utc).date()
    if timeframe == "MAX":
        return None
    if timeframe == "YTD":
        return today.replace(month=1, day=1)
    days = _CALENDAR_DAYS.get(timeframe)
    if days is None:
        return None
    return today - timedelta(days=days)


def _pages_for(timeframe: str, total: int | None) -> int:
    total_pages = math.ceil(total / PAGE_SIZE) if total and total > 0 else None
    if timeframe == "MAX":
        return min(_MAX_PAGES, total_pages) if total_pages else _MAX_PAGES
    if timeframe == "YTD":
        now = datetime.now(timezone.utc).date()
        days = (now - now.replace(month=1, day=1)).days + 1
    else:
        days = _CALENDAR_DAYS.get(timeframe, 365)
    # Trading days are fewer than calendar days; one spare page absorbs holidays/extra rows.
    estimated = max(1, math.ceil(((days * 5 / 7) + 5) / PAGE_SIZE))
    estimated = min(_MAX_PAGES, estimated)
    return min(estimated, total_pages) if total_pages else estimated


def _fetch_network_history(code: str, timeframe: str) -> list[dict]:
    first_rows, total = _page(code, 1)
    if not first_rows:
        return []
    pages = _pages_for(timeframe, total)
    pages = max(1, min(pages, _MAX_PAGES))
    rows: list[dict] = list(first_rows)
    if pages > 1:
        with ThreadPoolExecutor(max_workers=min(_HISTORY_PAGE_WORKERS, pages - 1)) as pool:
            for older, _ in pool.map(lambda p: _page(code, p), range(2, pages + 1)):
                rows.extend(older)
    since = _since_for(timeframe)
    unique: dict[str, dict] = {}
    for row in rows:
        nav_date = row["nav_date"]
        if since is not None and date.fromisoformat(nav_date) < since:
            continue
        unique[nav_date] = {"date": nav_date, "price": row["nav"]}
    return [unique[d] for d in sorted(unique)]


def _local_history(code: str, timeframe: str) -> list[dict]:
    from backend.db.price_history_store import PriceHistoryStore

    since = _since_for(timeframe)
    rows = PriceHistoryStore().series(code, since=since.isoformat() if since is not None else None)
    return [{"date": p["date"], "price": p["price"]} for p in rows]


def _record_history(code: str, points: list[dict]) -> None:
    if not points:
        return
    try:
        from backend.db.price_history_store import PriceHistoryStore

        PriceHistoryStore().record_backfill_series(code, points, source="backfill")
    except Exception as exc:  # noqa: BLE001 - a read still has its live points if persistence fails
        log.warning("cn_fund_nav: history cache write failed for %s (%s)", code, type(exc).__name__)


def _unavailable(reason: str) -> dict:
    return {
        "provider": None,
        "state": "unavailable",
        "as_of": None,
        "degraded_reason": reason,
        "points": [],
    }


def _latest_pair(code: str) -> list[dict]:
    quote = fetch_latest(code)
    if quote is None:
        return []
    points = [
        {"date": quote["nav_date"], "price": quote["nav"]},
    ]
    prev_nav = quote.get("prev_nav")
    prev_date = quote.get("prev_nav_date")
    if prev_nav is not None and prev_date and prev_date != quote["nav_date"]:
        points.insert(0, {"date": prev_date, "price": prev_nav})
    return points


def fetch_history(code: str, timeframe: str) -> dict:
    """A chart-shaped confirmed-NAV result. 1D is the latest pair, not an intraday tape.

    Longer ranges fetch the real published NAV history (bounded, paginated), cache it in
    process and add missing dated points to the ordinary price-history store. If the
    upstream fails, already recorded/stored points are returned as explicitly stale.
    """
    try:
        normalized = normalize_code(code)
    except InvalidFundCode:
        return _unavailable("invalid_code")
    timeframe = str(timeframe or "1M").upper()
    if timeframe not in _TIMEFRAMES:
        return _unavailable("invalid_timeframe")
    if timeframe == "1D":
        points = _latest_pair(normalized)
        if not points:
            return _unavailable("upstream_unavailable")
        return {
            "provider": PROVIDER,
            "state": "live",
            "as_of": points[-1]["date"],
            "degraded_reason": None,
            "points": points,
        }

    key = (normalized, timeframe)
    now = time.monotonic()
    with _cache_lock:
        hit = _history_cache.get(key)
    if hit is not None and now - hit[0] < (_HISTORY_TTL_SECS if hit[1] else _FAILURE_TTL_SECS):
        points = [dict(p) for p in hit[1]]
        if not points:
            local = _local_history(normalized, timeframe)
            if local:
                return {
                    "provider": PROVIDER,
                    "state": "stale",
                    "as_of": local[-1]["date"],
                    "degraded_reason": "local_history",
                    "points": local,
                }
        return {
            "provider": PROVIDER if points else None,
            "state": "live" if points else "unavailable",
            "as_of": points[-1]["date"] if points else None,
            "degraded_reason": None if points else "upstream_unavailable",
            "points": points,
        }
    try:
        points = _fetch_network_history(normalized, timeframe)
        if not points:
            raise RuntimeError("no usable confirmed NAV history")
        _record_success()
        _record_history(normalized, points)
        with _cache_lock:
            _history_cache[key] = (now, [dict(p) for p in points])
        return {
            "provider": PROVIDER,
            "state": "live",
            "as_of": points[-1]["date"],
            "degraded_reason": None,
            "points": points,
        }
    except Exception as exc:  # noqa: BLE001 - fall back to recorded points, flagged stale
        _record_failure(exc)
        log.warning(
            "cn_fund_nav: history fetch failed for %s/%s (%s)",
            normalized,
            timeframe,
            type(exc).__name__,
        )
        with _cache_lock:
            _history_cache[key] = (now, [])
        local = _local_history(normalized, timeframe)
        if local:
            return {
                "provider": PROVIDER,
                "state": "stale",
                "as_of": local[-1]["date"],
                "degraded_reason": "local_history",
                "points": local,
            }
        return _unavailable("upstream_unavailable")


def parse_search_profile(payload: Any, code: str) -> dict | None:
    """The exact fund match for `code` in a fuzzy search answer: name and type.

    The search endpoint is fuzzy (``key=000001`` also returns a bank), so a row is usable
    only when its CODE is the exact six-digit code AND it is a fund — a stock/bond row with
    the same code must never lend its name or type to a fund."""
    if not isinstance(payload, dict):
        return None
    for item in payload.get("Datas") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("CODE") or "").strip() != code:
            continue
        if str(item.get("CATEGORYDESC") or "").strip() != "基金":
            continue
        base = item.get("FundBaseInfo")
        base = base if isinstance(base, dict) else {}
        # Vendor text is untrusted: the name/type are stored and shown in asset detail, so
        # they are entity-decoded, sanitised and single-line capped before leaving here.
        name = clean_untrusted_text(item.get("NAME") or base.get("SHORTNAME"), 80)
        ftype = clean_untrusted_text(base.get("FTYPE") or item.get("FTYPE"), 120)
        fundtype = clean_untrusted_text(base.get("FUNDTYPE") or item.get("FUNDTYPE"), 16)
        if not (name or ftype or fundtype):
            return None
        return {"name": name, "ftype": ftype, "fundtype": fundtype}
    return None


def classify_fund_type(ftype: Any, fundtype: Any) -> dict | None:
    """The documented fund-type family from the vendor's FTYPE text / FUNDTYPE code.

    Families: money (货币型 / 005), fof (FTYPE starts FOF), bond (债券型 / 003), qdii
    (QDII / 007), index (指数型), equity (股票型 / 001), hybrid (混合型 / 002), other.
    The vendor's numeric code wins over the text only where the two disagree: 007 is a
    QDII wrapper even when its FTYPE reads 指数型-海外股票."""
    # Clean again here: `classify_fund_type` is public and a caller may pass vendor text that
    # never went through `parse_search_profile`. Matching runs on the sanitised text.
    raw = clean_untrusted_text(ftype, 120)
    code = clean_untrusted_text(fundtype, 16)
    if not raw and not code:
        return None
    upper = raw.upper()
    if raw.startswith("货币型") or code == "005":
        family = "money"
    elif upper.startswith("FOF"):
        family = "fof"
    elif raw.startswith("债券型") or code == "003":
        family = "bond"
    elif upper.startswith("QDII") or code == "007":
        family = "qdii"
    elif raw.startswith("指数型"):
        family = "index"
    elif raw.startswith("股票型") or code == "001":
        family = "equity"
    elif raw.startswith("混合型") or code == "002":
        family = "hybrid"
    else:
        family = "other"
    return {"raw": raw, "family": family, "code": code}


def default_asset_class(fund_type: Any) -> str:
    """A new fund's default economic class: explicitly bond-like → bond, everything else equity."""
    family = (fund_type or {}).get("family") if isinstance(fund_type, dict) else None
    return "bond" if family == "bond" else "equity"


def lookup_fund_profile(code: str) -> dict | None:
    """The confirmed search row (name, FTYPE, FUNDTYPE), cached for a day.

    None when the search endpoint cannot confirm the exact fund; callers degrade to the name
    or type they already know rather than failing the NAV read."""
    normalized = normalize_code(code)
    now = time.monotonic()
    with _cache_lock:
        hit = _profile_cache.get(normalized)
    if hit is not None and now - hit[0] < _PROFILE_TTL_SECS:
        return dict(hit[1])
    query = urllib.parse.urlencode({"m": 1, "key": normalized})
    try:
        payload = _get_json(f"{_SEARCH_URL}?{query}")
    except Exception as exc:  # noqa: BLE001 - the name/type is optional; NAV is authoritative
        log.warning("cn_fund_nav: search lookup failed for %s (%s)", normalized, type(exc).__name__)
        return None
    profile = parse_search_profile(payload, normalized)
    if profile:
        with _cache_lock:
            _profile_cache[normalized] = (now, profile)
    return dict(profile) if profile else None


def lookup_name(code: str) -> str:
    """Fund's published short name, or "" when the search endpoint cannot confirm it."""
    profile = lookup_fund_profile(code)
    return (profile or {}).get("name") or ""


def lookup_fund_type(code: str) -> dict | None:
    """The fund type backing a prior `lookup_name`/`lookup_fund_profile` call, cache only.

    Reading only the cache keeps `fetch_facts` free of a second network call (and keeps
    tests that stub `lookup_name` offline): a missing profile simply means no type yet."""
    try:
        normalized = normalize_code(code)
    except InvalidFundCode:
        return None
    now = time.monotonic()
    with _cache_lock:
        hit = _profile_cache.get(normalized)
    if hit is None or now - hit[0] >= _PROFILE_TTL_SECS:
        return None
    return classify_fund_type(hit[1].get("ftype"), hit[1].get("fundtype"))


def fetch_facts(code: str) -> dict | None:
    """Facts a confirmed pin implies for InstrumentStore/resolve: CNY, wrapper and name."""
    try:
        normalize_code(code)
    except InvalidFundCode:
        return None
    quote = fetch_latest(code)
    if quote is None:
        return None
    facts: dict = {
        "quote_currency": CURRENCY,
        "asset_subclass": "mutual_fund",
        "precision": 4,
    }
    name = lookup_name(code)
    if name:
        facts["name"] = name
    fund_type = lookup_fund_type(code)
    if fund_type:
        facts["fund_type"] = fund_type
        facts["asset_class"] = default_asset_class(fund_type)
    return facts


def clear_cache() -> None:
    """Reset memoized quotes/history/names and provider health (tests, explicit refresh)."""
    with _cache_lock:
        _quote_cache.clear()
        _history_cache.clear()
        _profile_cache.clear()
        _health.update(last_ok_at=None, last_error_at=None, failure_streak=0, last_error=None)
