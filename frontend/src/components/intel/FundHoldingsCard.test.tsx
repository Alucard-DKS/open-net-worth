// @vitest-environment jsdom
// FundHoldingsCard — the disclosed fund look-through on an asset's Overview. Synthetic data
// only (ACME codes, made-up weights): what the fund reports, what it leaves out, and the
// cases where the card must draw nothing at all.

import { cleanup, render } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import { overrideFlagsForTests } from '../../hooks/useFlag'
import { FundHoldingsCard } from './FundHoldingsCard'
import type { FundLookthrough } from '../../types/assetDetail'

// Every shape that should render runs with the flag on; the gating tests flip it off below.
let restoreFlags = overrideFlagsForTests({ fund_lookthrough: true })
afterEach(() => {
  cleanup()
  restoreFlags()
  restoreFlags = overrideFlagsForTests({ fund_lookthrough: true })
})

const FULL: FundLookthrough = {
  source: 'eastmoney_fund',
  fetched_at: '2027-01-02T00:00:00+00:00',
  as_of: '2026-09-30',
  fund_type: { raw: '混合型-灵活', family: 'hybrid', code: '002' },
  skipped: null,
  warnings: [],
  asset_mix: {
    basis: 'nav',
    as_of: '2026-09-30',
    weights: { equity: 0.2309, bond: 0.6, cash: 0.05 },
    gross: 0.8809,
    leveraged: false,
    other: 0.1191,
  },
  industry: {
    as_of: '2026-09-30',
    taxonomy: 'cn_industry_raw',
    rows: [
      { name: '制造业', weight: 0.1509 },
      { name: '金融业', weight: 0.08 },
    ],
  },
  top_holdings: [
    { symbol: 'ACMEX', market: 'SH', name: '示例公司', weight: 0.0637 },
    { symbol: 'ACMEY', market: 'SZ', name: '示例科技', weight: 0.0421 },
  ],
  top_holdings_as_of: '2026-09-30',
  top_holdings_kind: 'top10',
  top_holdings_covered: 0.1058,
  coverage: { asset_known: 0.8809, industry: 0.2309, holdings: 0.1058, undisclosed: 0.1191 },
}

describe('FundHoldingsCard — full disclosure', () => {
  it('shows asset allocation, raw industry names and top holdings with their report period and source', () => {
    const { container, getByText, queryByText } = render(<FundHoldingsCard lookthrough={FULL} />)

    expect(getByText('Fund holdings')).toBeTruthy()
    // The report period is the fund's, and the source is the periodic report — never fetched_at.
    expect(container.textContent).toMatch(/Data as of .*2026/)
    expect(container.textContent).toContain('Source: fund periodic reports')
    expect(container.textContent).toContain('Fund type: 混合型-灵活')
    expect(container.textContent).not.toMatch(/Report period not disclosed/)

    expect(getByText('Asset allocation')).toBeTruthy()
    expect(getByText('Stocks').closest('.asd-fh-row')!.textContent).toContain('23.09%')
    expect(getByText('Bonds').closest('.asd-fh-row')!.textContent).toContain('60.00%')
    expect(getByText('Cash').closest('.asd-fh-row')!.textContent).toContain('5.00%')
    expect(container.textContent).toContain('Not normalized')
    // A POSITIVE residual is the undisclosed share of NAV — stated once by coverage, never a
    // second "Other assets" line.
    expect(container.textContent).not.toContain('Other assets')
    expect(container.textContent.match(/11\.91%/g)).toHaveLength(1)

    // Industry: the fund's own Chinese classification, shown as reported — never GICS, never
    // translated into an English sector name.
    expect(getByText('Industry breakdown')).toBeTruthy()
    expect(getByText('制造业').closest('.asd-fh-row')!.textContent).toContain('15.09%')
    expect(getByText('金融业').closest('.asd-fh-row')!.textContent).toContain('8.00%')
    expect(queryByText('Manufacturing')).toBeNull()
    expect(queryByText('Technology')).toBeNull()
    expect(container.textContent).toContain('raw industry names, not GICS')

    // Top holdings: code, name and % of NAV; coverage is stated as partial.
    expect(getByText('Top 10 holdings')).toBeTruthy()
    expect(container.textContent).toMatch(/Holdings as of .*2026/)
    expect(getByText('示例公司')).toBeTruthy()
    expect(getByText('ACMEX · SH')).toBeTruthy()
    expect(getByText('示例科技')).toBeTruthy()
    expect(getByText('ACMEY · SZ')).toBeTruthy()
    expect(container.textContent).toContain('6.37%')
    expect(container.textContent).toContain('4.21%')
    expect(container.textContent).toContain(
      'Top 10 total 10.58% of NAV; the rest is not disclosed.',
    )

    // Coverage names the undisclosed part honestly.
    expect(getByText('Coverage')).toBeTruthy()
    expect(container.textContent).toContain('Not disclosed: 11.91% of NAV.')
    expect(container.textContent).toContain('Assets accounted for: 88.09% of NAV.')

    expect(container.textContent).toContain('may be incomplete or out of date')
    expect(container.textContent).toContain('Not investment advice')
    expect(container.textContent).not.toMatch(/real-time|guaranteed|complete portfolio/i)
  })
})

describe('FundHoldingsCard — asset allocation only', () => {
  const ONLY_MIX: FundLookthrough = {
    source: 'eastmoney_fund',
    as_of: '2026-09-30',
    asset_mix: { weights: { equity: 0.5, bond: 0.4, cash: 0.1 } },
  }

  it('still renders the allocation and says plainly that industry and top holdings are not disclosed', () => {
    const { container, getByText } = render(<FundHoldingsCard lookthrough={ONLY_MIX} />)

    expect(getByText('Fund holdings')).toBeTruthy()
    expect(getByText('Asset allocation')).toBeTruthy()
    expect(getByText('Stocks').closest('.asd-fh-row')!.textContent).toContain('50.00%')
    expect(getByText('Industry breakdown is not disclosed.')).toBeTruthy()
    expect(getByText('Top holdings are not disclosed.')).toBeTruthy()
    // No coverage block when the payload has no coverage figures.
    expect(container.textContent).not.toContain('Coverage')
    expect(container.textContent).not.toContain('Not disclosed:')
  })

  it('falls back to the honest fetch time when the report period is missing', () => {
    const { container } = render(
      <FundHoldingsCard
        lookthrough={{
          source: 'eastmoney_fund',
          fetched_at: '2027-01-02T00:00:00+00:00',
          asset_mix: { weights: { equity: 1.0 } },
        }}
      />,
    )
    expect(container.textContent).toContain('Report period not disclosed — fetched')
    expect(container.textContent).not.toMatch(/Data as of/)
  })
})

describe('FundHoldingsCard — leveraged bond fund', () => {
  const LEVERAGED: FundLookthrough = {
    source: 'eastmoney_fund',
    as_of: '2026-09-30',
    asset_mix: {
      basis: 'nav',
      as_of: '2026-09-30',
      weights: { equity: 0.2309, bond: 1.0703, cash: 0.005 },
      gross: 1.3062,
      leveraged: true,
      other: -0.3062,
    },
  }

  it('keeps the reported NAV percentages un-normalized (bonds can exceed 100%) and explains the leverage', () => {
    const { container, getByText } = render(<FundHoldingsCard lookthrough={LEVERAGED} />)

    // 107.03% is shown as reported — never re-based to a 100% total.
    expect(getByText('Bonds').closest('.asd-fh-row')!.textContent).toContain('107.03%')
    expect(getByText('Stocks').closest('.asd-fh-row')!.textContent).toContain('23.09%')
    expect(container.textContent).not.toContain('82.04%')

    expect(container.textContent).toContain('Other net liabilities 30.62% of NAV.')
    expect(container.textContent).toContain(
      'Gross exposure 130.62% of NAV — holdings can total more than 100%.',
    )
  })

  it('explains leverage even when gross exposure is not given', () => {
    const { container } = render(
      <FundHoldingsCard
        lookthrough={{
          source: 'eastmoney_fund',
          asset_mix: { weights: { bond: 1.2 }, leveraged: true, other: -0.2 },
        }}
      />,
    )
    expect(container.textContent).toContain(
      'Uses leverage — holdings can total more than 100% of NAV.',
    )
  })
})

describe('FundHoldingsCard — skipped funds', () => {
  it('states why a money market fund has no breakdown and draws no empty sections', () => {
    const { container, getByText, queryByText } = render(
      <FundHoldingsCard
        lookthrough={{
          source: 'eastmoney_fund',
          as_of: null,
          fetched_at: '2027-01-02T00:00:00+00:00',
          skipped: 'money_market_fund',
        }}
      />,
    )

    expect(getByText('Fund holdings')).toBeTruthy()
    expect(getByText('Money market fund — no asset allocation is disclosed.')).toBeTruthy()
    expect(queryByText('Asset allocation')).toBeNull()
    expect(queryByText('Industry breakdown is not disclosed.')).toBeNull()
    expect(queryByText('Top holdings are not disclosed.')).toBeNull()
    expect(container.textContent).toContain('Report period not disclosed — fetched')
  })

  it('names a fund of funds as a fund of funds', () => {
    const { getByText, queryByText } = render(
      <FundHoldingsCard
        lookthrough={{ source: 'eastmoney_fund', skipped: 'fof', as_of: '2026-09-30' }}
      />,
    )
    expect(getByText('Fund of funds (FOF) — no breakdown is disclosed.')).toBeTruthy()
    expect(queryByText('Asset allocation')).toBeNull()
  })
})

describe('FundHoldingsCard — nothing to show', () => {
  it('draws no card for a missing, empty or warnings-only look-through', () => {
    for (const lookthrough of [
      null,
      undefined,
      {},
      { source: 'eastmoney_fund' },
      { source: 'eastmoney_fund', asset_mix: { weights: {} }, warnings: ['industry_unavailable'] },
    ]) {
      const { container, unmount } = render(<FundHoldingsCard lookthrough={lookthrough} />)
      expect(container.firstChild).toBeNull()
      unmount()
    }
  })
})

describe('FundHoldingsCard — flag and source gating', () => {
  it('draws nothing when the fund_lookthrough flag is off, even with a full disclosure', () => {
    restoreFlags()
    restoreFlags = overrideFlagsForTests({ fund_lookthrough: false })
    const { container } = render(<FundHoldingsCard lookthrough={FULL} />)
    expect(container.firstChild).toBeNull()
  })

  it('ignores a Yahoo look-through, including its own skipped codes and X-ray shape', () => {
    const yahooShapes = [
      { source: 'yahoo', skipped: 'leveraged_or_inverse' },
      { source: 'yahoo', skipped: 'bad_weights', asset_mix: { weights: { equity: 1 } } },
      { source: 'yahoo', skipped: 'no_fund_data' },
      {
        source: 'yahoo',
        sectors: [{ name: 'Technology', weight: 1 }],
        holdings: [{ symbol: 'ACME', name: 'ACME Corp', weight: 1 }],
      },
      { asset_mix: { weights: { equity: 1 } } }, // no source at all
      { source: 'manual', asset_mix: { weights: { equity: 1 } } },
    ] as unknown as FundLookthrough[]
    for (const lookthrough of yahooShapes) {
      const { container, unmount } = render(<FundHoldingsCard lookthrough={lookthrough} />)
      expect(container.firstChild).toBeNull()
      unmount()
    }
  })
})

describe('FundHoldingsCard — partial top holdings', () => {
  it('labels a partial top-10 list as covered only up to its stated share of NAV', () => {
    const { container, getByText, getAllByText } = render(
      <FundHoldingsCard
        lookthrough={{
          source: 'eastmoney_fund',
          asset_mix: { weights: { equity: 0.9, cash: 0.1 } },
          top_holdings: [
            { symbol: 'ACMEZ', market: 'SH', name: '示例材料', weight: 0.0612 },
            { symbol: 'ACMEW', market: 'SZ', name: '示例能源', weight: 0.0448 },
          ],
          top_holdings_kind: 'top10',
          top_holdings_covered: 0.106,
          coverage: { holdings: 0.106, undisclosed: 0.3 },
        }}
      />,
    )

    // Header row + exactly the two listed holdings — nothing invented for the rest.
    expect(getAllByText('ACMEZ · SH')).toHaveLength(1)
    expect(container.querySelectorAll('.asd-fh-top-row')).toHaveLength(3)
    expect(container.textContent).toContain(
      'Top 10 total 10.60% of NAV; the rest is not disclosed.',
    )
    expect(getByText('Not disclosed: 30.00% of NAV.')).toBeTruthy()
  })

  it('uses generic "Top holdings" wording when the disclosure is not a top-10 list', () => {
    const { container, getByText, queryByText } = render(
      <FundHoldingsCard
        lookthrough={{
          source: 'eastmoney_fund',
          top_holdings: [{ symbol: 'ACMEV', market: 'SH', name: '示例工业', weight: 0.2 }],
          top_holdings_kind: 'top5',
          top_holdings_covered: 0.2,
        }}
      />,
    )
    expect(queryByText('Top 10 holdings')).toBeNull()
    expect(getByText('Top holdings')).toBeTruthy()
    expect(container.textContent).toContain(
      'Listed holdings total 20.00% of NAV; the rest is not disclosed.',
    )
  })

  it('flags top holdings that come from an earlier report', () => {
    const { getByText } = render(
      <FundHoldingsCard
        lookthrough={{
          source: 'eastmoney_fund',
          asset_mix: { weights: { equity: 1.0 } },
          warnings: ['holdings_stale'],
        }}
      />,
    )
    expect(getByText('Top holdings are from an earlier report.')).toBeTruthy()
    expect(getByText('Top holdings are not disclosed.')).toBeTruthy()
  })
})
