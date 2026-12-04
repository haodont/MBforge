/** The `/agent` route: the web host for one agent session (plan §2, §15.4).
 *
 *  Read surface first, action surface second: the transcript, the goal card and the
 *  library counts come from the event stream and the reads the workbench already has,
 *  and the only things this page can send are the five session actions. Library writes
 *  still go through a capability the model invokes, never from here (§8 invariant 2).
 */

import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useLocation, useNavigate } from 'react-router-dom'

import Badge from '@/components/ui/Badge'
import Button from '@/components/ui/Button'
import Caption from '@/components/ui/Caption'
import { Panel } from '@/components/ui/Panel'
import { RefreshCwIcon } from '@/components/icons'
import { useAppContext } from '@/context/AppContext'
import type { TurnUsage } from '@/api/http/agent'
import Transcript from './Transcript'
import Composer from './Composer'
import GoalCard from './GoalCard'
import InterruptDialog from './InterruptDialog'
import EngineOffline from './EngineOffline'
import { openInterrupts, useAgentStream } from './useAgentStream'
import './AgentPage.css'

function compactTokens(value: number, locale: string): string {
  return new Intl.NumberFormat(locale, {
    notation: 'compact',
    maximumFractionDigits: 1,
  }).format(value)
}

function contextValue(usage: TurnUsage | null, t: (key: string, options?: Record<string, unknown>) => string, locale: string): string | null {
  const used = usage?.input_tokens ?? usage?.context_tokens
  if (used == null || usage?.context_window == null) return null
  return t('agent.turns.contextValue', {
    used: compactTokens(used, locale),
    total: compactTokens(usage.context_window, locale),
  })
}

function tpsValue(usage: TurnUsage | null, t: (key: string, options?: Record<string, unknown>) => string): string | null {
  if (usage?.output_tokens == null || usage.duration_ms == null || usage.duration_ms <= 0) return null
  const tps = usage.output_tokens / (usage.duration_ms / 1000)
  return t('agent.turns.tpsValue', { value: tps.toFixed(1) })
}

function draftFromState(state: unknown): string {
  return state && typeof state === 'object' && 'draft' in state && typeof state.draft === 'string'
    ? state.draft
    : ''
}

export default function AgentPage() {
  const { t, i18n } = useTranslation()
  const { libraryRoot } = useAppContext()
  const location = useLocation()
  const navigate = useNavigate()
  const incomingDraft = draftFromState(location.state)
  // Keep the hand-off draft in component state: the composer only mounts after
  // the engine snapshot lands, by which time the navigation state is cleared.
  const [initialDraft, setInitialDraft] = useState(incomingDraft)
  useEffect(() => {
    if (!incomingDraft) return
    setInitialDraft(incomingDraft)
    void navigate(location.pathname, { replace: true, state: null })
  }, [incomingDraft, location.pathname, navigate])
  const {
    state,
    engine,
    stream,
    session,
    counts,
    lastError,
    sendPrompt,
    sendSteer,
    sendFollowUp,
    abortTurn,
    answerInterrupt,
    expireInterrupt,
    reconnect,
  } = useAgentStream()

  const offline = engine === 'offline' || engine === 'failed' || engine === 'unknown'
  const open = openInterrupts(state)
  const lastUsage = state.lastTurn?.usage ?? null
  const contextText = contextValue(lastUsage, t, i18n.language)
  const tpsText = tpsValue(lastUsage, t)
  // Counters and usage rows only appear when they carry information: internal
  // turn ids and zero counters are not user-facing, and a missing usage report
  // is hidden instead of rendered as a dash.
  const turnRows: Array<{ key: string; label: string; value: string | number; hint?: string }> = []
  if (state.steering.length > 0) {
    turnRows.push({ key: 'steering', label: t('agent.turns.steering'), value: state.steering.length })
  }
  if (state.followUp.length > 0) {
    turnRows.push({ key: 'followUp', label: t('agent.turns.followUp'), value: state.followUp.length })
  }
  if (open.length > 0) {
    turnRows.push({ key: 'waiting', label: t('agent.turns.waiting'), value: open.length })
  }
  if (contextText !== null) {
    turnRows.push({
      key: 'context',
      label: t('agent.turns.context'),
      value: contextText,
      hint: t('agent.turns.contextHint'),
    })
  }
  if (tpsText !== null) {
    turnRows.push({
      key: 'tps',
      label: t('agent.turns.tps'),
      value: tpsText,
      hint: t('agent.turns.tpsHint'),
    })
  }
  // Before the first turn the side rail would only hold zero counters; the
  // transcript gets the width until there is something resident to show.
  const showSide = state.goal !== null || turnRows.length > 0
  const statusTone =
    stream === 'live' ? 'success' : stream === 'offline' ? 'danger' : 'warning'

  return (
    <main className="agent-page">
      <header className="agent-page__head">
        <div className="agent-page__heading">
          <h1 className="agent-page__title">{t('agent.title')}</h1>
          <Caption truncate>
            {session.title ?? session.id ?? t('agent.noSession')}
            {session.model ? ` · ${session.model}` : ''}
            {session.thinkingLevel ? ` · ${session.thinkingLevel}` : ''}
          </Caption>
        </div>
        <div className="agent-page__badges">
          <Badge tone={statusTone} size="sm" dot>{t(`agent.stream.${stream}`)}</Badge>
          <Badge tone={engine === 'ready' ? 'info' : 'neutral'} size="sm">
            {t(`agent.engine.${engine}`)}
          </Badge>
          {state.busy && <Badge tone="loading" size="sm" dot>{t('agent.busy')}</Badge>}
          {(counts.reviewPending ?? 0) > 0 && (
            <Badge tone="warning" size="sm">{`${t('agent.reviewPending')} ${counts.reviewPending}`}</Badge>
          )}
          {(counts.queueActive ?? 0) + (counts.queueBacklog ?? 0) > 0 && (
            <Badge tone="info" size="sm">{`${t('agent.queue')} ${counts.queueActive ?? 0}/${counts.queueBacklog ?? 0}`}</Badge>
          )}
          <Button variant="ghost" size="sm" icon={<RefreshCwIcon size={14} />}
            ariaLabel={t('agent.reconnect')} title={t('agent.reconnect')} onClick={reconnect} />
        </div>
      </header>

      {state.compaction && (
        <div className={`agent-compaction agent-compaction--${state.compaction.status}`}>
          <Caption>
            {t('agent.compaction', {
              status: state.compaction.status,
              reason: state.compaction.reason,
              before: state.compaction.tokensBefore ?? '?',
              after: state.compaction.tokensAfter ?? '?',
            })}
          </Caption>
        </div>
      )}
      {lastError && <Caption className="agent-page__error">{lastError}</Caption>}

      {offline ? (
        <EngineOffline
          variant={engine === 'failed' ? 'failed' : engine === 'offline' ? 'engine' : 'backend'}
          detail={lastError}
          onRetry={reconnect}
        />
      ) : (
        <div className="agent-page__body">
          <div className="agent-page__main">
            <Transcript
              rows={state.rows}
              libraryRoot={libraryRoot}
              busy={state.busy}
              emptyMessage={t('agent.empty')}
            />
            <Composer
              busy={state.busy}
              disabled={stream === 'offline'}
              steering={state.steering}
              followUp={state.followUp}
              initialDraft={initialDraft}
              onPrompt={sendPrompt}
              onSteer={sendSteer}
              onFollowUp={sendFollowUp}
              onAbort={abortTurn}
            />
          </div>
          {showSide && (
            <aside className="agent-page__side">
              <GoalCard goal={state.goal} />
              {turnRows.length > 0 && (
                <Panel className="agent-turns" title={t('agent.turns')}>
                  <dl className="agent-turns__list">
                    {turnRows.map((row) => (
                      <div key={row.key}>
                        <dt title={row.hint}>{row.label}</dt>
                        <dd title={row.hint}>{row.value}</dd>
                      </div>
                    ))}
                  </dl>
                </Panel>
              )}
            </aside>
          )}
        </div>
      )}

      {open[0] && (
        <InterruptDialog
          interrupt={open[0]}
          onAnswer={answerInterrupt}
          onExpire={expireInterrupt}
        />
      )}
      {open.length > 1 && (
        <Caption className="agent-page__waiting">{t('agent.interrupt.more', { n: open.length - 1 })}</Caption>
      )}
    </main>
  )
}
