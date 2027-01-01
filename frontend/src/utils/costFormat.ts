/**
 * Pure formatting helpers for the AI cost panel.
 * No imports from React or the rest of the app — safe to test in node.
 */

/** Yuan per US dollar for the AI-cost DISPLAY only — not a market FX rate.
 *
 * DeepSeek's peak yuan card (¥2 input / ¥8 output per million tokens) is exactly 20/3
 * times its dollar rows ($0.30 / $1.20). Using the same ratio in the reverse direction
 * makes a direct DeepSeek estimate in yuan match the published yuan prices; other
 * providers publish in dollars, so their yuan figure is an approximate equivalent.
 * Stored estimates stay in USD — the API and the cost log keep their original contract.
 */
export const CNY_PER_USD = 20 / 3

/** Convert a stored USD estimate to its yuan display amount. */
export function cnyFromUsd(usd: number): number {
  return Number.isFinite(usd) ? usd * CNY_PER_USD : 0
}

/** Format a stored USD estimate in yuan, with grouping and a fixed number of decimals. */
export function formatCny(usd: number, digits = 2): string {
  const cny = cnyFromUsd(usd)
  const [whole, fraction] = Math.abs(cny).toFixed(digits).split('.')
  const grouped = whole!.replace(/\B(?=(\d{3})+(?!\d))/g, ',')
  return (cny < 0 ? '-¥' : '¥') + grouped + (fraction ? '.' + fraction : '')
}

/** Four-decimal yuan for running session totals: even a tiny turn stays visible. */
export function fCny(usd: number): string {
  return formatCny(usd, 4)
}

/** Per-turn chip: three decimals above a tenth of a fen, otherwise a lower bound. */
export function fCnyApprox(usd: number): string {
  const cny = cnyFromUsd(usd)
  return cny < 0.001 ? '<¥0.001' : `~¥${cny.toFixed(3)}`
}

/** Compact token count: 1,234 → "1.2K", 1,234,567 → "1.2M", below 1000 → exact. */
export function fTokens(n: number): string {
  if (!isFinite(n) || n < 0) return '0'
  if (n >= 1_000_000) return (n / 1_000_000).toFixed(1) + 'M'
  if (n >= 1_000) return (n / 1_000).toFixed(1) + 'K'
  return String(Math.round(n))
}

/** Human-readable label for a cost source string.
 *  "chat" → "Chat", "scheduled" → "Scheduled", "agent:<id>" → "Agent: <id>",
 *  "memory" → "Memory", anything else → the raw value (capitalised). */
export function labelSource(src: string): string {
  if (!src) return 'Unknown'
  if (src === 'chat') return 'Chat'
  if (src === 'scheduled') return 'Scheduled'
  if (src === 'memory') return 'Memory'
  if (src === 'headless') return 'Headless'
  if (src.startsWith('agent:')) return 'Agent: ' + src.slice(6)
  // Capitalise the first letter, replace underscores/hyphens with spaces.
  return src.charAt(0).toUpperCase() + src.slice(1).replace(/[_-]/g, ' ')
}

/** Totals shape returned by the cost API for each bucket. */
export interface CostTotals {
  turns: number
  input_tokens: number
  cache_creation_tokens: number
  cache_read_tokens: number
  output_tokens: number
  cost_usd: number
  /** Of cost_usd: list-price value of plan-included usage (not cash charged). */
  plan_included_usd?: number
}

/** Sort a {key → CostTotals} map by cost_usd descending and return as an array. */
export function sortByCost(
  map: Record<string, CostTotals>,
): Array<{ key: string; totals: CostTotals }> {
  return Object.entries(map)
    .map(([key, totals]) => ({ key, totals }))
    .sort((a, b) => b.totals.cost_usd - a.totals.cost_usd)
}

/** Total billable tokens from a CostTotals entry (input + cache_creation + output;
 *  cache_read excluded as it is charged at a much lower rate). */
export function totalTokens(t: CostTotals): number {
  return t.input_tokens + t.cache_creation_tokens + t.output_tokens
}

/**
 * Sum the cost of all completed assistant turns in a conversation.
 * Only messages with a `usage.cost_usd` contribute (user messages and
 * in-progress streaming turns have no usage yet).
 */
export function sumSessionCost(messages: ReadonlyArray<{ usage?: { cost_usd: number } }>): number {
  return messages.reduce((acc, m) => acc + (m.usage?.cost_usd ?? 0), 0)
}

/**
 * The part of a conversation's running cost that is list-price value for usage a
 * subscription plan covers (Claude Code / Codex / OpenCode Go) — not cash spent.
 */
export function sumSessionPlanIncluded(
  messages: ReadonlyArray<{
    usage?: { cost_usd?: number; cost_basis?: string | null }
  }>,
): number {
  return messages.reduce(
    (acc, m) => acc + (m.usage?.cost_basis === 'plan_included' ? (m.usage.cost_usd ?? 0) : 0),
    0,
  )
}
