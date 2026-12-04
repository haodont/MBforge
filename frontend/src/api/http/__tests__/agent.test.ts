/**
 * agent.ts — `postAgentAction` + `subscribeAgentEvents` (covered functions at top).
 *
 * Protects the client half of plan §15.2: the five session actions are the only POSTs
 * the chat may issue and each one lands on the route that shares its `type`; the event
 * stream is an `EventSource` replayed from the `after=<seq>` cursor, and a frame whose
 * kind or cursor is not in the contract is dropped rather than rendered.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../_utils', () => ({
  apiUrl: (path: string) => path,
  httpGet: vi.fn(),
  httpPost: vi.fn(),
  invokeWithError: (fn: () => Promise<unknown>) => fn(),
}))

import { httpGet, httpPost } from '../_utils'
import {
  getAgentState,
  parseAgentEvent,
  postAgentAction,
  subscribeAgentEvents,
  type AgentEvent,
} from '../agent'

const mockHttpPost = vi.mocked(httpPost)
const mockHttpGet = vi.mocked(httpGet)

const TS = '2026-11-23T09:14:02.000Z'

/** Stands in for the browser's EventSource: records listeners, emits named frames. */
class FakeEventSource {
  static readonly CONNECTING = 0
  static readonly OPEN = 1
  static readonly CLOSED = 2

  static instances: FakeEventSource[] = []

  listeners = new Map<string, ((event: unknown) => void)[]>()
  onmessage: ((event: { data: string }) => void) | null = null
  onopen: (() => void) | null = null
  onerror: ((event: unknown) => void) | null = null
  readyState = FakeEventSource.OPEN
  closed = false

  constructor(readonly url: string) {
    FakeEventSource.instances.push(this)
  }

  addEventListener(type: string, handler: (event: unknown) => void): void {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), handler])
  }

  close(): void {
    this.closed = true
    this.readyState = FakeEventSource.CLOSED
  }

  emit(type: string, data: unknown): void {
    const payload = typeof data === 'string' ? data : JSON.stringify(data)
    for (const handler of this.listeners.get(type) ?? []) handler({ data: payload })
  }
}

const frame = (event: Partial<AgentEvent> & { kind: AgentEvent['kind'] }): Record<string, unknown> => ({
  seq: 1,
  ts: TS,
  ...event,
})

describe('postAgentAction', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    FakeEventSource.instances = []
  })

  it('posts every session action to the route named by its type', async () => {
    mockHttpPost.mockResolvedValue({ success: true })

    await postAgentAction({ type: 'prompt', text: '表 4 的活性' })
    await postAgentAction({
      type: 'prompt',
      text: '',
      images: [{ type: 'image', mime_type: 'image/png', data_base64: 'iVBORw0KGgo=' }],
    })
    await postAgentAction({ type: 'steer', text: '先看 IC50' })
    await postAgentAction({ type: 'follow_up', text: '再导出 SAR 表' })
    await postAgentAction({ type: 'interrupt_response', interrupt_id: 'i-3', answer: true })
    await postAgentAction({ type: 'abort' })

    expect(mockHttpPost.mock.calls.map(([path, body]) => [path, body])).toEqual([
      ['/api/v1/agent/prompt', { type: 'prompt', text: '表 4 的活性' }],
      ['/api/v1/agent/prompt', {
        type: 'prompt',
        text: '',
        images: [{ type: 'image', mime_type: 'image/png', data_base64: 'iVBORw0KGgo=' }],
      }],
      ['/api/v1/agent/steer', { type: 'steer', text: '先看 IC50' }],
      ['/api/v1/agent/follow_up', { type: 'follow_up', text: '再导出 SAR 表' }],
      ['/api/v1/agent/interrupt_response', {
        type: 'interrupt_response',
        interrupt_id: 'i-3',
        answer: true,
        cancelled: false,
      }],
      ['/api/v1/agent/abort', { type: 'abort' }],
    ])
    // Nothing here is a capability invoke: the library write gate stays the CLI's.
    for (const [path] of mockHttpPost.mock.calls) expect(path).toMatch(/^\/api\/v1\/agent\//)
  })

  it('reads the state snapshot the resync check runs on', async () => {
    mockHttpGet.mockResolvedValue({ engine: 'offline', last_seq: 0 })
    await expect(getAgentState()).resolves.toMatchObject({ engine: 'offline' })
    expect(mockHttpGet).toHaveBeenCalledWith('/api/v1/agent/state')
  })
})

describe('subscribeAgentEvents', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    FakeEventSource.instances = []
    vi.stubGlobal('EventSource', FakeEventSource)
  })

  it('replays from the cursor and delivers only contract frames', () => {
    const events: AgentEvent[] = []
    const statuses: string[] = []
    const subscription = subscribeAgentEvents(
      42,
      {
        onEvent: (event) => events.push(event),
        onStatus: (status) => statuses.push(status),
      },
    )
    const source = FakeEventSource.instances[0]
    expect(source.url).toBe('/api/v1/agent/events?after=42')

    // The backend names each SSE event by its kind, so a per-kind listener is required.
    source.emit('delta', frame({ kind: 'delta', message_id: 'm-9', channel: 'text', text: '我先读一下' }))
    expect(events).toHaveLength(1)
    expect(events[0]).toMatchObject({ kind: 'delta', seq: 1 })

    // An unknown kind or a frame without a cursor is relay drift, not a row to draw.
    source.emit('delta', { seq: 2, ts: TS, kind: 'typing_indicator' })
    source.emit('delta', { ts: TS, kind: 'delta', message_id: 'm-9', text: 'no seq' })
    source.emit('delta', 'not json')
    expect(events).toHaveLength(1)

    source.onmessage?.({ data: JSON.stringify(frame({ kind: 'settled', turn_id: 'turn-5' })) })
    expect(events[1]).toMatchObject({ kind: 'settled' })

    subscription.close()
    expect(source.closed).toBe(true)
    expect(statuses).toContain('offline')
  })

  it('reports transport state without swallowing a backend error frame', () => {
    const events: AgentEvent[] = []
    const statuses: string[] = []
    subscribeAgentEvents(0, {
      onEvent: (event) => events.push(event),
      onStatus: (status) => statuses.push(status),
    })
    const source = FakeEventSource.instances[0]

    source.onopen?.()
    expect(statuses).toEqual(['live'])

    // `event: error` from the server carries data; a socket failure is a bare event.
    source.emit('error', frame({ kind: 'error', code: 'stream_error', message: 'provider ended' }))
    expect(events).toHaveLength(1)
    source.onerror?.({})
    expect(statuses[statuses.length - 1]).toBe('reconnecting')
  })

  it('classifies a frame by the union it belongs to', () => {
    expect(parseAgentEvent(frame({ kind: 'notice', message: '模型不可用' }))?.kind).toBe('notice')
    expect(parseAgentEvent({ seq: 1, ts: TS, kind: 'unknown_kind' })).toBeNull()
    expect(parseAgentEvent(null)).toBeNull()
    expect(parseAgentEvent('text')).toBeNull()
  })
})
