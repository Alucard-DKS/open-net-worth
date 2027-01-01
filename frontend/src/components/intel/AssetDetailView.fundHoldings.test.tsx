// @vitest-environment jsdom
// AssetDetailView mounts the fund-holdings card on Overview only when the asset detail
// carries a disclosed fund look-through — and leaves the page unchanged when it does not.

import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { overrideFlagsForTests } from '../../hooks/useFlag'
import { AssetDetailView } from './AssetDetailView'
import type { AssetDetail } from '../../types/assetDetail'

vi.mock('../../hooks/useAssetDetail', () => ({ useAssetDetail: vi.fn() }))
import { useAssetDetail } from '../../hooks/useAssetDetail'

const mockUseAssetDetail = useAssetDetail as ReturnType<typeof vi.fn>

vi.mock('../../hooks/useAnalystConsensus', () => ({
  useAnalystConsensus: () => ({ data: null, loading: false }),
}))
vi.mock('../../lucius/useScreenContract', () => ({
  useRegisterHandles: vi.fn(),
  useRegisterScreenPrompts: vi.fn(),
}))
vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => vi.fn(),
  useSearch: () => ({}),
}))
vi.mock('./AssetPriceChart', () => ({ AssetPriceChart: () => <div>Price chart</div> }))
vi.mock('./QuoteStats', () => ({ QuoteStats: () => null }))
vi.mock('./MarketStatusChip', () => ({ MarketStatusChip: () => null }))
vi.mock('./KeyFactsCard', () => ({ KeyFactsCard: () => null }))
vi.mock('./PeersCard', () => ({ PeersCard: () => null }))

function fundDetail(lookthrough: AssetDetail['fund_lookthrough']): AssetDetail {
  return {
    instrument_id: 'fund-1',
    asset: {
      name: '示例基金',
      symbol: '000000',
      ticker: '000000',
      exchange: null,
      mic: null,
      country: null,
      asset_class: 'equity',
      currency: 'CNY',
      description: null,
    },
    fund_lookthrough: lookthrough,
    position: null,
    price: { last: 1.2345, currency: 'CNY' },
    news: [],
    key_issues: [],
    facts: null,
    crypto_facts: null,
    peers: [],
    watchlist: { following: false, price_alerts: [] },
    last_refreshed_at: null,
    has_ticker: true,
    portfolio_impact: null,
  } as unknown as AssetDetail
}

function serve(detail: AssetDetail) {
  mockUseAssetDetail.mockReturnValue({
    data: detail,
    loading: false,
    refreshing: false,
    backgroundRefreshing: false,
    error: null,
    refresh: vi.fn(),
    refetch: vi.fn(),
    refreshNotice: null,
  })
}

// The card is gated on `fund_lookthrough`; every mounting case runs with it on.
let restoreFlags = overrideFlagsForTests({ fund_lookthrough: true })
afterEach(() => {
  cleanup()
  restoreFlags()
  restoreFlags = overrideFlagsForTests({ fund_lookthrough: true })
})

describe('AssetDetailView — fund holdings on Overview', () => {
  it('mounts FundHoldingsCard when the detail carries a mainland fund look-through', () => {
    serve(
      fundDetail({
        source: 'eastmoney_fund',
        as_of: '2026-09-30',
        asset_mix: {
          weights: { equity: 0.2309, bond: 1.0703, cash: 0.005 },
          gross: 1.3062,
          leveraged: true,
          other: -0.3062,
        },
        industry: { rows: [{ name: '制造业', weight: 0.2309 }] },
        top_holdings: [{ symbol: 'ACMEX', market: 'SH', name: '示例公司', weight: 0.0637 }],
        top_holdings_kind: 'top10',
        top_holdings_covered: 0.0637,
      }),
    )
    render(<AssetDetailView instrumentId="fund-1" />)

    expect(screen.getByText('Price chart')).toBeTruthy()
    expect(screen.getByText('Fund holdings')).toBeTruthy()
    expect(screen.getByText('Asset allocation')).toBeTruthy()
    expect(screen.getByText('制造业')).toBeTruthy()
    expect(screen.getByText('示例公司')).toBeTruthy()
    expect(screen.getByText('Bonds').closest('.asd-fh-row')!.textContent).toContain('107.03%')
    expect(screen.getByText(/Top 10 total 6\.37% of NAV/)).toBeTruthy()
  })

  it('draws no card for a non-fund (no look-through field)', () => {
    serve(fundDetail(undefined))
    render(<AssetDetailView instrumentId="fund-1" />)

    expect(screen.getByText('Price chart')).toBeTruthy()
    expect(screen.queryByText('Fund holdings')).toBeNull()
  })

  it('draws no card when the look-through is null or empty', () => {
    for (const empty of [
      null,
      {},
      { source: 'eastmoney_fund' },
      { source: 'eastmoney_fund', asset_mix: { weights: {} } },
    ] as const) {
      serve(fundDetail(empty))
      const { unmount } = render(<AssetDetailView instrumentId="fund-1" />)
      expect(screen.queryByText('Fund holdings')).toBeNull()
      unmount()
    }
  })

  it('draws no card when the fund_lookthrough flag is off, even with a stored disclosure', () => {
    restoreFlags()
    restoreFlags = overrideFlagsForTests({ fund_lookthrough: false })
    serve(
      fundDetail({
        source: 'eastmoney_fund',
        asset_mix: { weights: { equity: 1 } },
        top_holdings: [{ symbol: 'ACMEX', market: 'SH', name: '示例公司', weight: 0.0637 }],
        top_holdings_kind: 'top10',
        top_holdings_covered: 0.0637,
      }),
    )
    render(<AssetDetailView instrumentId="fund-1" />)

    expect(screen.getByText('Price chart')).toBeTruthy()
    expect(screen.queryByText('Fund holdings')).toBeNull()
  })

  it('draws no card for a Yahoo look-through (X-ray data, not this card)', () => {
    for (const yahoo of [
      { source: 'yahoo', skipped: 'leveraged_or_inverse' },
      {
        source: 'yahoo',
        sectors: [{ name: 'Technology', weight: 1 }],
        holdings: [{ symbol: 'ACME', name: 'ACME Corp', weight: 1 }],
      },
    ] as unknown as AssetDetail['fund_lookthrough'][]) {
      serve(fundDetail(yahoo))
      const { unmount } = render(<AssetDetailView instrumentId="fund-1" />)
      expect(screen.queryByText('Fund holdings')).toBeNull()
      unmount()
    }
  })
})
