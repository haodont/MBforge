import { useEffect, useRef } from 'react'
import { useTranslation } from 'react-i18next'
import type { IngestTask } from '../api/http/ingest_queue'
import { toast } from '../components/ui/Toast'
import { queryClient } from '../api/query/client'
import { queryKeys } from '../api/query/keys'
import { useIngestQueue } from '../api/query/hooks/useIngestQueue'
import type { DocumentInfo } from '../api/http/library'

/** Human name for a task: cached document title, then its file name, then id. */
function taskName(task: IngestTask): string {
  const cached = queryClient.getQueryData<{ documents: DocumentInfo[] }>(
    queryKeys.documents.list(),
  )
  const document = cached?.documents.find((item) => item.doc_id === task.doc_id)
  if (document?.title) return document.title
  const file = task.file_path.split(/[\\/]/).pop() ?? ''
  if (file) return file.replace(/\.[^.]+$/, '')
  return document?.file_name || task.doc_id
}

/**
 * Toast pipeline outcomes app-wide.
 *
 * Subscribes to the shared `useIngestQueue` query — the single `ingestList`
 * client — instead of polling the endpoint a second time, and mirrors the
 * status transitions (done/failed) into a bottom-right toast. Completion also
 * invalidates the queue, documents, molecules and review caches so the Tasks
 * page and every derived view refresh immediately, wherever the user is.
 */
export function useIngestNotifications(libraryRoot: string): void {
  const { t } = useTranslation()
  const { data: tasks } = useIngestQueue(libraryRoot)
  const lastStatusRef = useRef<Record<string, IngestTask['status']>>({})
  const mountedRef = useRef(false)

  useEffect(() => {
    lastStatusRef.current = {}
    mountedRef.current = false
  }, [libraryRoot])

  useEffect(() => {
    if (!tasks) return
    const currentMap: Record<string, IngestTask['status']> = {}
    for (const task of tasks) {
      currentMap[task.id] = task.status
    }
    const prevMap = lastStatusRef.current
    // The first observation only records the baseline: a page reload must not
    // replay every already-finished job as a new notification.
    if (!mountedRef.current) {
      lastStatusRef.current = currentMap
      mountedRef.current = true
      return
    }
    for (const task of tasks) {
      const becameDone = task.status === 'done' && prevMap[task.id] !== 'done'
      const becameFailed = task.status === 'failed' && prevMap[task.id] !== 'failed'
      if (!becameDone && !becameFailed) continue

      // A settled job changes the task row, the document, its molecules and the
      // review queue; refresh all of them so the Tasks page updates without the
      // next poll tick.
      void queryClient.invalidateQueries({ queryKey: queryKeys.ingest.all })
      void queryClient.invalidateQueries({ queryKey: queryKeys.documents.all })
      void queryClient.invalidateQueries({ queryKey: queryKeys.molecules.all })
      void queryClient.invalidateQueries({ queryKey: queryKeys.review.all })

      const name = taskName(task)
      if (becameDone) {
        toast.success(t('queue.notifyDone', { name }), { duration: 5000 })
      } else {
        toast.error(t('queue.notifyFailed', { name }), { duration: 5000 })
      }
    }
    lastStatusRef.current = currentMap
  }, [tasks, libraryRoot, t])
}
