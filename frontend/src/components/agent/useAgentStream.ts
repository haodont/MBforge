/** Event stream → renderable transcript (plan §15.4).
 *
 *  The reducer is pure and exported on its own so the ordering rules of §4 can be
 *  proven without a backend: `delta` is only a typewriter and `message_end` owns the
 *  body, a `tool_result` finds its `tool_call` by `call_id`, an `interrupt` opens a
 *  question and `interrupt_resolved` — including one the client expired itself —
 *  closes it, and a cursor the server cannot match means the relay restarted, so the
 *  transcript is rebuilt from `GET /api/v1/agent/state` instead of a partial replay.
 *
 *  Nothing here decides what a payload *means*: evidence ids are lifted out of a tool
 *  result by `agentEvidenceRefs` and hydrated later through the existing evidence
 *  read, which is where the document, page and bbox come from.
 */

import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from 'react'

import {
  getAgentState,
  postAgentAction,
  subscribeAgentEvents,
  type AgentEvent,
  type AgentState,
  type AgentStreamStatus,
  type EvidenceRefPart,
  type GoalRequirement,
  type GoalSnapshot,
  type ImagePart,
  type InterruptSpec,
  type MessagePart,
  type MessageRole,
  type NoticeLevel,
  type SessionAction,
  type SubagentPhase,
  type SubagentScope,
  type TurnUsage,
} from '@/api/http/agent'
import { extractEvidenceRefs, type EvidenceRef } from './agentEvidenceRefs'
import { logger } from '@/utils/logger'

// ── View model ──────────────────────────────────────

export interface MessageRowView {
  kind: 'message'
  id: string
  messageId: string
  role: MessageRole
  /** Concatenated `text` parts once settled, accumulated deltas while streaming. */
  text: string
  thinking: string
  /** Present only on a settled message: the authoritative body (§4 constraint 2). */
  parts: MessagePart[] | null
  evidence: EvidenceRef[]
  streaming: boolean
  /** An optimistic row for a prompt the engine has not echoed yet. */
  local: boolean
  seq: number
}

export type ToolRowStatus = 'running' | 'ok' | 'failed' | 'unresolved'

export interface SubagentProgressView {
  runId: string
  phase: SubagentPhase
  step: number
  tool: string
  detail: string
  elapsedMs: number
  answerChars: number
  preset: string | null
  scope: SubagentScope
}

export interface ToolRowView {
  kind: 'tool'
  id: string
  callId: string
  /** Empty when a `tool_result` arrived without its `tool_call` frame. */
  tool: string
  args: Record<string, unknown>
  status: ToolRowStatus
  payload: Record<string, unknown> | null
  truncated: boolean
  durationMs: number | null
  startedAt: string
  endedAt: string | null
  evidence: EvidenceRef[]
  /** Present only on a `subagent` call: UI-only child progress. */
  subagent?: SubagentProgressView
  seq: number
}

export interface NoticeRowView {
  kind: 'notice'
  id: string
  level: NoticeLevel
  text: string
  seq: number
}

export interface ErrorRowView {
  kind: 'error'
  id: string
  code: string
  text: string
  callId: string | null
  seq: number
}

export type TranscriptRow =
  | MessageRowView
  | ToolRowView
  | NoticeRowView
  | ErrorRowView

export interface InterruptResolution {
  answer: string | boolean | null
  cancelled: boolean
  expired: boolean
}

export interface InterruptView {
  id: string
  ui: InterruptSpec
  askedAt: string
  /** Epoch ms the card expires itself at, or null when it waits indefinitely. */
  deadline: number | null
  resolved: InterruptResolution | null
}

export interface GoalCardView {
  snapshot: GoalSnapshot
  action: 'begin' | 'update' | 'progress' | 'complete' | 'cancel'
  summary: string | null
  verification: string[] | null
  risks: string[] | null
  unmet: string[] | null
  reason: string | null
}

export interface CompactionView {
  status: 'start' | 'done' | 'failed'
  reason: string
  tokensBefore: number | null
  tokensAfter: number | null
}

export interface AgentStreamState {
  rows: TranscriptRow[]
  /** Highest `seq` applied; also the reconnect cursor and the resync check. */
  cursor: number
  busy: boolean
  goal: GoalCardView | null
  steering: string[]
  followUp: string[]
  interrupts: InterruptView[]
  compaction: CompactionView | null
  lastTurn: { turnId: string; aborted: boolean; usage: TurnUsage | null } | null
  /** Citations that arrived before any message row existed to carry them. */
  pendingEvidence: EvidenceRef[]
}

export type AgentStreamAction =
  | { type: 'event'; event: AgentEvent }
  | { type: 'resync'; state: AgentState }
  | { type: 'local-prompt'; text: string; id: string; images?: ImagePart[] }
  | { type: 'local-error'; text: string; id: string }
  | { type: 'answer-interrupt'; id: string; resolution: InterruptResolution }
  | { type: 'reset' }

/** Rows are capped: a long session replays up to the relay's ring size at connect. */
const MAX_ROWS = 600
/** Only the most recent answered questions are remembered as closed cards. */
const MAX_RESOLVED_INTERRUPTS = 8

export function createAgentStreamState(): AgentStreamState {
  return {
    rows: [],
    cursor: 0,
    busy: false,
    goal: null,
    steering: [],
    followUp: [],
    interrupts: [],
    compaction: null,
    lastTurn: null,
    pendingEvidence: [],
  }
}

// ── Reducer helpers ─────────────────────────────────

const messageRowId = (messageId: string): string => `msg:${messageId}`
const toolRowId = (callId: string): string => `tool:${callId}`

function isType<T extends MessagePart['type']>(
  part: MessagePart,
  type: T,
): part is Extract<MessagePart, { type: T }> {
  return part.type === type
}

function joinParts(parts: MessagePart[], type: 'text' | 'thinking'): string {
  return parts
    .filter((part): part is TextPartView | ThinkingPartView => isType(part, type))
    .map((part) => part.text)
    .join('\n')
}

type TextPartView = Extract<MessagePart, { type: 'text' }>
type ThinkingPartView = Extract<MessagePart, { type: 'thinking' }>

function evidenceFromParts(parts: MessagePart[]): EvidenceRef[] {
  return parts
    .filter((part): part is EvidenceRefPart => isType(part, 'evidence_ref'))
    .map((part) => ({ id: part.evidence_id, page: null, docId: null }))
}

function mergeEvidence(existing: EvidenceRef[], added: EvidenceRef[]): EvidenceRef[] {
  if (added.length === 0) return existing
  const byId = new Map(existing.map((ref) => [ref.id, ref] as const))
  for (const ref of added) {
    const prior = byId.get(ref.id)
    // Keep a page hint once known: an id-only citation cannot improve on it.
    if (prior && prior.page !== null && ref.page === null) continue
    byId.set(ref.id, ref)
  }
  return [...byId.values()]
}

/** Drop the oldest finished rows once the transcript exceeds the cap. */
function trimRows(rows: TranscriptRow[]): TranscriptRow[] {
  if (rows.length <= MAX_ROWS) return rows
  const target = rows.length - MAX_ROWS
  const streaming = rows.findIndex((row) => row.kind === 'message' && row.streaming)
  return rows.slice(streaming !== -1 && streaming < target ? streaming : target)
}

function upsertToolRow(
  rows: TranscriptRow[],
  callId: string,
  patch: Partial<Omit<ToolRowView, 'kind' | 'id' | 'callId' | 'seq'>> & { tool?: string },
  at: string,
  seq: number,
): TranscriptRow[] {
  const index = rows.findIndex((row) => row.kind === 'tool' && row.callId === callId)
  if (index !== -1) {
    const next = [...rows]
    next[index] = { ...(rows[index] as ToolRowView), ...patch, seq }
    return next
  }
  const row: ToolRowView = {
    kind: 'tool',
    id: toolRowId(callId),
    callId,
    tool: patch.tool ?? '',
    args: patch.args ?? {},
    status: patch.status ?? 'running',
    payload: patch.payload ?? null,
    truncated: patch.truncated ?? false,
    durationMs: patch.durationMs ?? null,
    startedAt: patch.startedAt ?? at,
    endedAt: patch.endedAt ?? null,
    evidence: patch.evidence ?? [],
    subagent: patch.subagent,
    seq,
  }
  return [...rows, row]
}

/** Fold a settled message's tool parts into the tool rows, so a replay that lost the
 *  separate tool frames still shows the call and its result. */
function foldMessageParts(
  rows: TranscriptRow[],
  parts: MessagePart[],
  at: string,
  seq: number,
): TranscriptRow[] {
  let next = rows
  for (const part of parts) {
    if (isType(part, 'tool_call')) {
      next = upsertToolRow(
        next,
        part.call_id,
        { tool: part.tool, args: part.args ?? {}, status: 'running' },
        at,
        seq,
      )
    } else if (isType(part, 'tool_result')) {
      next = upsertToolRow(
        next,
        part.call_id,
        {
          status: part.ok ? 'ok' : 'failed',
          payload: part.payload ?? null,
          truncated: part.truncated ?? false,
          durationMs: part.duration_ms ?? null,
          endedAt: at,
          evidence: extractEvidenceRefs(part.payload),
        },
        at,
        seq,
      )
    }
  }
  return next
}

/** Merge a goal event into the card: a progress update may carry only requirements. */
function applyGoal(
  current: GoalCardView | null,
  event: Extract<AgentEvent, { kind: 'goal' }>,
): GoalCardView | null {
  const requirements: GoalRequirement[] | null = event.requirements ?? event.goal?.requirements ?? null
  const snapshot: GoalSnapshot | null =
    event.goal ??
    (current && event.goal_id === current.snapshot.id ? current.snapshot : null) ??
    // A lifecycle event naming a goal the client never saw defined still deserves a
    // card: its requirements and outcome are what the person is watching.
    (requirements ? { id: event.goal_id, title: event.goal_id, requirements } : null)
  if (snapshot === null) return current
  return {
    snapshot: requirements
      ? { ...snapshot, requirements: mergeRequirements(snapshot.requirements ?? [], requirements) }
      : snapshot,
    action: event.action,
    summary: event.summary ?? (event.action === 'update' ? current?.summary ?? null : null),
    verification: event.verification ?? null,
    risks: event.risks ?? null,
    unmet: event.unmet ?? null,
    reason: event.reason ?? null,
  }
}

function mergeRequirements(
  existing: GoalRequirement[],
  incoming: GoalRequirement[],
): GoalRequirement[] {
  const byId = new Map(existing.map((item) => [item.id, item] as const))
  for (const item of incoming) byId.set(item.id, item)
  return [...byId.values()]
}

function interruptDeadline(ui: InterruptSpec, askedAt: string): number | null {
  const timeout = ui.timeout_ms
  if (typeof timeout !== 'number') return null
  const asked = Date.parse(askedAt)
  return Number.isFinite(asked) ? asked + timeout : null
}

function trimResolved(interrupts: InterruptView[]): InterruptView[] {
  const resolved = interrupts.filter((item) => item.resolved !== null)
  if (resolved.length <= MAX_RESOLVED_INTERRUPTS) return interrupts
  const drop = new Set(
    resolved.slice(0, resolved.length - MAX_RESOLVED_INTERRUPTS).map((item) => item.id),
  )
  return interrupts.filter((item) => !drop.has(item.id))
}

// ── Reducer ─────────────────────────────────────────

function applyEvent(state: AgentStreamState, event: AgentEvent): AgentStreamState {
  // A frame at or below the cursor was applied already (a reconnect replays the tail
  // of the relay's ring), and an out-of-order frame has no safe meaning.
  if (event.seq <= state.cursor) return state

  const base: AgentStreamState = { ...state, cursor: event.seq }

  switch (event.kind) {
    case 'delta': {
      const channel = event.channel ?? 'text'
      const id = messageRowId(event.message_id)
      const index = state.rows.findIndex((row) => row.kind === 'message' && row.id === id)
      if (index === -1) {
        const row: MessageRowView = {
          kind: 'message',
          id,
          messageId: event.message_id,
          role: 'assistant',
          text: channel === 'text' ? event.text : '',
          thinking: channel === 'thinking' ? event.text : '',
          parts: null,
          evidence: state.pendingEvidence,
          streaming: true,
          local: false,
          seq: event.seq,
        }
        return { ...base, rows: trimRows([...state.rows, row]), pendingEvidence: [] }
      }
      const existing = state.rows[index] as MessageRowView
      // The authoritative body already arrived: a late delta must not reopen it.
      if (!existing.streaming) return base
      const rows = [...state.rows]
      rows[index] = {
        ...existing,
        text: channel === 'text' ? existing.text + event.text : existing.text,
        thinking: channel === 'thinking' ? existing.thinking + event.text : existing.thinking,
        local: false,
        seq: event.seq,
      }
      return { ...base, rows }
    }

    case 'message_end': {
      const parts = event.parts ?? []
      const text = joinParts(parts, 'text')
      const thinking = joinParts(parts, 'thinking')
      const evidence = mergeEvidence(state.pendingEvidence, evidenceFromParts(parts))
      const hasBody =
        text !== '' ||
        thinking !== '' ||
        evidence.length > 0 ||
        parts.some((part) => isType(part, 'image')) ||
        event.role === 'user'

      let rows: TranscriptRow[]
      if (!hasBody) {
        // A message that is nothing but tool parts renders as tool rows, so no empty
        // bubble is left behind.
        rows = state.rows
      } else {
        const id = messageRowId(event.message_id)
        const index = state.rows.findIndex((row) => row.kind === 'message' && row.id === id)
        const prior = index === -1 ? null : (state.rows[index] as MessageRowView)
        const row: MessageRowView = {
          kind: 'message',
          id,
          messageId: event.message_id,
          role: event.role,
          text,
          thinking,
          parts,
          evidence: mergeEvidence(prior?.evidence ?? [], evidence),
          streaming: false,
          local: false,
          seq: event.seq,
        }
        rows = [...state.rows]
        if (index === -1) {
          // Adopt the optimistic prompt row instead of showing the same message twice.
          const localIndex = rows.findIndex(
            (candidate) =>
              candidate.kind === 'message' &&
              candidate.local &&
              candidate.role === 'user' &&
              candidate.text.trim() === text.trim(),
          )
          if (localIndex === -1) rows.push(row)
          else rows[localIndex] = row
        } else {
          rows[index] = row
        }
      }
      return {
        ...base,
        rows: trimRows(foldMessageParts(rows, parts, event.ts, event.seq)),
        pendingEvidence: [],
      }
    }

    case 'tool_call':
      return {
        ...base,
        rows: trimRows(
          upsertToolRow(
            state.rows,
            event.call_id,
            { tool: event.tool, args: event.args ?? {}, status: 'running' },
            event.ts,
            event.seq,
          ),
        ),
      }

    case 'tool_result':
      return {
        ...base,
        rows: trimRows(
          upsertToolRow(
            state.rows,
            event.call_id,
            {
              status: event.ok ? 'ok' : 'failed',
              payload: event.payload ?? null,
              truncated: event.truncated ?? false,
              durationMs: event.duration_ms ?? null,
              endedAt: event.ts,
              evidence: extractEvidenceRefs(event.payload),
            },
            event.ts,
            event.seq,
          ),
        ),
      }

    case 'evidence_ref': {
      const ref: EvidenceRef = { id: event.evidence_id, page: null, docId: null }
      const rows = [...state.rows]
      for (let index = rows.length - 1; index >= 0; index -= 1) {
        const row = rows[index]
        if (row.kind !== 'message') continue
        rows[index] = { ...row, evidence: mergeEvidence(row.evidence, [ref]) }
        return { ...base, rows: trimRows(rows) }
      }
      return { ...base, pendingEvidence: mergeEvidence(state.pendingEvidence, [ref]) }
    }

    case 'notice':
      return {
        ...base,
        rows: trimRows([...state.rows, {
          kind: 'notice',
          id: `notice:${event.seq}`,
          level: event.level ?? 'info',
          text: event.message,
          seq: event.seq,
        }]),
      }

    case 'goal':
      return { ...base, goal: applyGoal(state.goal, event) }

    case 'queue_pending':
      return { ...base, steering: event.steering ?? [], followUp: event.follow_up ?? [] }

    case 'compaction':
      return {
        ...base,
        compaction: {
          status: event.status,
          reason: event.reason,
          tokensBefore: event.tokens_before ?? null,
          tokensAfter: event.tokens_after ?? null,
        },
      }

    case 'interrupt': {
      const index = state.interrupts.findIndex((item) => item.id === event.interrupt_id)
      const view: InterruptView = {
        id: event.interrupt_id,
        ui: event.ui,
        askedAt: event.ts,
        deadline: interruptDeadline(event.ui, event.ts),
        resolved: index === -1 ? null : state.interrupts[index].resolved,
      }
      if (index === -1) return { ...base, interrupts: [...state.interrupts, view] }
      const interrupts = [...state.interrupts]
      interrupts[index] = view
      return { ...base, interrupts }
    }

    case 'interrupt_resolved': {
      const index = state.interrupts.findIndex((item) => item.id === event.interrupt_id)
      if (index === -1) return base
      const interrupts = [...state.interrupts]
      interrupts[index] = {
        ...interrupts[index],
        resolved: {
          answer: event.answer ?? null,
          cancelled: event.cancelled ?? false,
          expired: event.expired ?? false,
        },
      }
      return { ...base, interrupts: trimResolved(interrupts) }
    }

    case 'subagent': {
      // The event is keyed to the parent tool call; the child's own transcript
      // never reaches this reducer, so the row only gains a phase line.
      if (!event.call_id) return base
      const subagent: SubagentProgressView = {
        runId: event.run_id,
        phase: event.phase,
        step: event.step ?? 0,
        tool: event.tool ?? '',
        detail: event.detail ?? '',
        elapsedMs: event.elapsed_ms ?? 0,
        answerChars: event.answer_chars ?? 0,
        preset: event.preset ?? null,
        scope: event.scope,
      }
      return {
        ...base,
        rows: trimRows(
          upsertToolRow(
            state.rows,
            event.call_id,
            { tool: 'subagent', subagent },
            event.ts,
            event.seq,
          ),
        ),
      }
    }

    case 'settled': {
      // A call that never reported back is finished as of now: its row stops counting
      // up instead of looking frozen mid-run.
      const rows = state.rows.map((row) =>
        row.kind === 'tool' && row.status === 'running'
          ? { ...row, status: 'unresolved' as const, endedAt: event.ts }
          : row,
      )
      return {
        ...base,
        rows,
        busy: false,
        steering: [],
        followUp: [],
        lastTurn: {
          turnId: event.turn_id,
          aborted: event.aborted ?? false,
          usage: event.usage ?? null,
        },
      }
    }

    case 'error': {
      const rows = event.call_id
        ? upsertToolRow(state.rows, event.call_id, { status: 'failed' }, event.ts, event.seq)
        : state.rows
      return {
        ...base,
        rows: trimRows([...rows, {
          kind: 'error',
          id: `error:${event.seq}`,
          code: event.code,
          text: event.message,
          callId: event.call_id ?? null,
          seq: event.seq,
        }]),
      }
    }

    default:
      // Every kind of the union has a branch above; a frame that reaches here is a
      // kind this build does not know, and it must not move the cursor.
      return state
  }
}

function applyResync(state: AgentStreamState, snapshot: AgentState): AgentStreamState {
  const lastSeq = snapshot.last_seq ?? 0
  // `seq` restarts when the relay restarts, so a cursor ahead of the server's log is
  // a different log: clear the transcript and replay the retained window from 0.
  const restarted = lastSeq < state.cursor
  const known = new Map(state.interrupts.map((item) => [item.id, item] as const))
  const fromState: InterruptView[] = (snapshot.pending_interrupts ?? []).map((item) => {
    const prior = known.get(item.interrupt_id)
    return {
      id: item.interrupt_id,
      ui: item.ui,
      askedAt: item.asked_at,
      deadline: interruptDeadline(item.ui, item.asked_at),
      // A question this client already closed stays closed: the snapshot is refreshed
      // lazily, and re-offering an answered question would answer it twice.
      resolved: prior?.resolved ?? null,
    }
  })
  const carried = state.interrupts.filter(
    (item) => !fromState.some((candidate) => candidate.id === item.id),
  )
  const goal = snapshot.goal
    ? {
        snapshot: snapshot.goal,
        action: 'update' as const,
        summary: null,
        verification: null,
        risks: null,
        unmet: null,
        reason: null,
      }
    : restarted
      ? null
      : state.goal

  return {
    rows: restarted ? [] : state.rows,
    // The cursor keeps its own value so the subscription still replays what was
    // missed while disconnected; only a restart rewinds it.
    cursor: restarted ? 0 : state.cursor,
    busy: snapshot.busy ?? false,
    goal,
    steering: snapshot.steering ?? [],
    followUp: snapshot.follow_up ?? [],
    interrupts: trimResolved([...carried, ...fromState]),
    compaction: restarted ? null : state.compaction,
    lastTurn: restarted ? null : state.lastTurn,
    pendingEvidence: restarted ? [] : state.pendingEvidence,
  }
}

export function agentStreamReducer(
  state: AgentStreamState,
  action: AgentStreamAction,
): AgentStreamState {
  switch (action.type) {
    case 'event':
      return applyEvent(state, action.event)
    case 'resync':
      return applyResync(state, action.state)
    case 'local-prompt':
      return {
        ...state,
        rows: trimRows([...state.rows, {
          kind: 'message',
          id: action.id,
          messageId: action.id,
          role: 'user',
          text: action.text,
          thinking: '',
          parts: action.images?.length ? action.images : null,
          evidence: [],
          streaming: false,
          local: true,
          seq: state.cursor,
        }]),
        busy: true,
      }
    case 'local-error':
      return {
        ...state,
        rows: trimRows([...state.rows, {
          kind: 'error',
          id: action.id,
          code: 'client',
          text: action.text,
          callId: null,
          seq: state.cursor,
        }]),
      }
    case 'answer-interrupt': {
      const index = state.interrupts.findIndex((item) => item.id === action.id)
      if (index === -1) return state
      const interrupts = [...state.interrupts]
      interrupts[index] = { ...interrupts[index], resolved: action.resolution }
      return { ...state, interrupts: trimResolved(interrupts) }
    }
    case 'reset':
      return createAgentStreamState()
    default:
      return state
  }
}

/** Questions the dialog must show: an unanswered card, newest first kept in order. */
export function openInterrupts(state: AgentStreamState): InterruptView[] {
  return state.interrupts.filter((item) => item.resolved === null)
}

// ── Module-level transcript cache ───────────────────

/**
 * The transcript outlives the route: clicking an evidence chip opens a document tab,
 * which replaces the whole route tree, and a chat that forgets itself on every jump
 * is not usable. The reconnect cursor is cached with it, so remounting resumes from
 * the same `after=<seq>` instead of replaying the ring from the start.
 */
let cached: AgentStreamState | null = null
let localRowSeq = 0

// ── Hook ────────────────────────────────────────────

export type EngineStatus = AgentState['engine'] | 'unknown'
export type StreamStatus = AgentStreamStatus | 'offline'

export interface UseAgentStreamResult {
  state: AgentStreamState
  engine: EngineStatus
  stream: StreamStatus
  session: {
    id: string | null
    title: string | null
    model: string | null
    thinkingLevel: string | null
  }
  counts: { reviewPending: number | null; queueActive: number | null; queueBacklog: number | null }
  lastError: string | null
  sendPrompt: (text: string) => Promise<void>
  sendSteer: (text: string) => Promise<void>
  sendFollowUp: (text: string) => Promise<void>
  abortTurn: () => Promise<void>
  answerInterrupt: (
    id: string,
    answer: string | boolean | null,
    cancelled?: boolean,
  ) => Promise<void>
  /** Called by the card when its own `timeout_ms` deadline passes (§6). */
  expireInterrupt: (id: string) => void
  /** Re-read `/state` and re-subscribe: the offline card and the status chip. */
  reconnect: () => void
}

export function useAgentStream(): UseAgentStreamResult {
  const [state, dispatch] = useReducer(agentStreamReducer, null, () => cached ?? createAgentStreamState())
  const [engine, setEngine] = useState<EngineStatus>('unknown')
  const [stream, setStream] = useState<StreamStatus>('connecting')
  const [snapshot, setSnapshot] = useState<AgentState | null>(null)
  const [lastError, setLastError] = useState<string | null>(null)
  const [attempt, setAttempt] = useState(0)

  /** The cursor the next subscription replays from, kept outside React so a
   *  reconnect after a resync uses the value the resync settled on. */
  const cursorRef = useRef(state.cursor)

  useEffect(() => {
    cached = state
  }, [state])

  useEffect(() => {
    let cancelled = false
    let subscription: { close: () => void } | null = null

    const open = async (): Promise<void> => {
      let next: AgentState
      try {
        next = await getAgentState()
      } catch (error) {
        if (cancelled) return
        // No answer at all means the backend, or the route, is not there. §15.2
        // answers 200 with `engine:"offline"` when only the relay is down.
        setEngine('offline')
        setStream('offline')
        setSnapshot(null)
        setLastError(error instanceof Error ? error.message : String(error))
        return
      }
      if (cancelled) return
      setSnapshot(next)
      setEngine(next.engine)
      setLastError(null)
      dispatch({ type: 'resync', state: next })
      if ((next.last_seq ?? 0) < cursorRef.current) cursorRef.current = 0
      if (next.engine === 'offline' || next.engine === 'failed') {
        setStream('offline')
        return
      }
      setStream('connecting')
      subscription = subscribeAgentEvents(cursorRef.current, {
        onEvent: (event) => {
          if (cancelled) return
          cursorRef.current = Math.max(cursorRef.current, event.seq)
          dispatch({ type: 'event', event })
        },
        onStatus: (status) => {
          if (!cancelled) setStream(status)
        },
      })
    }

    void open()
    return () => {
      cancelled = true
      subscription?.close()
      subscription = null
    }
  }, [attempt])

  /** Post one session action; a rejected action is reported as a transcript row. */
  const run = useCallback(
    async (action: SessionAction, failure: string): Promise<boolean> => {
      try {
        await postAgentAction(action)
        setLastError(null)
        return true
      } catch (error) {
        const detail = error instanceof Error ? error.message : String(error)
        logger.warn('[agent] session action failed', detail)
        dispatch({
          type: 'local-error',
          text: `${failure}: ${detail}`,
          id: `client-error:${Date.now()}`,
        })
        return false
      }
    },
    [],
  )

  const sendPrompt = useCallback(
    async (text: string, images: ImagePart[] = []): Promise<void> => {
      const trimmed = text.trim()
      if (!trimmed && images.length === 0) return
      localRowSeq += 1
      dispatch({
        type: 'local-prompt',
        text: trimmed,
        images,
        id: `user:local:${localRowSeq}`,
      })
      await run(
        {
          type: 'prompt',
          text: trimmed,
          ...(images.length > 0 ? { images } : {}),
        },
        'could not send the prompt',
      )
    },
    [run],
  )

  const sendSteer = useCallback(
    async (text: string): Promise<void> => {
      const trimmed = text.trim()
      if (trimmed) await run({ type: 'steer', text: trimmed }, 'could not steer the turn')
    },
    [run],
  )

  const sendFollowUp = useCallback(
    async (text: string): Promise<void> => {
      const trimmed = text.trim()
      if (trimmed) await run({ type: 'follow_up', text: trimmed }, 'could not queue the follow-up')
    },
    [run],
  )

  const abortTurn = useCallback(async (): Promise<void> => {
    await run({ type: 'abort' }, 'could not abort the turn')
  }, [run])

  const answerInterrupt = useCallback(
    async (id: string, answer: string | boolean | null, cancelled = false): Promise<void> => {
      dispatch({ type: 'answer-interrupt', id, resolution: { answer, cancelled, expired: false } })
      await run(
        { type: 'interrupt_response', interrupt_id: id, answer, cancelled },
        'could not answer the question',
      )
    },
    [run],
  )

  const expireInterrupt = useCallback((id: string): void => {
    // The engine answers its own deadline silently, so no event closes this card.
    dispatch({
      type: 'answer-interrupt',
      id,
      resolution: { answer: null, cancelled: false, expired: true },
    })
  }, [])

  const reconnect = useCallback((): void => setAttempt((value) => value + 1), [])

  const session = useMemo(
    () => ({
      id: snapshot?.session_id ?? null,
      title: snapshot?.title ?? null,
      model: snapshot?.model ?? null,
      thinkingLevel: snapshot?.thinking_level ?? null,
    }),
    [snapshot],
  )
  const counts = useMemo(
    () => ({
      reviewPending: snapshot?.review_pending ?? null,
      queueActive: snapshot?.queue_active ?? null,
      queueBacklog: snapshot?.queue_backlog ?? null,
    }),
    [snapshot],
  )

  return {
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
  }
}
