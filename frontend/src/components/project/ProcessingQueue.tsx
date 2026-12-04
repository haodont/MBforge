import { useEffect, useMemo, useState } from 'react'
import PageContainer from '../ui/PageContainer'
import { useTranslation } from 'react-i18next'
import { LoadingState } from '../ui/LoadingState'
import EmptyState from '../ui/EmptyState'
import InlineAlert from '../ui/InlineAlert'
import { QueueIcon } from '../icons'
import { WorkerStatusBadge } from './WorkerStatusBadge'
import { QueueStatsRow } from './QueueStatsRow'
import { QueueFilters, QueueHideDoneToggle } from './QueueFilters'
import { QueueTaskList } from './QueueTaskList'
import { useQueueFilters } from './useQueueFilters'
import { useQueueLogs } from './useQueueLogs'
import { deduplicateTasksByDocId } from './queueUtils'
import {
  useIngestQueue,
  useWorkerStatus,
} from '@/api/query/hooks'
import { useIngestSSE } from '@/api/query/useIngestSSE'
import type { QueueStats } from '@/api/http/ingest_queue'

import { useAppContext } from '../../context/AppContext'

export default function ProcessingQueue() {
  const { libraryRoot } = useAppContext()
  const { t } = useTranslation()

  // ── React Query data ─────────────────────────────────────────
  const { data: tasks = [], isLoading } = useIngestQueue(libraryRoot)
  const { data: workerData } = useWorkerStatus()
  const workerStatus = workerData?.status === 'online' ? 'online' : 'offline' as 'online' | 'offline' | 'unknown'
  const queueTasks = useMemo(() => deduplicateTasksByDocId(tasks), [tasks])

  // One queue read feeds both the task list and the stat pills: the counts are
  // derived from the same rows, so there is no second queue endpoint.
  const stats = useMemo<QueueStats>(() => {
    const byStatus = new Map<string, number>()
    for (const task of queueTasks) {
      byStatus.set(task.status, (byStatus.get(task.status) ?? 0) + 1)
    }
    return {
      total: queueTasks.length,
      pending: byStatus.get('pending') ?? 0,
      processing: byStatus.get('processing') ?? 0,
      done: byStatus.get('done') ?? 0,
      failed: byStatus.get('failed') ?? 0,
      cancelled: byStatus.get('cancelled') ?? 0,
      by_status: Object.fromEntries(byStatus),
    }
  }, [queueTasks])

  // ── Feature hooks ────────────────────────────────────────────
  const { filter, setFilter, hideDone, setHideDone, visibleTasks, counts } = useQueueFilters(queueTasks)
  const { logMap, expandedLogDocs, toggleLogs, logSources } = useQueueLogs({ libraryRoot, tasks })

  // Track the "most interesting" processing attempt for SSE subscription.
  const activeTask = useMemo(() => {
    return queueTasks.find(t => t.status === 'processing') ?? null
  }, [queueTasks])

  // SSE bridge — pushes real-time stage changes into the query cache.
  useIngestSSE({
    libraryRoot,
    docId: activeTask?.doc_id ?? null,
    jobId: activeTask?.job_id ?? null,
  })

  // Live "now" timestamp for elapsed-time displays.
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const hasProcessing = queueTasks.some((t) => t.status === 'processing')
    if (!hasProcessing) return
    const id = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(id)
  }, [queueTasks])

  if (isLoading) {
    return (
      <PageContainer>
        <div className="workspace-loading">
          <LoadingState variant="spinner" message="Loading..." />
        </div>
      </PageContainer>
    )
  }

  return (
    <PageContainer>
      <div className="queue-page">
        {/* ----- Hero / header ----- */}
        <header className="queue-page-header">
          <div className="queue-page-title-row">
            <div className="queue-page-title">
              <span className="queue-page-icon" aria-hidden>
                <QueueIcon size={22} />
              </span>
              <h1 className="queue-page-title-text">{t('queue.title')}</h1>
              <WorkerStatusBadge status={workerStatus} />
            </div>
            <div className="queue-page-header-actions">
              <QueueHideDoneToggle hideDone={hideDone} onChange={setHideDone} />
            </div>
          </div>

          {/* ----- Stats row ----- */}
          <QueueStatsRow stats={stats} hasTasks={queueTasks.length > 0} />
        </header>

        {/* ----- Model gate banner ----- */}
        {workerData?.model_gate && !workerData.model_gate.ready && (
          <InlineAlert tone="warning" title={t('queue.modelsBlockedTitle')}>
            {t('queue.modelsBlockedBody', {
              models: workerData.model_gate.missing.map((m) => m.name).join(', '),
            })}
          </InlineAlert>
        )}

        {/* ----- Filter chips ----- */}
        {queueTasks.length > 0 && (
          <QueueFilters filter={filter} counts={counts} onFilterChange={setFilter} />
        )}

        {/* ----- Log sources ----- */}
        {/* One query-backed bridge per expanded document feeds the merge map. */}
        {logSources}

        {/* ----- Task list ----- */}
        {visibleTasks.length === 0 ? (
          <EmptyState
            className="queue-empty"
            message={queueTasks.length === 0 ? t('queue.emptyHint') : t('queue.filterHint')}
            icon={
              <div className="queue-empty-icon">
                <QueueIcon size={28} />
              </div>
            }
          />
        ) : (
          <QueueTaskList
            tasks={visibleTasks}
            now={now}
            expandedLogDocs={expandedLogDocs}
            logMap={logMap}
            onToggleLogs={toggleLogs}
          />
        )}
      </div>
    </PageContainer>
  )
}
