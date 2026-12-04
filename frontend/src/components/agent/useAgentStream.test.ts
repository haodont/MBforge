/**
 * useAgentStream.ts — `agentStreamReducer` (covered function at top).
 *
 * Protects the transcript ordering rules of plan §4 that no server can enforce for
 * us: the accumulated `delta` is a preview the settled `message_end` body replaces,
 * a `tool_result` joins its `tool_call` by `call_id`, an interrupt closes on
 * resolution *and* on the client's own expiry, and a cursor the server cannot match
 * rewinds the transcript instead of stitching two different logs together.
 */

import { describe, expect, it } from 'vitest'

import {
  agentStreamReducer,
  createAgentStreamState,
  openInterrupts,
  type AgentStreamState,
  type MessageRowView,
  type ToolRowView,
  type TranscriptRow,
} from './useAgentStream'
import type {
  AgentEvent,
  DeltaEvent,
  InterruptEvent,
  InterruptResolvedEvent,
  MessageEndEvent,
  SettledEvent,
  SubagentEvent,
  ToolCallEvent,
  ToolResultEvent,
} from '@/api/http/agent'

const TS = '2026-11-23T09:14:02.000Z'

/** The 32-char hex form `foundation/ids.stable_id` mints. */
const EVIDENCE_A = 'e7ab1c2d3e4f5061728394a5b6c7d8e9'
const EVIDENCE_B = '0f1e2d3c4b5a69788796a5b4c3d2e1f0'

function delta(seq: number, text: string, channel: 'text' | 'thinking' = 'text'): DeltaEvent {
  return { seq, ts: TS, kind: 'delta', message_id: 'm-9', channel, text }
}

function messageEnd(seq: number, event: Partial<MessageEndEvent> = {}): MessageEndEvent {
  return {
    seq,
    ts: TS,
    kind: 'message_end',
    message_id: 'm-9',
    role: 'assistant',
    parts: [],
    ...event,
  }
}

function toolCall(seq: number, callId: string, tool: string): ToolCallEvent {
  return { seq, ts: TS, kind: 'tool_call', call_id: callId, tool, args: { doc_id: '31fc28463eaa' } }
}

function subagent(
  seq: number,
  callId: string,
  phase: SubagentEvent['phase'],
  step: number,
  tool = '',
): SubagentEvent {
  return {
    seq,
    ts: TS,
    kind: 'subagent',
    run_id: `sub-${callId}`,
    call_id: callId,
    preset: 'repo-investigator',
    scope: 'repo',
    phase,
    step,
    tool,
    detail: '',
    elapsed_ms: 1200,
    answer_chars: 0,
  }
}

function toolResult(seq: number, callId: string, payload: Record<string, unknown>): ToolResultEvent {
  return { seq, ts: TS, kind: 'tool_result', call_id: callId, ok: true, payload, truncated: false, duration_ms: 1430 }
}

function feed(state: AgentStreamState, events: AgentEvent[]): AgentStreamState {
  return events.reduce((current, event) => agentStreamReducer(current, { type: 'event', event }), state)
}

const rowsOfKind = (state: AgentStreamState, kind: TranscriptRow['kind']): TranscriptRow[] =>
  state.rows.filter((row) => row.kind === kind)

const messageOf = (state: AgentStreamState): MessageRowView =>
  rowsOfKind(state, 'message')[0] as MessageRowView
const toolOf = (state: AgentStreamState): ToolRowView =>
  rowsOfKind(state, 'tool')[0] as ToolRowView

describe('agentStreamReducer', () => {
  it('keeps subagent phases on the parent tool row instead of adding rows', () => {
    const state = feed(createAgentStreamState(), [
      toolCall(1, 'call-sub', 'subagent'),
      subagent(2, 'call-sub', 'tool', 2, 'grep'),
      toolResult(3, 'call-sub', { answer: 'found it', error: null }),
    ])

    expect(state.rows).toHaveLength(1)
    const row = toolOf(state)
    expect(row.subagent?.step).toBe(2)
    expect(row.subagent?.tool).toBe('grep')
    expect(row.status).toBe('ok')
  })

  it('replaces the accumulated delta draft with the authoritative message_end body', () => {
    const streaming = feed(createAgentStreamState(), [
      delta(1, '我先'),
      delta(2, '读一下表 4'),
      delta(3, '', 'thinking'),
    ])
    // The typewriter row exists and carries exactly the joined preview.
    expect(streaming.rows).toHaveLength(1)
    expect(messageOf(streaming)).toMatchObject({
      role: 'assistant',
      text: '我先读一下表 4',
      streaming: true,
      parts: null,
    })
    expect(streaming.cursor).toBe(3)

    const settled = agentStreamReducer(streaming, {
      type: 'event',
      event: messageEnd(4, {
        parts: [
          { type: 'thinking', text: '需要先看表 4 的 IC50 列' },
          { type: 'text', text: '表 4 列出 12 个化合物的 IC50。' },
          { type: 'evidence_ref', evidence_id: EVIDENCE_A },
        ],
      }),
    })

    // One row still, its body replaced wholesale — the preview is gone, not appended.
    expect(settled.rows).toHaveLength(1)
    expect(messageOf(settled)).toMatchObject({
      text: '表 4 列出 12 个化合物的 IC50。',
      thinking: '需要先看表 4 的 IC50 列',
      streaming: false,
      local: false,
    })
    expect(messageOf(settled).parts).toHaveLength(3)
    expect(messageOf(settled).evidence.map((ref) => ref.id)).toEqual([EVIDENCE_A])

    // A delta that arrives after the body (replayed tail) must not reopen it.
    const after = agentStreamReducer(settled, { type: 'event', event: delta(5, 'late') })
    expect(messageOf(after).text).toBe('表 4 列出 12 个化合物的 IC50。')
    expect(messageOf(after).streaming).toBe(false)
  })

  it('joins a tool_result to its tool_call row by call_id and cites its payload ids', () => {
    const state = feed(createAgentStreamState(), [
      toolCall(1, 't-7', 'query_activities'),
      toolResult(2, 't-7', {
        doc_id: '31fc28463eaa4b0c9d8e7f6a5b4c3d2e',
        table: '…',
        evidence_ids: [EVIDENCE_A],
        items: [{ mol_id: 'mol-1', structure_evidence_id: EVIDENCE_B, structure_page: 12 }],
      }),
    ])

    expect(rowsOfKind(state, 'tool')).toHaveLength(1)
    expect(toolOf(state)).toMatchObject({
      tool: 'query_activities',
      status: 'ok',
      durationMs: 1430,
      truncated: false,
    })
    expect(toolOf(state).evidence.map((ref) => ref.id)).toEqual([EVIDENCE_A, EVIDENCE_B])
    expect(toolOf(state).evidence[1]).toMatchObject({ page: 12 })
  })

  it('keeps a tool call running until its result or the turn settles', () => {
    const running = agentStreamReducer(createAgentStreamState(), {
      type: 'event',
      event: toolCall(1, 't-8', 'inspect_visual'),
    })
    expect(toolOf(running).status).toBe('running')
    expect(toolOf(running).endedAt).toBeNull()

    const settled: SettledEvent = {
      seq: 2,
      ts: TS,
      kind: 'settled',
      turn_id: 'turn-5',
      aborted: false,
      usage: {
        input_tokens: 1200,
        output_tokens: 240,
        total_tokens: 1440,
        context_tokens: 4100,
        context_window: 128000,
        duration_ms: 2400,
      },
    }
    const after = agentStreamReducer(running, { type: 'event', event: settled })
    // No result ever arrived: the row says so instead of pretending to still run.
    expect(toolOf(after).status).toBe('unresolved')
    expect(after.busy).toBe(false)
    expect(after.lastTurn).toEqual({
      turnId: 'turn-5',
      aborted: false,
      usage: {
        input_tokens: 1200,
        output_tokens: 240,
        total_tokens: 1440,
        context_tokens: 4100,
        context_window: 128000,
        duration_ms: 2400,
      },
    })
  })

  it('opens an interrupt and closes it on resolution, expiry and dismissal alike', () => {
    const ask: InterruptEvent = {
      seq: 1,
      ts: TS,
      kind: 'interrupt',
      interrupt_id: 'i-3',
      ui: { method: 'confirm', title: '用表 3 的对照吗', timeout_ms: 30_000 },
    }
    const opened = agentStreamReducer(createAgentStreamState(), { type: 'event', event: ask })
    expect(openInterrupts(opened).map((item) => item.id)).toEqual(['i-3'])
    // `timeout_ms` becomes a client-side deadline, because the engine answers it alone.
    expect(opened.interrupts[0].deadline).toBe(Date.parse(TS) + 30_000)

    const resolved = agentStreamReducer(opened, {
      type: 'event',
      event: {
        seq: 2,
        ts: TS,
        kind: 'interrupt_resolved',
        interrupt_id: 'i-3',
        answer: true,
        cancelled: false,
        expired: false,
      } satisfies InterruptResolvedEvent,
    })
    expect(openInterrupts(resolved)).toHaveLength(0)
    expect(resolved.interrupts[0]?.resolved).toEqual({ answer: true, cancelled: false, expired: false })

    // The client's own timer path, used when no resolution event comes.
    const expiredState = agentStreamReducer(opened, {
      type: 'answer-interrupt',
      id: 'i-3',
      resolution: { answer: null, cancelled: false, expired: true },
    })
    expect(openInterrupts(expiredState)).toHaveLength(0)
    expect(expiredState.interrupts[0]?.resolved).toMatchObject({ expired: true })
  })

  it('rewinds the transcript only when the server cursor is behind ours', () => {
    const built = feed(createAgentStreamState(), [
      delta(7, '半句话'),
      toolCall(8, 't-9', 'read_patent'),
    ])
    expect(built.cursor).toBe(8)

    // Same log, caught up: rows survive, and the snapshot fills the side cards.
    const refreshed = agentStreamReducer(built, {
      type: 'resync',
      state: {
        engine: 'ready',
        busy: true,
        last_seq: 8,
        goal: { id: 'g-2', title: '对齐表 4 化合物' },
        steering: ['先看表 4'],
        follow_up: ['再导出 SAR 表'],
        pending_interrupts: [{
          interrupt_id: 'i-4',
          asked_at: TS,
          ui: { method: 'select', title: '用哪一组对照', options: ['表 3 IC50', '表 4 IC50'] },
        }],
      },
    })
    expect(refreshed.rows).toHaveLength(built.rows.length)
    expect(refreshed.cursor).toBe(8)
    expect(refreshed.goal?.snapshot.title).toBe('对齐表 4 化合物')
    expect(refreshed.steering).toEqual(['先看表 4'])
    expect(refreshed.followUp).toEqual(['再导出 SAR 表'])
    expect(openInterrupts(refreshed).map((item) => item.id)).toEqual(['i-4'])

    // Relay restarted: its seq starts over, so this cursor belongs to another log.
    const restarted = agentStreamReducer(refreshed, {
      type: 'resync',
      state: { engine: 'ready', last_seq: 1, pending_interrupts: [] },
    })
    expect(restarted.rows).toHaveLength(0)
    expect(restarted.cursor).toBe(0)
    expect(restarted.goal).toBeNull()
  })

  it('applies each remaining kind to its own surface without touching the others', () => {
    const state = feed(createAgentStreamState(), [
      { seq: 1, ts: TS, kind: 'notice', message: 'RapidOCR 不可用，改用文本层', level: 'warning' },
      { seq: 2, ts: TS, kind: 'queue_pending', steering: ['先看表 4'], follow_up: ['再导出 SAR 表'] },
      { seq: 3, ts: TS, kind: 'compaction', status: 'done', reason: 'threshold', tokens_before: 150000, tokens_after: 32000 },
      { seq: 4, ts: TS, kind: 'error', code: 'stream_error', message: 'provider stream ended', call_id: null },
      { seq: 5, ts: TS, kind: 'goal', action: 'progress', goal_id: 'g-2', requirements: [
        { id: 'r-1', text: '读出表 4', status: 'done' },
      ] },
      { seq: 6, ts: TS, kind: 'evidence_ref', evidence_id: EVIDENCE_A },
      // A replayed frame at or below the cursor changes nothing.
      { seq: 3, ts: TS, kind: 'queue_pending', steering: [], follow_up: [] },
    ])

    expect(rowsOfKind(state, 'notice')).toHaveLength(1)
    expect(rowsOfKind(state, 'error')).toHaveLength(1)
    expect(state.steering).toEqual(['先看表 4'])
    expect(state.compaction).toEqual({ status: 'done', reason: 'threshold', tokensBefore: 150000, tokensAfter: 32000 })
    expect(state.goal?.snapshot.requirements).toEqual([{ id: 'r-1', text: '读出表 4', status: 'done', evidence: undefined, note: undefined }])
    // The citation had no message row to join, so it waits for the next one.
    expect(state.pendingEvidence.map((ref) => ref.id)).toEqual([EVIDENCE_A])
    const drafted = agentStreamReducer(state, { type: 'event', event: delta(7, '好') })
    expect(messageOf(drafted).evidence.map((ref) => ref.id)).toEqual([EVIDENCE_A])
    expect(drafted.pendingEvidence).toEqual([])
  })

  it('adopts the optimistic prompt row when the engine echoes the same message', () => {
    const asked = agentStreamReducer(createAgentStreamState(), {
      type: 'local-prompt',
      text: '表 4 的化合物有哪些活性？',
      id: 'user:local:1',
    })
    expect(asked.busy).toBe(true)
    expect(rowsOfKind(asked, 'message')).toHaveLength(1)

    const echoed = agentStreamReducer(asked, {
      type: 'event',
      event: messageEnd(1, {
        message_id: 'm-1',
        role: 'user',
        parts: [{ type: 'text', text: '表 4 的化合物有哪些活性？' }],
      }),
    })
    expect(rowsOfKind(echoed, 'message')).toHaveLength(1)
    expect(messageOf(echoed)).toMatchObject({ messageId: 'm-1', role: 'user', local: false })
  })
})
