/** HTTP + SSE client for the web-hosted agent turn (plan §15.4).
 *
 *  The types below mirror `src/mbforge/contracts/agent.py` field for field, in the
 *  wire's snake_case: that module is the single source of truth both engines
 *  implement, so a renamed field is a contract change, not a local fix. Every
 *  field the Python model carries a default for is optional here, because a
 *  defaulted field is the one an implementation may omit; the reducer then reads
 *  it with a fallback instead of trusting the sender.
 *
 *  Transport: `EventSource` against `GET /api/v1/agent/events`. Same-origin, so no
 *  Authorization header is involved and the browser replays with `Last-Event-ID`
 *  (= the event `seq`) on its own. The only POSTs are the five session actions —
 *  never a capability invoke, which stays the sole library write path (§8.2).
 */

import { apiUrl, httpGet, httpPost, invokeWithError } from './_utils'
import { ErrorCode } from '@/utils/errors'
import { logger } from '@/utils/logger'

// ── Contract vocabulary ─────────────────────────────

/** Every kind the stream carries, in the union order `EVENT_KINDS` derives. */
export const AGENT_EVENT_KINDS = [
  'delta',
  'message_end',
  'tool_call',
  'tool_result',
  'evidence_ref',
  'notice',
  'goal',
  'queue_pending',
  'compaction',
  'interrupt',
  'interrupt_resolved',
  'subagent',
  'settled',
  'error',
] as const

export type AgentEventKind = (typeof AGENT_EVENT_KINDS)[number]
/** `thinking` renders collapsed and is never the stored answer. */
export type DeltaChannel = 'text' | 'thinking'
export type MessageRole = 'user' | 'assistant' | 'tool' | 'bash' | 'custom' | 'summary'
export type InterruptMethod = 'select' | 'confirm' | 'input' | 'editor'
export type NoticeLevel = 'info' | 'warning' | 'error'
export type RequirementStatus = 'pending' | 'doing' | 'done' | 'blocked'
export type SubagentPhase = 'start' | 'thinking' | 'tool' | 'answer' | 'done' | 'error'
export type SubagentScope = 'library' | 'repo' | 'both'

// ── Shared sub-objects ──────────────────────────────

/** What the agent asks before it continues (§6: only a gate or a human question). */
export interface InterruptSpec {
  method: InterruptMethod
  title: string
  message?: string | null
  options?: string[]
  placeholder?: string | null
  /** An `editor` opens with this text already in the box. */
  prefill?: string | null
  /** Engine auto-resolve deadline: expire the card locally, no event follows. */
  timeout_ms?: number | null
}

export interface GoalRequirement {
  id: string
  text: string
  status: RequirementStatus
  evidence?: string | null
  note?: string | null
}

export interface GoalSnapshot {
  id: string
  title: string
  objective?: string | null
  status?: 'active' | 'paused'
  requirements?: GoalRequirement[]
  constraints?: string[]
  non_goals?: string[]
  created_at?: string | null
}

// ── Message parts (6 kinds, discriminated on `type`) ─

export interface TextPart { type: 'text'; text: string }
export interface ThinkingPart { type: 'thinking'; text: string }
export interface ImagePart { type: 'image'; mime_type: string; data_base64: string }
export interface ToolCallPart {
  type: 'tool_call'
  call_id: string
  tool: string
  args?: Record<string, unknown>
}
export interface ToolResultPart {
  type: 'tool_result'
  call_id: string
  ok: boolean
  payload?: Record<string, unknown> | null
  truncated?: boolean
  duration_ms?: number | null
}
export interface EvidenceRefPart { type: 'evidence_ref'; evidence_id: string }

/** A part is never a rendered card: all display knowledge stays in the frontend. */
export type MessagePart =
  | TextPart
  | ThinkingPart
  | ImagePart
  | ToolCallPart
  | ToolResultPart
  | EvidenceRefPart

// ── Events (14 kinds, discriminated on `kind`) ──────

/** Envelope every event carries; `seq` doubles as the SSE `id`. */
interface EventShell {
  seq: number
  ts: string
  kind: AgentEventKind
}

export interface DeltaEvent extends EventShell {
  kind: 'delta'
  message_id: string
  channel?: DeltaChannel
  text: string
}

/** The whole message; replaces every accumulated `delta` for `message_id`. */
export interface MessageEndEvent extends EventShell {
  kind: 'message_end'
  message_id: string
  role: MessageRole
  parts?: MessagePart[]
}

export interface ToolCallEvent extends EventShell {
  kind: 'tool_call'
  call_id: string
  tool: string
  args?: Record<string, unknown>
}

export interface ToolResultEvent extends EventShell {
  kind: 'tool_result'
  call_id: string
  ok: boolean
  payload?: Record<string, unknown> | null
  truncated?: boolean
  duration_ms?: number | null
}

export interface EvidenceRefEvent extends EventShell {
  kind: 'evidence_ref'
  evidence_id: string
}

/** One line the agent says about itself — not assistant prose, not an error. */
export interface NoticeEvent extends EventShell {
  kind: 'notice'
  message: string
  level?: NoticeLevel
}

export interface GoalEvent extends EventShell {
  kind: 'goal'
  action: 'begin' | 'update' | 'progress' | 'complete' | 'cancel'
  goal_id: string
  goal?: GoalSnapshot | null
  requirements?: GoalRequirement[] | null
  summary?: string | null
  verification?: string[] | null
  risks?: string[] | null
  unmet?: string[] | null
  reason?: string | null
}

/** The complete pending queue, both halves, every time it changes. */
export interface QueuePendingEvent extends EventShell {
  kind: 'queue_pending'
  steering?: string[]
  follow_up?: string[]
}

export interface CompactionEvent extends EventShell {
  kind: 'compaction'
  status: 'start' | 'done' | 'failed'
  reason: 'manual' | 'threshold' | 'overflow'
  tokens_before?: number | null
  tokens_after?: number | null
}

export interface InterruptEvent extends EventShell {
  kind: 'interrupt'
  interrupt_id: string
  ui: InterruptSpec
}

export interface InterruptResolvedEvent extends EventShell {
  kind: 'interrupt_resolved'
  interrupt_id: string
  /** A boolean for `confirm`, a string for the other three methods. */
  answer?: string | boolean | null
  cancelled?: boolean
  expired?: boolean
}

/** Token and timing counters emitted with one settled turn. */
export interface TurnUsage {
  input_tokens?: number | null
  output_tokens?: number | null
  total_tokens?: number | null
  /** Estimated tokens in the next request after history trimming. */
  context_tokens?: number | null
  context_window?: number | null
  /** Model-generation wall-clock time; tool execution is excluded. */
  duration_ms?: number | null
}

/** A read-only child agent's phase, keyed to its parent `subagent` tool call. */
export interface SubagentEvent extends EventShell {
  kind: 'subagent'
  run_id: string
  call_id?: string | null
  preset?: string | null
  scope: SubagentScope
  phase: SubagentPhase
  step?: number
  tool?: string
  detail?: string
  elapsed_ms?: number
  answer_chars?: number
}

export interface SettledEvent extends EventShell {
  kind: 'settled'
  turn_id: string
  aborted?: boolean
  usage?: TurnUsage | null
}

/** Turn-level failure only: a tool failure rides `tool_result.ok`. */
export interface ErrorEvent extends EventShell {
  kind: 'error'
  code: string
  message: string
  call_id?: string | null
}

export type AgentEvent =
  | DeltaEvent
  | MessageEndEvent
  | ToolResultEvent
  | ToolCallEvent
  | EvidenceRefEvent
  | NoticeEvent
  | GoalEvent
  | QueuePendingEvent
  | CompactionEvent
  | InterruptEvent
  | InterruptResolvedEvent
  | SubagentEvent
  | SettledEvent
  | ErrorEvent

// ── Client actions (5, discriminated on `type`) ─────

export interface PromptAction {
  type: 'prompt'
  /** Empty is allowed when `images` carries the only content. */
  text: string
  /** Library references the person picked in the workbench, never a path. */
  attachments?: string[]
  /** Inline screenshots/drawings, bounded by the backend contract. */
  images?: ImagePart[]
}
export interface SteerAction { type: 'steer'; text: string }
export interface FollowUpAction { type: 'follow_up'; text: string }
export interface InterruptResponseAction {
  type: 'interrupt_response'
  interrupt_id: string
  answer?: string | boolean | null
  cancelled?: boolean
}
export interface AbortAction { type: 'abort' }

export type SessionAction =
  | PromptAction
  | SteerAction
  | FollowUpAction
  | InterruptResponseAction
  | AbortAction

/** `type` is the action segment of the route, so the two cannot drift apart. */
const ACTION_PATHS = {
  prompt: '/api/v1/agent/prompt',
  steer: '/api/v1/agent/steer',
  follow_up: '/api/v1/agent/follow_up',
  interrupt_response: '/api/v1/agent/interrupt_response',
  abort: '/api/v1/agent/abort',
} as const satisfies Record<SessionAction['type'], string>

// ── State snapshot ──────────────────────────────────

export interface PendingInterrupt {
  interrupt_id: string
  ui: InterruptSpec
  asked_at: string
}

/** What a client needs on connect: the engine half from the relay, the library
 *  counts from the backend's own stores. `last_seq` is the resync check. */
export interface AgentState {
  engine: 'starting' | 'ready' | 'offline' | 'failed'
  session_id?: string | null
  title?: string | null
  model?: string | null
  thinking_level?: string | null
  busy?: boolean
  last_seq?: number
  pending_interrupts?: PendingInterrupt[]
  goal?: GoalSnapshot | null
  steering?: string[]
  follow_up?: string[]
  review_pending?: number | null
  queue_active?: number | null
  queue_backlog?: number | null
}

export const OFFLINE_AGENT_STATE: AgentState = {
  engine: 'offline',
  pending_interrupts: [],
  steering: [],
  follow_up: [],
  last_seq: 0,
  busy: false,
}

// ── Calls ───────────────────────────────────────────

/** Engine state plus the library counts. Throws when the backend is unreachable;
 *  an engine that is merely not running answers 200 with `engine: "offline"`. */
export async function getAgentState(): Promise<AgentState> {
  return invokeWithError(() => httpGet<AgentState>('/api/v1/agent/state'), ErrorCode.ApiError)
}

/** Send one of the five session actions to `/api/v1/agent/<type>`. */
export async function postAgentAction(action: SessionAction): Promise<void> {
  const body: Record<string, unknown> = { type: action.type }
  if ('text' in action) body.text = action.text
  if ('attachments' in action && action.attachments) body.attachments = action.attachments
  if ('images' in action && action.images?.length) body.images = action.images
  if (action.type === 'interrupt_response') {
    body.interrupt_id = action.interrupt_id
    body.answer = action.answer ?? null
    body.cancelled = action.cancelled ?? false
  }
  await invokeWithError(
    () => httpPost<{ success?: boolean }>(ACTION_PATHS[action.type], body),
    ErrorCode.ApiError,
  )
}

// ── Stream ──────────────────────────────────────────

export type AgentStreamStatus = 'connecting' | 'live' | 'reconnecting' | 'offline'

export interface AgentEventHandlers {
  /** One parsed contract event. */
  onEvent: (event: AgentEvent) => void
  /** Transport state, so the page can say "reconnecting" instead of hanging. */
  onStatus?: (status: AgentStreamStatus, detail?: string) => void
}

const EVENT_URL = '/api/v1/agent/events'

/** Accept only an envelope the contract defines: an unknown `kind` or a missing
 *  `seq` is relay drift, and a row without a cursor could not be replayed. */
export function parseAgentEvent(raw: unknown): AgentEvent | null {
  if (typeof raw !== 'object' || raw === null) return null
  const record = raw as Record<string, unknown>
  const kind = record.kind
  if (typeof kind !== 'string') return null
  if (!(AGENT_EVENT_KINDS as readonly string[]).includes(kind)) return null
  if (typeof record.seq !== 'number') return null
  if (typeof record.ts !== 'string') return null
  return raw as AgentEvent
}

/**
 * Subscribe to the session event stream from `cursor` (the last `seq` applied).
 *
 * The backend maps each event to SSE `id: seq` / `event: kind` / `data: envelope`,
 * so a named listener per kind is required — `onmessage` alone would never fire —
 * and `?after=` plus the browser's own `Last-Event-ID` give the same replay cursor.
 * An `error` event is ambiguous on the wire: a backend `kind:"error"` event arrives
 * as a MessageEvent with data, a transport failure arrives as a bare Event.
 */
export function subscribeAgentEvents(
  cursor: number,
  handlers: AgentEventHandlers,
): { close: () => void } {
  const url = apiUrl(`${EVENT_URL}?after=${encodeURIComponent(String(cursor))}`)
  const source = new EventSource(url)
  let closed = false

  const ingest = (raw: unknown): void => {
    let parsed: unknown = raw
    if (typeof raw === 'string') {
      try {
        parsed = JSON.parse(raw)
      } catch {
        logger.warn('[agent] dropped a non-JSON stream frame')
        return
      }
    }
    const event = parseAgentEvent(parsed)
    if (!event) {
      logger.warn('[agent] dropped a malformed stream frame')
      return
    }
    handlers.onEvent(event)
  }

  const listen = (type: string): void => {
    source.addEventListener(type, (raw: Event) => {
      const data: unknown = (raw as MessageEvent).data
      if (typeof data !== 'string') return
      ingest(data)
    })
  }
  AGENT_EVENT_KINDS.forEach(listen)
  // Unnamed frames still carry the kind in their body.
  source.onmessage = (raw: MessageEvent) => ingest(raw.data)

  source.onopen = () => {
    if (!closed) handlers.onStatus?.('live')
  }
  source.onerror = (raw: Event) => {
    if (closed) return
    // EventSource is CONNECTING while it retries on its own; only a CLOSED
    // source needs the host to reconnect with a fresh cursor.
    const detail = source.readyState === EventSource.CLOSED ? 'closed' : 'retrying'
    handlers.onStatus?.('reconnecting', detail)
    logger.warn('[agent] event stream interrupted', raw.type)
  }

  return {
    close: () => {
      closed = true
      source.close()
      handlers.onStatus?.('offline')
    },
  }
}
