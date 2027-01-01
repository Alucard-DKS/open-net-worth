// FundHoldingsCard — the "Fund holdings" panel on an asset's Overview when the instrument
// carries a disclosed fund look-through (mainland OTC funds; backend/services/fund_lookthrough).
// Reports what the fund itself discloses in its periodic reports — asset allocation as a % of
// net asset value, the fund's raw industry taxonomy, and its top holdings — and stays honest
// about what is missing (skipped funds, undisclosed industry/holdings, partial coverage,
// leverage). Display only; it never claims completeness, real-time data or advice, and draws
// nothing at all when there is no disclosure to show.
//
// ONE switch point for the flag: off (or not loaded yet) draws nothing, so a stored disclosure
// from before the flag was turned off stays hidden. Only the mainland-fund source
// (`eastmoney_fund`) belongs here — a Yahoo ETF's `lookthrough` (sectors/holdings, including
// its own skipped codes) is X-ray data, never this card.

import { Panel } from '../ui'
import { useFlag } from '../../hooks/useFlag'
import { fDate, fDateTime, fPct } from '../../utils/format'
import { ASSET_CLASS_COLOR } from '../../utils/constants'
import { useT } from '../../i18n'
import type { FundLookthrough } from '../../types/assetDetail'

const FUND_LOOKTHROUGH_SOURCE = 'eastmoney_fund'

/** Why a fund has no usable breakdown (backend/services/fund_lookthrough skipped codes). */
const SKIPPED_KEYS: Record<string, string> = {
  money_market_fund: 'intel.fundHoldings.skipped.money_market_fund',
  fof: 'intel.fundHoldings.skipped.fof',
  no_asset_mix: 'intel.fundHoldings.skipped.no_asset_mix',
}

const MIX_ROWS: ReadonlyArray<readonly [string, string]> = [
  ['equity', 'intel.fundHoldings.equity'],
  ['bond', 'intel.fundHoldings.bond'],
  ['cash', 'intel.fundHoldings.cash'],
]

function isNum(v: unknown): v is number {
  return typeof v === 'number' && Number.isFinite(v)
}

/** A date-only report period gets the year spelled out — it is a specific quarter-end, not "today". */
function asOfDate(value: string): string {
  return fDate(value, 'short', 'always')
}

export function FundHoldingsCard({ lookthrough }: { lookthrough?: FundLookthrough | null }) {
  const t = useT()
  // The flag is this card's one switch point; `=== true` keeps the old (empty) path while the
  // flag list is still loading or when the flag is off.
  const enabled = useFlag('fund_lookthrough') === true
  if (!enabled || !lookthrough || lookthrough.source !== FUND_LOOKTHROUGH_SOURCE) return null

  const mix = lookthrough.asset_mix ?? null
  const mixRows = MIX_ROWS.flatMap(([cls, labelKey]) => {
    const weight = mix?.weights?.[cls]
    return isNum(weight) ? [{ cls, labelKey, weight }] : []
  })
  const industryRows = (lookthrough.industry?.rows ?? []).filter((r) => r.name || isNum(r.weight))
  const topRows = (lookthrough.top_holdings ?? []).filter(
    (h) => h.name || h.symbol || isNum(h.weight),
  )
  const skipKey = lookthrough.skipped
    ? (SKIPPED_KEYS[lookthrough.skipped] ?? 'intel.fundHoldings.skipped.unknown')
    : null
  const hasAny = mixRows.length > 0 || industryRows.length > 0 || topRows.length > 0 || !!skipKey
  if (!hasAny) return null

  const asOf = lookthrough.as_of ?? null
  const fetchedAt = lookthrough.fetched_at ?? null
  const dateLine = asOf
    ? t('intel.fundHoldings.asOf', { date: asOfDate(asOf) })
    : fetchedAt
      ? t('intel.fundHoldings.fetchedAt', { date: fDateTime(fetchedAt, 'short', 'always') })
      : null
  const fundTypeRaw = lookthrough.fund_type?.raw?.trim() || null
  const staleHoldings = (lookthrough.warnings ?? []).includes('holdings_stale')

  // A NEGATIVE residual is borrowed money (leverage) — the card has to explain it. A POSITIVE
  // residual is other assets, which the coverage section states as the undisclosed share of
  // NAV — never repeated here as a second "other assets" line.
  const other = mix?.other
  const otherNote =
    isNum(other) && other < 0
      ? t('intel.fundHoldings.otherLiabilities', {
          pct: fPct(Math.abs(other), { fraction: true }),
        })
      : null
  const gross = mix?.gross
  const leverageNote =
    mix?.leveraged === true || (isNum(gross) && gross > 1.000001)
      ? isNum(gross)
        ? t('intel.fundHoldings.leveraged', { pct: fPct(gross, { fraction: true }) })
        : t('intel.fundHoldings.leveragedNoGross')
      : null

  const topAsOf = lookthrough.top_holdings_as_of ?? null
  const isTop10 = lookthrough.top_holdings_kind === 'top10'
  const coveredRaw = isNum(lookthrough.top_holdings_covered)
    ? lookthrough.top_holdings_covered
    : lookthrough.coverage?.holdings
  const covered = isNum(coveredRaw) ? coveredRaw : null
  const coveredNote =
    covered != null
      ? t(isTop10 ? 'intel.fundHoldings.topCovered' : 'intel.fundHoldings.holdingsCovered', {
          pct: fPct(covered, { fraction: true }),
        })
      : null

  const coverage = lookthrough.coverage ?? null
  const coverageNotes: string[] = []
  if (coverage && isNum(coverage.undisclosed)) {
    coverageNotes.push(
      t('intel.fundHoldings.undisclosed', { pct: fPct(coverage.undisclosed, { fraction: true }) }),
    )
  }
  if (coverage && isNum(coverage.asset_known)) {
    coverageNotes.push(
      t('intel.fundHoldings.assetKnown', { pct: fPct(coverage.asset_known, { fraction: true }) }),
    )
  }

  return (
    <Panel className="asd-fh-panel">
      <div className="asd-section-head">
        <span className="asd-section-title">{t('intel.fundHoldings.title')}</span>
      </div>
      <div className="asd-fh-meta">
        {dateLine && <span>{dateLine}</span>}
        <span>{t('intel.fundHoldings.sourceLine')}</span>
        {fundTypeRaw && <span>{t('intel.fundHoldings.fundType', { type: fundTypeRaw })}</span>}
      </div>
      {skipKey && <p className="asd-fh-skip">{t(skipKey)}</p>}
      {staleHoldings && (
        <p className="asd-fh-warn">{t('intel.fundHoldings.warning.holdings_stale')}</p>
      )}

      {mixRows.length > 0 && (
        <section className="asd-fh-sec">
          <h3 className="asd-fh-sub">{t('intel.fundHoldings.assetMix')}</h3>
          <div className="asd-fh-rows">
            {mixRows.map((r) => (
              <div className="asd-fh-row" key={r.cls}>
                <span
                  className="asd-fh-dot"
                  style={{ background: ASSET_CLASS_COLOR[r.cls] ?? 'var(--muted)' }}
                />
                <span className="asd-fh-row-label">{t(r.labelKey)}</span>
                <span className="asd-fh-row-pct">{fPct(r.weight, { fraction: true })}</span>
              </div>
            ))}
          </div>
          <p className="asd-fh-caption">{t('intel.fundHoldings.mixBasis')}</p>
          {otherNote && <p className="asd-fh-note">{otherNote}</p>}
          {leverageNote && <p className="asd-fh-note">{leverageNote}</p>}
        </section>
      )}

      {(industryRows.length > 0 || !skipKey) && (
        <section className="asd-fh-sec">
          <h3 className="asd-fh-sub">{t('intel.fundHoldings.industry')}</h3>
          {industryRows.length > 0 ? (
            <>
              <div className="asd-fh-rows">
                {industryRows.map((r, i) => (
                  <div className="asd-fh-row" key={`${r.name ?? ''}-${i}`}>
                    <span className="asd-fh-row-label">{r.name || '—'}</span>
                    <span className="asd-fh-row-pct">
                      {isNum(r.weight) ? fPct(r.weight, { fraction: true }) : '—'}
                    </span>
                  </div>
                ))}
              </div>
              <p className="asd-fh-caption">{t('intel.fundHoldings.industryRaw')}</p>
            </>
          ) : (
            <p className="asd-fh-caption">{t('intel.fundHoldings.industryNotDisclosed')}</p>
          )}
        </section>
      )}

      {(topRows.length > 0 || !skipKey) && (
        <section className="asd-fh-sec">
          <h3 className="asd-fh-sub">
            {t(
              isTop10 ? 'intel.fundHoldings.topHoldings' : 'intel.fundHoldings.topHoldingsGeneric',
            )}
          </h3>
          {topRows.length > 0 ? (
            <>
              {topAsOf && (
                <p className="asd-fh-caption">
                  {t('intel.fundHoldings.topHoldingsAsOf', { date: asOfDate(topAsOf) })}
                </p>
              )}
              <div className="asd-fh-top-list">
                <div className="asd-fh-top-row asd-fh-top-row--head">
                  <span className="asd-fh-top-main">{t('intel.fundHoldings.colHolding')}</span>
                  <span className="asd-fh-top-pct">{t('intel.fundHoldings.colWeight')}</span>
                </div>
                {topRows.map((h, i) => (
                  <div className="asd-fh-top-row" key={`${h.symbol ?? ''}-${i}`}>
                    <span className="asd-fh-top-main">
                      <span className="asd-fh-top-nm">{h.name || h.symbol || '—'}</span>
                      {(h.symbol || h.market) && (
                        <span className="asd-fh-top-code">
                          {[h.symbol, h.market].filter(Boolean).join(' · ')}
                        </span>
                      )}
                    </span>
                    <span className="asd-fh-top-pct">
                      {isNum(h.weight) ? fPct(h.weight, { fraction: true }) : '—'}
                    </span>
                  </div>
                ))}
              </div>
              {coveredNote && <p className="asd-fh-cover">{coveredNote}</p>}
            </>
          ) : (
            <p className="asd-fh-caption">{t('intel.fundHoldings.topNotDisclosed')}</p>
          )}
        </section>
      )}

      {coverageNotes.length > 0 && (
        <section className="asd-fh-sec">
          <h3 className="asd-fh-sub">{t('intel.fundHoldings.coverageTitle')}</h3>
          <p className="asd-fh-cover">{coverageNotes.join(' ')}</p>
        </section>
      )}

      <p className="asd-fh-disclaimer">{t('intel.fundHoldings.disclaimer')}</p>
    </Panel>
  )
}
