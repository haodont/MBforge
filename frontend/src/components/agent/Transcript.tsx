/** The transcript: rows in stream order, each drawn by its own kind (plan §15.4).
 *
 *  A `notice` is a line the agent says about itself and must not read as assistant
 *  prose (§4), so it gets its own row shape; a turn-level `error` gets its own too,
 *  while a tool failure stays on the tool row that already shows it (§4 constraint 5).
 *  Scrolling sticks to the bottom while a turn runs and releases as soon as the person
 *  scrolls up to read something.
 */

import { useEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'

import Badge from '@/components/ui/Badge'
import Button from '@/components/ui/Button'
import Caption from '@/components/ui/Caption'
import EmptyState from '@/components/ui/EmptyState'
import InlineAlert from '@/components/ui/InlineAlert'
import ScrollColumn from '@/components/ui/ScrollColumn'
import { ChevronDownIcon } from '@/components/icons'
import { observeResize } from '@/utils/resize'
import MessageRow from './MessageRow'
import ToolGroup from './ToolGroup'
import ToolRow from './ToolRow'
import type { ToolRowView, TranscriptRow } from './useAgentStream'

/** How far from the bottom still counts as "the person is following along". */
const STICK_THRESHOLD = 80

type TranscriptItem =
  | { kind: 'row'; row: TranscriptRow }
  | { kind: 'tool-group'; id: string; rows: ToolRowView[] }

/** Fold each run of consecutive tool calls into one block; a lone call stays a row. */
function groupRows(rows: TranscriptRow[]): TranscriptItem[] {
  const items: TranscriptItem[] = []
  for (let index = 0; index < rows.length; index += 1) {
    const row = rows[index]
    if (row.kind !== 'tool') {
      items.push({ kind: 'row', row })
      continue
    }
    let end = index + 1
    while (end < rows.length && rows[end].kind === 'tool') end += 1
    const run = rows.slice(index, end) as ToolRowView[]
    items.push(run.length > 1
      ? { kind: 'tool-group', id: `group:${run[0].id}`, rows: run }
      : { kind: 'row', row })
    index = end - 1
  }
  return items
}

export default function Transcript({
  rows,
  libraryRoot,
  busy,
  emptyMessage,
}: {
  rows: TranscriptRow[]
  libraryRoot: string
  busy: boolean
  emptyMessage: string
}) {
  const { t } = useTranslation()
  const scrollRef = useRef<HTMLDivElement>(null)
  const contentRef = useRef<HTMLDivElement>(null)
  const stuckRef = useRef(true)
  /** Mirrors `stuckRef` for the floating "back to latest" control, which must
   *  appear only while the person is reading earlier turns. */
  const [away, setAway] = useState(false)
  /** Sticking to the bottom fires a scroll event of our own; without this window
   *  the handler reads it as the person leaving the bottom and stops following. */
  const ignoreScrollUntil = useRef(0)

  useEffect(() => {
    const node = scrollRef.current
    const content = contentRef.current
    if (!node || !content) return
    const stick = () => {
      if (!stuckRef.current) return
      ignoreScrollUntil.current = Date.now() + 150
      node.scrollTop = node.scrollHeight
    }
    stick()
    // Rows arriving is not the only way the column grows: a markdown block, a
    // mermaid render or an image settling changes the height with no new event,
    // and the page then sits mid-transcript while the turn keeps running.
    // `stick` writes scrollTop, so it must not run inside the observer's own
    // delivery (see utils/resize).
    return observeResize(content, stick)
  }, [rows, busy])

  const items = useMemo(() => groupRows(rows), [rows])

  if (rows.length === 0) {
    return <EmptyState message={emptyMessage} className="agent-transcript__empty" />
  }

  const jumpToLatest = (): void => {
    const node = scrollRef.current
    if (!node) return
    ignoreScrollUntil.current = Date.now() + 150
    stuckRef.current = true
    setAway(false)
    node.scrollTop = node.scrollHeight
  }

  return (
    <div className="agent-transcript__wrap">
      <ScrollColumn
        ref={scrollRef}
        className="agent-transcript"
        as="section"
        aria-label={t('agent.transcript')}
        onScroll={(event) => {
          if (Date.now() < ignoreScrollUntil.current) return
          const node = event.currentTarget
          const atBottom = node.scrollHeight - node.scrollTop - node.clientHeight <= STICK_THRESHOLD
          stuckRef.current = atBottom
          setAway(!atBottom)
        }}
      >
        <div ref={contentRef} className="agent-transcript__content">
          {items.map((item) => {
            if (item.kind === 'tool-group') {
              return (
                <ToolGroup
                  key={item.id}
                  rows={item.rows}
                  libraryRoot={libraryRoot}
                  busy={busy}
                />
              )
            }
            const row = item.row
            switch (row.kind) {
              case 'message':
                return <MessageRow key={row.id} row={row} libraryRoot={libraryRoot} />
              case 'tool':
                return <ToolRow key={row.id} row={row} libraryRoot={libraryRoot} />
              case 'notice':
                return (
                  <div key={row.id} className={`agent-notice agent-notice--${row.level}`}>
                    <Badge tone={row.level === 'error' ? 'danger' : row.level === 'warning' ? 'warning' : 'neutral'} size="sm">
                      {t(`agent.notice.${row.level}`)}
                    </Badge>
                    <span className="agent-notice__text">{row.text}</span>
                  </div>
                )
              case 'error':
                return (
                  <InlineAlert key={row.id} tone="danger" title={row.code}>
                    <span>{row.text}</span>
                    {row.callId && <Caption className="agent-error__call">{`call ${row.callId}`}</Caption>}
                  </InlineAlert>
                )
              default:
                return null
            }
          })}
          {busy && <div className="agent-transcript__pending">{t('agent.working')}</div>}
        </div>
      </ScrollColumn>
      {away && (
        <Button
          variant="secondary"
          size="sm"
          className="agent-transcript__jump"
          icon={<ChevronDownIcon size={14} />}
          onClick={jumpToLatest}
        >
          {t('agent.jumpToLatest')}
        </Button>
      )}
    </div>
  )
}
