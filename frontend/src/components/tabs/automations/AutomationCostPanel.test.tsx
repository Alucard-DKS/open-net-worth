// @vitest-environment jsdom
//
// An Automation's aggregate cost panel sums its runs. A run on a subscription plan
// (Claude Code / Codex / OpenCode Go) recorded list-price usage VALUE, not cash — the
// aggregate must say so, not present the sum as a bill.

import { afterEach, describe, expect, it } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { AutomationCostPanel } from './AutomationCostPanel'
import type { Automation, AutomationRun } from '../../../api/automations'

afterEach(cleanup)

function makeRun(stats: Record<string, unknown>): AutomationRun {
  return {
    id: 'run_1',
    automation_id: 'task-1',
    status: 'completed',
    started_at: new Date().toISOString(),
    cost_usd: 0.1,
    stats,
  } as unknown as AutomationRun
}

const AUTOMATION = {
  status: 'active',
  trigger: {},
  stats: {},
} as unknown as Automation

describe('AutomationCostPanel — plan-included runs', () => {
  it('says the aggregate includes list-price usage value, not cash', () => {
    render(
      <AutomationCostPanel
        automation={AUTOMATION}
        runs={[makeRun({ model: 'deepseek-v4.1-flash', cost_basis: 'plan_included' })]}
      />,
    )
    expect(
      screen.getByText(
        'Includes plan-included usage at list-price value — not an actual cash charge.',
      ),
    ).toBeTruthy()
  })

  it('stays unqualified when every run is metered', () => {
    render(
      <AutomationCostPanel
        automation={AUTOMATION}
        runs={[makeRun({ model: 'claude-sonnet-4-6' })]}
      />,
    )
    expect(screen.queryByText(/Includes plan-included usage/)).toBeNull()
  })
})
