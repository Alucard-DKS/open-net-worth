---
title: Mainland China OTC funds are looked through by the asset mix they disclose
status: Accepted
date: 2027-01-02
deciders: repo owner + Claude agents (design reviewed adversarially before code)
---

# Mainland China OTC funds are looked through by the asset mix they disclose

## Context

Mainland China public open-end funds held outside an exchange (场外基金) are priced by the
built-in `cn_fund` service from the fund's daily unit NAV. The previous round taught the app to
recognise a bare six-digit code as such a fund, to resolve it with
`asset_subclass="mutual_fund"`, and to show it as a fund in the Holdings list. What it still did
not know is what is INSIDE the fund.

That gap bites hardest on Allocation and Rebalancing. A fund declared `asset_class="equity"` is
one equity row, even when its quarterly report says its net asset value is 20% stocks, 105%
bonds and a little cash; a "flexible allocation" fund can move between asset classes without
changing its row. Allocation, drift, Rebalancing and the risk sector/class checks then
overstate one class and miss the other. A person can describe a fund by hand
(`instrument.constituents`, the 2026-11-23 ADR), but that is a saved X-ray split by sector or
region — it says nothing about the fund's stock/bond/cash mix, and nobody should have to type
quarterly reports in.

Eastmoney/Fund (天天基金) publishes, for each fund, the latest report's asset allocation
(stock, bond and cash as shares of net assets), its industry split, its top 10 holdings and
its fund type on public pages. This round reads those pages and feeds the disclosed asset mix
into the allocation-shaped consumers. It adds no `asset_class="fund"`: `asset_class` is the
economic exposure an allocation target and a risk figure talk about, while the wrapper is
already carried by `asset_subclass="mutual_fund"`. A fund's look-through produces `equity`
and `bond` exposure on the same axis every other holding uses.

## Decision

Beneath the existing release flag **`fund_lookthrough`** (default off). No new flag.

### 1. Source, cadence and what is stored

The data comes from four Eastmoney/Fund public pages: `fund.eastmoney.com/pingzhongdata/<code>.js`
for the asset allocation (`Data_assetAllocation` — matched by exact variable name, not the
`Data_assetAllocationCurrency` sibling) which gives the stock/bond/cash shares;
`api.fund.eastmoney.com/f10/HYPZ/` for the industry split;
`fundf10.eastmoney.com/FundArchivesDatas.aspx?type=jjcc` for the top 10 holdings; and
`fundsuggest.eastmoney.com` for the fund type.

These are quarterly disclosures, published through an unofficial, unlicensed page interface.
They can lag a quarter, be revised, or stop being served, and the provider gives no
availability guarantee. The app stores only the newest period and shows its reporting date and
source in the UI.

The fetched part lives in the instrument's existing JSON payload, `instrument.lookthrough`,
beside the Yahoo ETF part; no schema migration. The Yahoo shape stays as it is. A `cn_fund` part
carries:

```jsonc
{
  "source": "eastmoney_fund",
  "fetched_at": "2027-01-02T00:00:00+00:00",
  "as_of": "2026-09-30",
  "fund_type": {"raw": "混合型-灵活", "family": "hybrid", "code": "002"},
  "skipped": null,          // or "money_market_fund" | "fof" | "no_asset_mix"
  "warnings": [],           // e.g. "holdings_stale", "industry_unavailable"
  "asset_mix": {
    "basis": "nav",
    "as_of": "2026-09-30",
    "weights": {"equity": 0.2, "bond": 1.05, "cash": 0.05}, // of NAV, raw
    "gross": 1.3,
    "leveraged": true,
    "other": -0.3
  },
  "industry": {"as_of": "2026-09-30", "taxonomy": "cn_industry_raw",
               "rows": [{"name": "制造业", "weight": 0.2}]},
  "top_holdings": [{"symbol": "000000", "market": "SH", "name": "Example Co", "weight": 0.06}],
  "top_holdings_as_of": "2026-09-30",
  "top_holdings_kind": "top10",
  "top_holdings_covered": 0.42,
  "coverage": {"asset_known": 1.3, "industry": 0.2, "holdings": 0.42, "undisclosed": 0.0},
  "sectors": [],
  "holdings": []
}
```

- `asset_mix.weights` are **shares of net asset value** as disclosed, kept raw: a bond-heavy
  fund's weights may sum above 1 (leverage), which is stored as reported and not clamped.
  `gross` is their sum; `other` is the residual the report's total leaves.
- `industry` is the Chinese classification exactly as disclosed. It is never written into
  `sectors`, which is the canonical GICS-style axis the X-ray reads.
- `top_holdings` is its own key. It is **never** written into `holdings`, so the existing
  single-name concentration (`concentration_lookthrough`) cannot consume a partial top-10 list
  as if it were a holding map. `sectors` and `holdings` stay empty for a `cn_fund` row.
- A top-10 list is written only when its reporting date matches the asset-mix period; a stale
  list is omitted (or flagged with `holdings_stale`), never passed off as current. Industry rows
  are omitted when their date differs from `asset_mix.as_of`.
- Money-market funds (`skipped="money_market_fund"`) and funds of funds (`skipped="fof"`) are
  not given a usable asset mix. QDII funds and ETF feeder funds are not skipped structurally;
  their coverage is often low and the rule below falls them back.
- External text goes through the shared untrusted-text sanitiser and one-line/length caps.
  Parsing uses the standard library only; HTTP goes through the existing pinned fetch, trust
  store, size cap, timeout and Referer. A failed fetch keeps the last good part rather than
  clearing it, and a re-fetch reuses the stored industry/top-10 parts only when their report
  date matches the new `asset_mix.as_of`. A normal part is due again after 30 days — a check
  about once a month; the quarterly cadence is when the report is published, not how often the
  app polls. A failed fetch cools down in-process before the fund is asked again, so a page
  load never re-asks for every fund; funds skipped or returned without a usable mix have their
  own re-check timing. Refresh rides the existing enrich call
  (`prices.enrich_instrument_sectors()` → `fund_lookthrough.refresh()`), now also targeting
  `cn_fund` funds; there is no new tool or route. While the flag is off, no request is made.

New `cn_fund` funds resolved from their six-digit code also take a default `asset_class` from
their declared fund type (an explicit bond fund becomes `bond`, everything else `equity`);
existing rows are never reclassified in bulk, and a caller's explicit `asset_class` still wins.
The declared type is only the fallback class and the residual sink below.

### 2. One authority for the exposure: `services/asset_exposure.py`

The module is the only place a fund's stored asset mix becomes allocation exposure. It reads
`fund_lookthrough` once; with the flag off it does not even read the instrument store and
returns each row as the single slice `[(asset_class or "equity", 1.0)]` — the old numbers,
bit for bit.

It applies the look-through only to a fund that is a `cn_fund` (or `mutual_fund`) row whose
`lookthrough.source == "eastmoney_fund"`, with no `skipped` and usable `asset_mix.weights`.
Every other fund — a Yahoo ETF, a fund with saved `constituents`, a fund with no fetched part
— keeps its own class. The rules on the weights:

1. Take only `equity`, `bond` and `cash`; a negative or non-numeric share falls back.
2. `S = equity + bond + cash`. `S < 0.8` (too little disclosed) or `S > 3.0` (implausible)
   falls back to the declared class.
3. `S > 1`: normalise the three shares by `S`, so a leveraged fund is not counted at more
   than its whole value; the raw figures stay in `asset_mix` for the UI to explain the
   leverage.
4. `S <= 1`: the residual `1 - S` is added to the fund's declared `asset_class` — only when
   that class is `equity`, `bond` or `cash`, otherwise the fund falls back.
5. Remove `cash`: the fund's own cash is part of the fund, not the investor's spending cash,
   so it is not a slice of the book's allocation. The remaining non-cash exposure is
   normalised to sum to 1. If nothing non-cash remains, the fund falls back.

The result therefore carries only `equity` and `bond` slices (floating-point tolerance around
a sum of 1). The fund's whole value stays in the book and in the denominator: totals, holding
amounts, profit and loss and weights are untouched, and no `asset_class` is written back to
the database. Saved `constituents` do not drive this exposure: they remain the manual X-ray and
concentration look-through.

Consumers, all reading the same authority:

- `rebalance._book_by_class` — the class book Rebalancing and drift are planned against;
- `portfolio_analytics._drift` — allocation drift;
- `investments_book._sections` — each section's class slices (one fund may appear in more
  than one section; the sections still add up to the grand total);
- `risk_signals._class_and_sector` — class grouping in the risk checks.

`portfolio_analytics._class_and_liquidity` (the Overview's all-net-worth allocation) and the
asset-class history are deliberately unchanged: they describe the whole book, not what is
invested. Trades are still proposed as amounts per asset class and never written as orders or
positions; with no targets Rebalancing still returns `no_targets`.

The book and plan responses gain an optional top-level
`lookthrough = {"funds": <funds counted by the disclosed mix>, "as_of": "<latest period or null>"}`
only when at least one fund is actually counted that way. With the flag off, or with every fund
falling back, the field is absent, so old payloads and assertions are unchanged. The frontend
only displays that server field and never decides the basis itself.

### 3. Scope and boundaries

- **Money-market funds and funds of funds** are skipped structurally: their disclosures do not
  fit this rule (money-market funds report income per 10,000 units, not an asset mix).
- **QDII and ETF feeder funds** are read like any other fund but commonly disclose only part
  of the mix; the `0.8` floor falls them back to the declared class.
- **Top 10 holdings are display only.** They are shown on the fund's asset page and never used
  for single-name concentration; that keeps the "at least" maths of the 2026-11-23 ADR
  untouched and avoids treating a partial list as the fund's full holdings.
- **The Chinese industry split is display only.** It never enters `sectors`, the GICS sector
  bars of Sector & geography, or the risk sector finding. On that axis a `cn_fund` keeps its
  own classification, as before.
- **Yahoo ETFs keep their existing behaviour** on the X-ray and concentration. No Yahoo fund
  receives asset-class look-through from this round.
- The fund's asset page gets a **Fund holdings** card (zh: 基金持仓分布): **Asset allocation**
  "as reported, as a % of the fund's net asset value (NAV), not normalized — figures can total
  more than 100%", **Industry breakdown** (raw industry names, not GICS), **Top 10 holdings**
  (their total of NAV; the rest is not disclosed), **Source: fund periodic reports**,
  **Data as of …**, the not-disclosed share, gross exposure when leveraged, and the skip
  reason when there is no data (money-market fund, fund of funds, no asset allocation
  disclosed). A positive `other` residual is shown only as the not-disclosed coverage (never as
  a separate "other assets" line); a negative `other` appears as other net liabilities beside
  the gross-exposure/leverage note. The card is shown only while `fund_lookthrough` is on and
  the stored part is an `eastmoney_fund` disclosure (a Yahoo fund's part never makes this
  card); with the flag off a stored part is not displayed. It is not rendered for a non-fund
  or a fund with no fetched part yet, and not when the part has nothing to show. Its
  disclaimer says the data is from the latest periodic reports, may be incomplete or out of
  date, and is not investment advice. It never presents the data as real-time or complete.
- Allocation and Rebalancing share one note, shown only when the server sends the
  `lookthrough` field: **Look-through basis (includes what the funds hold)**, **Data as of
  {date}**, and the plain explanation that funds with a disclosed mix are split by it, cash
  inside funds is combined into non-cash exposure, and funds without a disclosure or not
  supported stay in their own class.

### 4. Flag and seams

`fund_lookthrough` is reused, still default off. Its description now covers both the
exchange-traded X-ray and the mainland fund asset mix; `remove_by` is extended to 2027-06-30
so the acceptance and both-ways tests can run. Off restores the old code path everywhere.

Seams: `asset_exposure` (reads the flag once; consumers never each read it);
`fund_lookthrough.refresh` (no outbound call while off, now covering `cn_fund`);
`services.asset_detail` returns the stored part as `fund_lookthrough`, and the asset page shows
the card only while the flag is on; the frontend's enrich trigger includes fund rows so a new
fund is picked up. The X-ray, risk sector finding and single-name concentration are unchanged.

## Relation to the 2026-11-23 ADR

`2026-11-23-a-fund-is-looked-through-by-what-the-price-source-says-it-holds` establishes the
fetched look-through beside a person's `constituents`, the one-write choke and the
Yahoo-sourced X-ray, risk sector finding and single-name concentration. This ADR adds a new
axis — the fund's asset-class exposure for Allocation, drift, Rebalancing and risk class — and
a second data source (Eastmoney/Fund public pages for mainland OTC funds), under the same
flag and in the same `instrument.lookthrough` payload as additive keys. It does not change the
Yahoo path, manual `constituents` precedence on the X-ray, or the X-ray's GICS sector axis.

## Consequences

- A mixed or bond fund with a disclosed mix is counted by what it actually holds, so
  Allocation, drift, Rebalancing and the class risk checks stop treating it as one declared
  class. Turning the flag on can move drift and proposed trades at once.
- A fund's full value still counts once; no total, amount or weight in the book changes.
- Allocations are only as current as the latest quarterly report, and the provider's pages are
  unlicensed and may change or fail. A failed fetch keeps the last good part, which then says
  its old `as_of`; the response's `lookthrough.as_of` and the card's reporting period say so.
- The residual on an under-disclosed fund is attributed to the fund's own declared class, so
  a low-coverage fund behaves like the old classification.
- Leveraged bond funds are normalised rather than counted above 100%, and a fund's internal
  cash never becomes part of the investor's allocation.
- No schema migration, no new store or tool; turning the flag off removes the look-through
  numbers and the `lookthrough` field without touching stored instruments.

## Alternatives rejected

- **Add `asset_class="fund"`.** The wrapper is not an economic exposure: every allocation
  target would gain a class nobody sets, every existing book's allocation would shift, and
  rebalancing would have nothing to trade toward. `asset_subclass="mutual_fund"` already
  identifies the wrapper, and `asset_class` stays the exposure axis.
- **Keep the fund's cash as a `Cash` slice.** Portfolio targets describe the investor's own
  allocation, not the fund manager's cash buffer; counting fund cash in the book's allocation
  would make a tactical fund look like part of the owner's cash. The rule removes it and
  normalises the rest.
- **Write the Chinese industry split into `sectors` or top holdings into `holdings`.** A raw
  Chinese taxonomy is not the canonical GICS axis the X-ray and the sector finding agree on,
  and a quarterly top-10 list is partial; writing either would silently move the X-ray and
  single-name concentration to different numbers.
- **A second flag for mainland funds.** The same user-facing switch gates the same fetched
  look-through and must restore the old numbers when off; two flags would double the both-ways
  test surface and let one screen look through while another did not.
- **Auto-set targets or resize trades from the disclosed mix.** Trades stay amounts per asset
  class against the owner's targets; the app never writes a holding, an order or a target.
