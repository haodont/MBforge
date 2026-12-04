/** Consecutive tool calls as one collapsible activity block.
 *
 *  A turn that reads pages, queries the library and inspects three crops would
 *  otherwise push the answer off screen. The block stays open while the turn runs
 *  (so progress is live), folds to a one-line summary when the turn settles, and
 *  keeps the citations reachable in the summary while folded. A single call is
 *  never grouped: Transcript renders it as its own row.
 */

import { useEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'

import CollapsibleSection from '@/components/ui/CollapsibleSection'
import EvidenceChip from './EvidenceChip'
import ToolRow from './ToolRow'
import type { EvidenceRef } from './agentEvidenceRefs'
import type { ToolRowView } from './useAgentStream'

export default function ToolGroup({
  rows,
  libraryRoot,
  busy,
}: {
  rows: ToolRowView[]
  libraryRoot: string
  busy: boolean
}) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(busy)
  /** Only a busy transition changes the fold; expanding a settled group stays
   *  expanded until the next turn starts. */
  const wasBusy = useRef(busy)

  useEffect(() => {
    if (wasBusy.current === busy) return
    wasBusy.current = busy
    setOpen(busy)
  }, [busy])

  const { running, failed, unresolved, evidence } = useMemo(() => {
    const refs = new Map<string, EvidenceRef>()
    let runningCount = 0
    let failedCount = 0
    let unresolvedCount = 0
    for (const row of rows) {
      if (row.status === 'running') runningCount += 1
      if (row.status === 'failed') failedCount += 1
      if (row.status === 'unresolved') unresolvedCount += 1
      for (const ref of row.evidence) {
        if (!refs.has(ref.id)) refs.set(ref.id, ref)
      }
    }
    return {
      running: runningCount,
      failed: failedCount,
      unresolved: unresolvedCount,
      evidence: [...refs.values()],
    }
  }, [rows])

  const tone = failed > 0
    ? 'agent-tool-group--failed'
    : unresolved > 0
      ? 'agent-tool-group--warning'
      : running > 0
        ? 'agent-tool-group--busy'
        : ''

  return (
    <section className={`agent-tool-group ${tone}`.trim()}>
      <CollapsibleSection
        title={(
          <span className="agent-tool-group__title">
            <span>{t('agent.tool.group', { n: rows.length })}</span>
            {running > 0 && (
              <span className="agent-tool-group__stat agent-tool-group__stat--running">
                {`${running} ${t('agent.tool.running')}`}
              </span>
            )}
            {failed > 0 && (
              <span className="agent-tool-group__stat agent-tool-group__stat--danger">
                {`${failed} ${t('agent.tool.failed')}`}
              </span>
            )}
            {unresolved > 0 && (
              <span className="agent-tool-group__stat agent-tool-group__stat--warning">
                {`${unresolved} ${t('agent.tool.unresolved')}`}
              </span>
            )}
          </span>
        )}
        open={open}
        onOpenChange={setOpen}
        compact
      >
        <div className="agent-tool-group__rows">
          {rows.map((row) => (
            <ToolRow key={row.id} row={row} libraryRoot={libraryRoot} grouped />
          ))}
        </div>
      </CollapsibleSection>
      {!open && evidence.length > 0 && (
        <div className="agent-row__evidence agent-tool-group__evidence">
          {evidence.map((ref) => (
            <EvidenceChip key={ref.id} evidence={ref} libraryRoot={libraryRoot} />
          ))}
        </div>
      )}
    </section>
  )
}
