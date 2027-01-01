// @vitest-environment jsdom
// usePortfolio's one-shot instrument enrichment trigger: still fires for an equity with no
// GICS sector, and now also for a mainland OTC fund (`asset_subclass === 'mutual_fund'`) so
// the backend can refresh its disclosed look-through. Module-level once-per-session: a later
// refresh must not re-POST; the server owns the cooldown/expiry.

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, renderHook, waitFor } from '@testing-library/react'
import type { ComputedRow } from '../types/portfolio'

vi.mock('../api/client', () => ({ authFetch: vi.fn() }))

type EnrichRow = Pick<ComputedRow, 'asset_class' | 'sector' | 'asset_subclass'>
const mixRow = (over: Partial<EnrichRow> = {}): EnrichRow => ({ asset_class: 'equity', ...over })

function portfolioBody(rows: Array<Record<string, unknown>>) {
  return {
    base_currency: 'USD',
    rows,
    portfolio_total: 1000,
    unvested_base: 0,
    holdings_by_account: {},
    is_live: true,
    fx: { USD: 1 },
  }
}

async function freshPortfolio(rows: Array<Record<string, unknown>>) {
  vi.resetModules()
  const client = await import('../api/client')
  const authFetch = client.authFetch as unknown as ReturnType<typeof vi.fn>
  authFetch.mockImplementation((url: string) =>
    Promise.resolve({
      ok: true,
      json: async () =>
        url === '/api/instruments/enrich-sectors' ? { updated: 0 } : portfolioBody(rows),
    } as Response),
  )
  const mod = await import('./usePortfolio')
  return { authFetch, usePortfolio: mod.usePortfolio, shouldTriggerEnrich: mod.shouldTriggerEnrich }
}

const enrichPosts = (mock: ReturnType<typeof vi.fn>) =>
  mock.mock.calls.filter(([url]) => url === '/api/instruments/enrich-sectors')

beforeEach(() => {
  localStorage.clear()
})

afterEach(() => cleanup())

describe('shouldTriggerEnrich — one-shot enrichment trigger', () => {
  it('fires for an equity with no GICS sector yet, as before', async () => {
    const { shouldTriggerEnrich } = await freshPortfolio([])
    expect(shouldTriggerEnrich([mixRow({ asset_class: 'equity', sector: '' })])).toBe(true)
    expect(shouldTriggerEnrich([mixRow({ asset_class: 'equity', sector: 'Technology' })])).toBe(
      false,
    )
  })

  it('fires for a mainland OTC fund even when it already carries a sector', async () => {
    const { shouldTriggerEnrich } = await freshPortfolio([])
    expect(
      shouldTriggerEnrich([
        mixRow({ asset_class: 'bond', sector: 'Financials', asset_subclass: 'mutual_fund' }),
      ]),
    ).toBe(true)
    expect(
      shouldTriggerEnrich([mixRow({ asset_class: 'equity', asset_subclass: 'mutual_fund' })]),
    ).toBe(true)
  })

  it('stays quiet for cash, non-OTC wrappers and a fully classified book', async () => {
    const { shouldTriggerEnrich } = await freshPortfolio([])
    expect(shouldTriggerEnrich([])).toBe(false)
    expect(shouldTriggerEnrich([mixRow({ asset_class: 'cash', sector: '' })])).toBe(false)
    expect(
      shouldTriggerEnrich([
        mixRow({ asset_class: 'equity', sector: 'Technology', asset_subclass: 'etf' }),
      ]),
    ).toBe(false)
  })
})

describe('usePortfolio — enrichment trigger fires for OTC funds', () => {
  it('does not POST when every equity is classified and no OTC fund is held', async () => {
    const { authFetch, usePortfolio } = await freshPortfolio([
      { ticker: 'ACME', asset_class: 'equity', asset_subclass: 'stock', sector: 'Technology' },
    ])
    const { result } = renderHook(() => usePortfolio())
    await waitFor(() => expect(result.current.isLive).toBe(true))
    await act(async () => {
      await new Promise((r) => setTimeout(r, 0))
    })
    expect(enrichPosts(authFetch)).toHaveLength(0)
  })

  it('POSTs once for an OTC fund and never re-POSTs on later refreshes', async () => {
    const { authFetch, usePortfolio } = await freshPortfolio([
      {
        ticker: '000000',
        asset_class: 'bond',
        asset_subclass: 'mutual_fund',
        sector: 'Financials',
      },
    ])
    const { result } = renderHook(() => usePortfolio())
    await waitFor(() => expect(result.current.isLive).toBe(true))
    await waitFor(() => expect(enrichPosts(authFetch)).toHaveLength(1))
    expect(authFetch).toHaveBeenCalledWith('/api/instruments/enrich-sectors', { method: 'POST' })

    // The 60s refresh re-runs load(); the module-level one-shot must hold.
    await act(async () => {
      await result.current.refresh()
    })
    expect(enrichPosts(authFetch)).toHaveLength(1)
  })
})
