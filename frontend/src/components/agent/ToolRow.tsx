/** One tool call and its result, joined by `call_id` (plan §4.1).
 *
 *  A call with no result yet is *running*: the row counts up from its own start so a
 *  long capability (`inspect_visual`, `submit_extraction`) reads as work in progress
 *  rather than a stalled transcript. The payload is shown as what it is — the
 *  capability's own JSON — and only its evidence ids are read out, in
 *  `agentEvidenceRefs`, to make chips.
 */

import { memo, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'

import Badge from '@/components/ui/Badge'
import CollapsibleSection from '@/components/ui/CollapsibleSection'
import Caption from '@/components/ui/Caption'
import EvidenceChip from './EvidenceChip'
import { AgentMarkdown } from './MessageRow'
import type { ToolRowView } from './useAgentStream'

/** Payloads are bounded in the DOM: a truncated result can be hundreds of KB. */
const MAX_PAYLOAD_CHARS = 4_000
const MAX_ARG_ENTRIES = 4
const MAX_ARG_CHARS = 48

/** Re-render once a second while a call is still open. The clock is read in state,
 *  never during render, so the row stays a pure function of that state. */
function useElapsed(startedAt: string, running: boolean): number | null {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!running) return
    const timer = window.setInterval(() => setNow(Date.now()), 1_000)
    return () => window.clearInterval(timer)
  }, [running])
  if (!running) return null
  const started = Date.parse(startedAt)
  return Number.isFinite(started) ? Math.max(0, now - started) : null
}

function summarizeValue(value: unknown): string {
  if (typeof value === 'string') {
    return value.length > MAX_ARG_CHARS ? `${value.slice(0, MAX_ARG_CHARS)}…` : value
  }
  if (typeof value === 'number' || typeof value === 'boolean' || value === null) {
    return String(value)
  }
  if (Array.isArray(value)) return `[${value.length}]`
  return '{…}'
}

/** A compact one-line summary of the call arguments, with the remainder counted. */
function summarizeArgs(args: Record<string, unknown>): string {
  const entries = Object.entries(args).slice(0, MAX_ARG_ENTRIES)
  if (entries.length === 0) return '—'
  const text = entries
    .map(([key, value]) => `${key}=${summarizeValue(value)}`)
    .join(' · ')
  return Object.keys(args).length > MAX_ARG_ENTRIES ? `${text} · +${Object.keys(args).length - MAX_ARG_ENTRIES}` : text
}

function formatDuration(ms: number): string {
  return ms < 1_000 ? `${ms} ms` : `${(ms / 1_000).toFixed(1)} s`
}

function ToolRow({
  row,
  libraryRoot,
  grouped = false,
}: {
  row: ToolRowView
  libraryRoot: string
  /** Inside a group the row is a flat list item, not its own card. */
  grouped?: boolean
}) {
  const { t } = useTranslation()
  const running = row.status === 'running'
  const elapsed = useElapsed(row.startedAt, running)
  const duration = row.durationMs ?? elapsed
  const subagent = row.subagent
  const isSubagent = row.tool === 'subagent' || subagent !== undefined
  const payloadText = isSubagent || row.payload === null ? '' : JSON.stringify(row.payload, null, 2)
  const answer = typeof row.payload?.answer === 'string' ? row.payload.answer : ''
  const answerError = typeof row.payload?.error === 'string' ? row.payload.error : ''
  const task = typeof row.args.task === 'string' ? row.args.task : ''

  return (
    <article className={`agent-row agent-tool agent-tool--${row.status}${grouped ? ' agent-tool--grouped' : ''}`}>
      <header className="agent-tool__head">
        <span className={`agent-tool__name${row.status === 'failed' ? ' agent-tool__name--failed' : ''}`}>
          {isSubagent ? (subagent?.preset ?? t('agent.subagent.label')) : (row.tool || t('agent.tool.unnamed'))}
        </span>
        {isSubagent && subagent && (
          <Badge tone="info" size="sm">{t(`agent.subagent.scope.${subagent.scope}`)}</Badge>
        )}
        {isSubagent && subagent ? (
          <span className={`agent-subagent__status agent-subagent__status--${subagent.phase}`}>
            {t(`agent.subagent.phase.${subagent.phase}`)}
          </span>
        ) : (
          <span className={`agent-tool__status agent-tool__status--${row.status}`}>
            {t(`agent.tool.${row.status}`)}
          </span>
        )}
        {duration !== null && (
          <Caption className="agent-tool__duration">{formatDuration(Math.trunc(duration))}</Caption>
        )}
        {row.truncated && <Badge tone="warning" size="sm">{t('agent.tool.truncated')}</Badge>}
        {/* One line carries the call identifiers; the full payload stays closed. */}
        <Caption className="agent-tool__args" truncate>{summarizeArgs(row.args)}</Caption>
      </header>
      {isSubagent && task !== '' && (
        <Caption className="agent-subagent__task" truncate>{task}</Caption>
      )}
      {isSubagent && subagent && subagent.phase !== 'done' && (
        <div className="agent-subagent__progress">
          <span className="agent-subagent__dot" aria-hidden />
          {subagent.step > 0 && (
            <span>{t('agent.subagent.steps', { n: subagent.step })}</span>
          )}
          {subagent.tool !== '' && <code>{subagent.tool}</code>}
          {subagent.detail !== '' && <span>{subagent.detail}</span>}
        </div>
      )}
      {row.status === 'unresolved' && (
        <Caption className="agent-tool__note">{t('agent.tool.noResult')}</Caption>
      )}
      {row.evidence.length > 0 && (
        <div className="agent-row__evidence">
          {row.evidence.map((evidence) => (
            <EvidenceChip key={evidence.id} evidence={evidence} libraryRoot={libraryRoot} />
          ))}
        </div>
      )}
      {isSubagent ? (
        answer !== '' ? (
          <CollapsibleSection title={t('agent.subagent.result')} defaultOpen={false} compact>
            <div className="agent-subagent__answer"><AgentMarkdown text={answer} /></div>
          </CollapsibleSection>
        ) : answerError !== '' ? (
          <Caption className="agent-tool__note">{answerError}</Caption>
        ) : null
      ) : (
        payloadText !== '' && (
          <CollapsibleSection
            title={row.status === 'failed' ? t('agent.tool.errorPayload') : t('agent.tool.payload')}
            defaultOpen={row.status === 'failed'}
            compact
            badge={payloadText.length > MAX_PAYLOAD_CHARS ? `${MAX_PAYLOAD_CHARS / 1000}k` : undefined}
          >
            <pre className="agent-tool__payload">
              {payloadText.length > MAX_PAYLOAD_CHARS
                ? `${payloadText.slice(0, MAX_PAYLOAD_CHARS)}\n…`
                : payloadText}
            </pre>
          </CollapsibleSection>
        )
      )}
    </article>
  )
}

export default memo(ToolRow)
