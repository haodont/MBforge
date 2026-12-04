/** Ingest queue — 文档处理队列操作 via HTTP. */

import { httpPost, httpGet, invokeWithError, apiUrl } from './_utils'
import { ErrorCode } from '@/utils/errors'
import { logger } from '@/utils/logger'

/** A required model that is blocking ingest queue claiming. */
export interface ReadinessBlockingModel {
  id: string
  name: string
  status: string
  error: string | null
}

/** Whether the ingest queue may claim documents, and why not. */
export interface ReadinessModelGate {
  ready: boolean
  required: string[]
  missing: ReadinessBlockingModel[]
  reason: string | null
}

export type IngestStageStatus = 'pending' | 'running' | 'success' | 'error'

export interface IngestTask {
  id: string
  job_id: string
  file_path: string
  doc_id: string
  status: 'pending' | 'processing' | 'done' | 'failed' | 'cancelled'
  stage: string
  retry_count: number
  error: string | null
  file_size_bytes: number | null
  started_at: number | null
  created_at: number
  updated_at: number
  priority: number
  stage_statuses: Record<string, IngestStageStatus>
}

export interface QueueStats {
  total: number
  pending?: number
  processing?: number
  done?: number
  failed?: number
  cancelled?: number
  avg_stage_durations_ms?: number[]
  by_status?: Record<string, number>
}

export interface IngestQueueUpdateEvent {
  doc_id: string
  stage: string
  stats: QueueStats
}

export interface IngestWorkerHeartbeatEvent {
  library_root: string
  ts: number
  alive: boolean
}

export interface IngestLogEvent {
  doc_id: string
  stage: string
  /** "info" | "warn" | "error" */
  level: string
  message: string
  /** Unix epoch milliseconds */
  ts_ms: number
  /** 关联 task id（仅 DB 落库通道携带） */
  task_id?: string | null
}

/** DB 落库通道的日志行（与 IngestLogEvent 同构）。 */
export type IngestLogRecord = IngestLogEvent

interface IngestLogsResponse {
  logs?: IngestLogRecord[] | null
}

/** Track C: 嵌入阶段子进度事件 */
export interface IngestEmbedEvent {
  doc_id: string
  action: 'start' | 'done' | 'failed' | 'skipped'
  model: string
  progress: number
  error?: string
}

/** Pipeline SSE event payload (error/warning/info etc.). */
export interface IngestPipelineEvent {
  stage: string
  event: string
  message: string
  ts_ms: number
  data?: Record<string, unknown>
}

export interface IngestEventHandlers {
  onEvent?: (event: IngestPipelineEvent) => void
  onError?: (error: Event) => void
  onClose?: () => void
}

/**
 * Subscribe to real-time pipeline events for one document generation via SSE.
 *
 * The SSE event name is the level (error/warning/info). The returned `close()`
 * must be called on unmount to release the EventSource. On `onerror` we do not
 * close the connection so the browser can auto-reconnect.
 */
export function subscribeIngestEvents(
  libraryRoot: string,
  docId: string,
  jobId: string,
  handlers: IngestEventHandlers,
): { close: () => void } {
  const url = apiUrl(
    `/api/v1/pipeline/events/${encodeURIComponent(docId)}?library_root=${encodeURIComponent(libraryRoot)}&job_id=${encodeURIComponent(jobId)}`,
  )
  const es = new EventSource(url)

  const handleNamedEvent = (level: string, raw: MessageEvent) => {
    try {
      const parsed = JSON.parse(String(raw.data)) as IngestPipelineEvent
      handlers.onEvent?.(parsed)
    } catch {
      handlers.onEvent?.({
        stage: '',
        event: level,
        message: String(raw.data),
        ts_ms: Date.now(),
      })
    }
  }

  // SSE event names are the level values emitted by the backend.
  const levels = ['warning', 'info', 'debug'] as const
  levels.forEach((level) => {
    es.addEventListener(level, (raw) => handleNamedEvent(level, raw))
  })

  // `error` named events must be distinguished from native EventSource errors.
  // A backend `event: error` message arrives as a MessageEvent with data,
  // whereas a native connection error is a plain Event with no data.
  es.addEventListener('error', (raw) => {
    if (raw instanceof MessageEvent && raw.data !== '') {
      handleNamedEvent('error', raw)
      return
    }
    logger.error('[subscribeIngestEvents] SSE error:', raw)
    handlers.onError?.(raw)
  })

  // Fallback for unnamed/default messages.
  es.onmessage = (raw) => handleNamedEvent(raw.type || 'message', raw)

  es.onerror = (err) => {
    logger.error('[subscribeIngestEvents] SSE error:', err)
    handlers.onError?.(err)
    // Intentionally do not close; allow browser-level auto-reconnect.
  }

  return {
    close: () => {
      es.close()
      handlers.onClose?.()
    },
  }
}

interface IngestListResponse {
  tasks: IngestTask[]
}

export async function ingestList(libraryRoot: string): Promise<IngestTask[]> {
  return invokeWithError(
    () => httpPost<IngestListResponse>('/api/v1/pipeline/queue', { library_root: libraryRoot })
      .then((r) => Array.isArray(r.tasks) ? r.tasks : []),
    ErrorCode.ApiError,
  )
}

export interface IngestWorkerStatus {
  status: string
  ts: number
  /** 必需模型未就绪时解释队列为何暂停；探测失败或未上报时为 null。 */
  model_gate?: ReadinessModelGate | null
}

export async function ingestWorkerStatus(): Promise<IngestWorkerStatus> {
  try {
    return await httpGet<IngestWorkerStatus>('/api/v1/pipeline/worker/status')
  } catch {
    return { status: 'offline', ts: 0 }
  }
}

/** 获取某 doc_id 的最近 N 条 ingest 日志（DB 兜底通道）。
 *  默认 limit=500；可按需调小。 */
export async function ingestGetLogs(
  libraryRoot: string,
  docId: string,
  limit?: number,
): Promise<IngestLogRecord[]> {
  return invokeWithError(
    () =>
      httpPost<IngestLogsResponse>('/api/v1/pipeline/queue/logs', {
        library_root: libraryRoot,
        doc_id: docId,
        limit,
      }).then((response) => (Array.isArray(response.logs) ? response.logs : [])),
    ErrorCode.ApiError,
  )
}
