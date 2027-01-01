// LookthroughNote — the one disclosure shown on Allocation and Rebalance when the server's
// book was computed on a look-through basis (flag `fund_lookthrough`): funds with a disclosed
// asset mix were split into equity/bond, so the class shares and drift below include what the
// funds hold. Display-only — the figures themselves stay the server's (`alloc`/`tradeBase`).
// Renders nothing when the server sent no `lookthrough` (flag off, or every fund fell back).

import { fDate } from '../../../utils/format'
import { useT } from '../../../i18n'

export interface LookthroughSummary {
  funds: number
  as_of?: string | null
}

export function LookthroughNote({ lookthrough }: { lookthrough?: LookthroughSummary | null }) {
  const t = useT()
  if (!lookthrough) return null
  return (
    <div className="mk-lt-note">
      <div className="mk-lt-note-head">
        <span className="mk-lt-note-basis">{t('investments.lookthrough.basis')}</span>
        {lookthrough.as_of && (
          <span className="mk-lt-note-date">
            {t('investments.lookthrough.asOf', {
              date: fDate(lookthrough.as_of, 'short', 'always'),
            })}
          </span>
        )}
      </div>
      <p className="mk-lt-note-text">{t('investments.lookthrough.note')}</p>
    </div>
  )
}
