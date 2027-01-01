---
title: Price sources — Yahoo Finance, CoinGecko & fund NAVs
description: Where live market prices and Chinese OTC fund NAVs come from, how to add an optional CoinGecko API key, and what is sent out to get a price.
category: connectors
order: 10
audience: [user]
status: stable
related: [troubleshooting/prices-arent-updating, features/investments, operations/security-and-privacy]
keywords: [prices, yahoo finance, coingecko, quotes, market data, crypto, cn_fund, otc fund, mutual fund, net asset value, 净值, api key, demo key, pro key, rate limit]
---

# Price sources — Yahoo Finance, CoinGecko & fund NAVs

Every market price in the app — stocks, ETFs, indices, exchange rates and crypto — comes from
**Yahoo Finance** or **CoinGecko**. Both are built in and always on: there is nothing to set up,
and they can't be paused or removed. Mainland China public open-end funds held outside an exchange
can instead use a daily **unit NAV** from the Eastmoney/Fund disclosure (source `cn_fund`); see
[Chinese public open-end funds](#chinese-public-open-end-funds-otc) below.

- **Yahoo Finance** prices every stock and ETF, and the major cryptocurrencies priced in US
  dollars. No account or key.
- **CoinGecko** prices any crypto Yahoo can't, and powers crypto search and coin facts. It works
  without a key on a small shared allowance; an optional free key raises it.

You'll find both under **Connectors → Data sources**.

## Add a CoinGecko API key (optional)

Worth doing if you hold several cryptocurrencies Yahoo doesn't cover, or crypto prices sometimes
show as stale.

1. Create a free account at [CoinGecko](https://www.coingecko.com) and open its developer
   dashboard to create a **Demo** API key (or use your **Pro** key if you pay for one). Copy it.
2. In Open Net Worth, open **Connectors**, click **CoinGecko**, then **⋯ (More actions) → Edit
   configuration**.
3. Under **Key tier**, choose **Demo** or **Pro** to match your key.
4. Paste the key into **API key** and click **Save**.

**Check it worked:** the form shows how many calls were made this minute against the allowance
(for example *3 / 25 calls this minute* with a Demo key, out of 4 without one) and a status badge
— **Available** means the last call succeeded.

To remove the key, click **Clear saved key**, then **Save**.

## Check that prices are flowing

Open **Connectors**, click **Yahoo Finance** or **CoinGecko**, then **⋯ (More actions) → Edit
configuration**. Each shows when it last answered (*Last successful 2 minutes ago*) and a status:

| Status | Meaning |
|---|---|
| **Available** | The last call worked. |
| **Not checked yet** | No successful call has been recorded yet. |
| **Cooling down** / **Recovering** | The provider pushed back (usually too many requests); the app is pausing and will retry on its own. |
| **Unavailable** | Recent calls failed. |

For Yahoo Finance, ordinary stock, ETF and FX quotes count toward this status too, so a
working quote clears an earlier failure without waiting for a crypto or price-history request.

Or just ask Lucius: *"What's AAPL trading at right now?"*

## Crypto: which one goes first

For the major cryptocurrencies priced in US dollars, Yahoo Finance is asked first and CoinGecko is
the fallback. The switch **Use Yahoo Finance first for supported major crypto** controls this —
open **Connectors → Yahoo Finance → ⋯ → Edit configuration**. Leave it on; turn it off only if
Yahoo's crypto prices look wrong and you want CoinGecko to go first for a while. Your holdings
and saved charts don't change either way.

## How fresh prices are

- A live quote is reused for about a minute before it's fetched again.
- Charts and price history are kept for up to 30 minutes, depending on the time range (the 1-day
  chart refreshes every minute).
- In the background, the app checks the prices of your holdings and watchlist every minute, even
  when nobody is looking. Change that under **Settings → Intelligence → Monitoring → Price
  check**.

## Shares quoted in pence

Yahoo quotes most London-listed shares in **pence** (and Johannesburg in cents, Tel Aviv in
agorot). The app converts those quotes to pounds (rand, shekels) as they arrive, so a share
trading at 26.5p is valued at £0.265, never £26.50. Listings Yahoo already quotes in pounds,
such as many London ETFs, are left as they are. Price history saved in pence by an older
version is corrected automatically the next time the app starts.

## What leaves your machine

Only the **ticker symbols**, six-digit fund codes (and, for crypto, coin names) being priced —
never balances, holdings, quantities or anything else about your book. The provider sees *"what
is AAPL worth?"* or *"what is fund 009690's NAV?"*, never *"what does this person own?"*. Market
quotes go only to Yahoo's and CoinGecko's own addresses; fund NAV and look-through lookups go
only to Eastmoney/Fund's public pages (`api.fund.eastmoney.com`, `fundsuggest.eastmoney.com`,
`fund.eastmoney.com` and `fundf10.eastmoney.com`).

Your CoinGecko key is stored on this machine only, never sent to Lucius or the AI model, and left
out of exports and sanitised backups.

## Troubleshooting

**Prices look stale or show as missing** — see [Prices aren't
updating](../troubleshooting/prices-arent-updating.md).

**A coin has no price** — it may not be listed on Yahoo, and CoinGecko's free allowance may be used
up for the moment. Add a CoinGecko Demo key (above), or wait a minute and refresh.

**A London share is valued 100× too high** — update the app and restart it; the pence
conversion and the history repair run on their own.

## Chinese public open-end funds (OTC)

An over-the-counter (场外) fund is not exchange-traded, so it has no intraday ticker. Yahoo
Finance and CoinGecko cannot price it by its fund code. The built-in `cn_fund` price source reads
the latest **confirmed unit NAV** (单位净值) for a six-digit code from Eastmoney/Fund (天天基金).
It needs no API key and appears as an always-on **Eastmoney Fund NAV** card under
**Connectors → Data sources**; there is nothing to sign in to or configure.

- **What is used:** the newest published `DWJZ` (unit NAV), its valuation date (`FSRQ`) and the
  previous confirmed NAV. Accumulated NAV is not used to value a holding. The fund is quoted in
  **CNY**; units × NAV is converted to your base currency normally.
- **When it updates:** on demand and at a low frequency. Most funds publish once per evening after
  market close; QDII/FOF and new funds can publish later or the next day. It is not an intraday
  estimate. Its 1-day view compares the latest two confirmed NAVs; longer charts read the
  published confirmed-NAV history in daily points and save missing dates locally. There is no
  intraday fund chart.
- **When it cannot fetch:** the last recorded NAV stays in use with its own NAV date; a miss is
  never shown as zero. Switching an existing manual fund to `cn_fund` keeps its previous manual
  price as a fallback until the first live NAV is saved.
- **Look-through (See inside funds and their asset mix):** with the experimental **See inside
  funds and their asset mix** switch on (off by default), the same unofficial Eastmoney/Fund
  public pages are read for the fund's latest quarterly report: the asset allocation (stock,
  bond and cash as shares of net assets), the industry split, the 10 biggest holdings and the
  fund type. For a fund with such a stored disclosure, the data fills the **Fund holdings**
  card and lets Allocation, Rebalancing and the asset-class risk figures count the fund by its
  disclosed mix. This is a quarterly disclosure, not a live feed: only the newest report is
  kept, it can lag, change or be unavailable, and a failed fetch keeps the last good report. The app
  normally checks about once a month and backs off after a failure; skipped or partial reports
  have their own re-check timing. Money-market funds and funds of funds are skipped, and some
  QDII and ETF feeder funds disclose too little to use. The confirmed unit NAV always prices
  the holding — look-through data never changes a price, an amount, profit and loss or a
  weight, and a failed look-through never touches the NAV. The top 10 holdings and the Chinese
  industry classification are shown only: the top 10 are not counted toward single-company
  concentration and the industry split is not added to the GICS sector bars. With the switch
  off, nothing is fetched, no fund is looked through, and the **Fund holdings** card isn't shown
  (even for a report saved earlier).
- **Scope:** funds that publish a unit NAV. Money-market funds, which report income per 10,000
  units instead, and private or non-public products are not covered.
- **How to set it:** enter the six-digit fund code when adding a holding, or ask Lucius to
  resolve it. A bare six-digit code the ordinary ticker lookup cannot price is confirmed
  through `cn_fund` and saved with `asset_class` as its economic exposure (usually `equity`)
  and `asset_subclass="mutual_fund"`. If the same digits are also a listed stock ticker, use
  the exchange suffix for the stock or pass the fund hint explicitly
  (`asset_subclass="mutual_fund"` or `price_source="cn_fund"`). Re-binding an existing
  instrument to `cn_fund` sets its wrapper to `mutual_fund` as well. The instruments API
  accepts the same explicit route: `POST /api/instruments/resolve` with
  `{"query":"009690","asset_class":"equity","asset_subclass":"mutual_fund","price_source":"cn_fund","price_source_id":"009690"}`.
- **Data note:** this is a free public page interface, not a licensed market-data feed. Coverage,
  timeliness and availability depend on the provider and it may change; verify against the fund
  manager's official NAV notice when it matters. A fund's look-through is the periodic report's
  figures, not an intraday estimate or a complete holdings list.

For intraday estimates, guaranteed service levels or commercial redistribution, use a licensed
fund-data vendor rather than this free source.

**CoinGecko shows Cooling down** — too many requests in a short time. The app backs off and retries
by itself; a Demo key makes this much rarer.

**"Could not save — try again."** — the setting didn't save; check the app is still running and
try again.

## Related pages

- [Prices aren't updating](../troubleshooting/prices-arent-updating.md) — fixing stale prices
- [Investments](../features/investments.md) — where prices show up
- [Security and privacy](../operations/security-and-privacy.md) — what else leaves this machine
