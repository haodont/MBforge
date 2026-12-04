/**
 * Covers `AgentPage` (./AgentPage.tsx) mounted inside the app's providers: the route
 * element paints the resync snapshot, a live transcript driven through stubbed fetch +
 * EventSource frames, the tool row joined by call_id, the goal card, the offline panel,
 * and the composer prompt POST. The pure reducer and client are covered by
 * useAgentStream.test.ts and api/http/__tests__/agent.test.ts; this file protects the
 * wiring those cannot see — a missing provider or a dead mount would paint a blank frame.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ReactNode } from 'react'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClientProvider } from '@tanstack/react-query'

import { createQueryClient } from '@/api/query/client'
import { AppProvider } from '@/context/AppContext'
import AgentPage from './AgentPage'

vi.mock('react-i18next', () => ({
  initReactI18next: { type: '3rdParty', init: () => {} },
  I18nextProvider: ({ children }: { children: ReactNode }) => <>{children}</>,
  useTranslation: () => ({
    t: (key: string, options?: Record<string, unknown>) => {
      if (key === 'agent.turns.contextValue') {
        return `${String(options?.used)} / ${String(options?.total)}`
      }
      if (key === 'agent.turns.tpsValue') return `${String(options?.value)} tok/s`
      return key
    },
    i18n: { language: 'en' },
  }),
}))

/** Stands in for the browser EventSource (see agent.test.ts): records listeners, emits frames. */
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
    for (const handler of this.listeners.get(type) ?? []) handler({ data: JSON.stringify(data) })
  }
}

const TS = '2026-11-23T09:14:02.000Z'
const json = (payload: unknown) => new Response(JSON.stringify(payload), { status: 200 })
const originalFetch = globalThis.fetch
const fetchMock = vi.fn<typeof globalThis.fetch>()

const urlOf = (input: RequestInfo | URL): string =>
  typeof input === 'string' ? input : input instanceof URL ? input.href : input.url

const routeState = (state: Record<string, unknown>) =>
  fetchMock.mockImplementation((input) =>
    Promise.resolve(urlOf(input) === '/api/v1/agent/state' ? json(state) : json({ success: true })),
  )

const renderPage = () =>
  render(
    <MemoryRouter>
      <QueryClientProvider client={createQueryClient()}>
        <AppProvider>
          <AgentPage />
        </AppProvider>
      </QueryClientProvider>
    </MemoryRouter>,
  )

describe('AgentPage', () => {
  beforeEach(() => {
    fetchMock.mockReset()
    globalThis.fetch = fetchMock
    FakeEventSource.instances = []
    vi.stubGlobal('EventSource', FakeEventSource)
  })
  afterEach(() => {
    globalThis.fetch = originalFetch
    vi.unstubAllGlobals()
  })

  it('paints the live transcript from contract events and posts the composer prompt', async () => {
    routeState({
      engine: 'ready', busy: true, title: 'SAR session', model: 'qwen-max',
      session_id: 's-1', last_seq: 0,
    })
    renderPage()

    // Snapshot paints the header before any stream frame arrives.
    expect(await screen.findByText('SAR session · qwen-max')).toBeInTheDocument()
    expect(screen.getByText('agent.busy')).toBeInTheDocument()
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1))
    const source = FakeEventSource.instances[0]
    expect(source.url).toBe('/api/v1/agent/events?after=0')

    act(() => {
      source.onopen?.()
      source.emit('delta', { seq: 1, ts: TS, kind: 'delta', message_id: 'm-1', channel: 'text', text: 'Draft partial' })
      source.emit('message_end', { seq: 2, ts: TS, kind: 'message_end', message_id: 'm-1', role: 'assistant', parts: [{ type: 'text', text: 'Final authoritative summary' }] })
      source.emit('tool_call', { seq: 3, ts: TS, kind: 'tool_call', call_id: 't-1', tool: 'library_search', args: { query: 'IC50' } })
      source.emit('tool_result', { seq: 4, ts: TS, kind: 'tool_result', call_id: 't-1', ok: true, duration_ms: 120, payload: { data: { matches: [{ doc_id: 'a3f5c7d9e1b24680a3f5c7d9e1b24680', structure_evidence_id: 'e7ab3f9c1d2b4a5f60718293a4b5c6d7', structure_page: 7 }] } } })
      source.emit('goal', { seq: 5, ts: TS, kind: 'goal', action: 'begin', goal_id: 'g-1', goal: { id: 'g-1', title: 'Rebuild table 4 SAR', requirements: [{ id: 'r1', text: 'Read table 4', status: 'doing' }] } })
      source.emit('settled', {
        seq: 6, ts: TS, kind: 'settled', turn_id: 'turn-1',
        usage: { output_tokens: 240, context_tokens: 4100, context_window: 128000, duration_ms: 2400 },
      })
    })

    // `message_end` owns the body: the accumulated typewriter draft is gone.
    expect(screen.getByText('Final authoritative summary')).toBeInTheDocument()
    expect(screen.queryByText('Draft partial')).toBeNull()
    // Tool row joined by call_id; the chip's page hint comes from the payload.
    expect(screen.getByText('library_search')).toBeInTheDocument()
    expect(screen.getByText('agent.tool.ok')).toBeInTheDocument()
    expect(screen.getByText('p.7')).toBeInTheDocument()
    // The goal card is live, not dead markup.
    expect(screen.getByText('Rebuild table 4 SAR')).toBeInTheDocument()
    expect(screen.getByText('Read table 4')).toBeInTheDocument()
    // `settled` closes the turn: busy badge gone, stream chip says live.
    expect(screen.queryByText('agent.busy')).toBeNull()
    expect(screen.getByText('agent.stream.live')).toBeInTheDocument()
    // Internal turn ids and zero counters never reach the turn panel.
    expect(screen.queryByText('turn-1')).toBeNull()
    expect(screen.queryByText('agent.turns.steering')).toBeNull()
    expect(screen.getByText('agent.turns.context')).toBeInTheDocument()
    expect(screen.getByText('4.1K / 128K')).toBeInTheDocument()
    expect(screen.getByText('agent.turns.tps')).toBeInTheDocument()
    expect(screen.getByText('100.0 tok/s')).toBeInTheDocument()

    // An aborted turn without a usage report hides the stats instead of
    // rendering dashes, and its turn id stays internal.
    act(() => {
      source.emit('settled', {
        seq: 7, ts: TS, kind: 'settled', turn_id: 'turn-2', aborted: true, usage: null,
      })
    })
    expect(screen.queryByText('agent.turns.context')).toBeNull()
    expect(screen.queryByText('agent.turns.tps')).toBeNull()
    expect(screen.queryByText('turn-2')).toBeNull()

    // Composer: the send button POSTs the prompt action to /api/v1/agent/prompt.
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'export the SAR table' } })
    fireEvent.click(screen.getByRole('button', { name: 'agent.composer.send' }))
    expect(await screen.findByText('export the SAR table')).toBeInTheDocument()
    const post = await waitFor(() => {
      const call = fetchMock.mock.calls.find(([input]) => urlOf(input) === '/api/v1/agent/prompt')
      if (!call) throw new Error('no prompt POST yet')
      return call
    })
    expect(post[1]?.method).toBe('POST')
    const body = post[1]?.body
    const sent: unknown = typeof body === 'string' ? JSON.parse(body) : null
    expect(sent).toEqual({ type: 'prompt', text: 'export the SAR table' })
  })

  it('attaches an image and posts it with the prompt', async () => {
    routeState({
      engine: 'ready', busy: false, title: 'Vision', model: 'vision-model',
      session_id: 's-3', last_seq: 0,
    })
    const { container } = renderPage()
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1))

    const fileInput = container.querySelector<HTMLInputElement>('input[type="file"]')
    if (!fileInput) throw new Error('file input is missing')
    const image = new File([new Uint8Array([137, 80, 78, 71, 13, 10, 26, 10])], 'shot.png', {
      type: 'image/png',
    })
    fireEvent.change(fileInput, { target: { files: [image] } })
    await waitFor(() =>
      expect(container.querySelector('.agent-composer__attachment img')).not.toBeNull(),
    )

    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'what is this?' } })
    fireEvent.click(screen.getByRole('button', { name: 'agent.composer.send' }))

    const post = await waitFor(() => {
      const call = fetchMock.mock.calls.find(([input]) => urlOf(input) === '/api/v1/agent/prompt')
      if (!call) throw new Error('no prompt POST yet')
      return call
    })
    const body = post[1]?.body
    const sent = typeof body === 'string'
      ? (JSON.parse(body) as { images?: { data_base64?: string }[] })
      : null
    expect(sent?.images).toMatchObject([
      { type: 'image', mime_type: 'image/png' },
    ])
    expect(sent?.images?.[0]?.data_base64).toBeTruthy()
  })

  it('folds consecutive tool calls into one block and unfolds on demand', async () => {
    routeState({
      engine: 'ready', busy: true, title: 'SAR session', model: 'qwen-max',
      session_id: 's-2', last_seq: 0,
    })
    renderPage()
    await waitFor(() => expect(FakeEventSource.instances).toHaveLength(1))
    const source = FakeEventSource.instances[0]

    act(() => {
      source.onopen?.()
      source.emit('tool_call', { seq: 1, ts: TS, kind: 'tool_call', call_id: 't-1', tool: 'library_search', args: { query: 'IC50' } })
      source.emit('tool_result', { seq: 2, ts: TS, kind: 'tool_result', call_id: 't-1', ok: true, duration_ms: 40, payload: { data: {} } })
      source.emit('tool_call', { seq: 3, ts: TS, kind: 'tool_call', call_id: 't-2', tool: 'read', args: { path: 'doc.md' } })
      source.emit('tool_result', { seq: 4, ts: TS, kind: 'tool_result', call_id: 't-2', ok: false, duration_ms: 10, payload: { error: 'missing' } })
      source.emit('settled', { seq: 5, ts: TS, kind: 'settled', turn_id: 'turn-2' })
    })

    // Settled turn: one summary line, the individual rows are folded away.
    expect(screen.getByText('agent.tool.group')).toBeInTheDocument()
    expect(screen.queryByText('library_search')).toBeNull()
    expect(screen.queryByText('read')).toBeNull()

    fireEvent.click(screen.getByText('agent.tool.group'))
    expect(await screen.findByText('library_search')).toBeInTheDocument()
    expect(screen.getByText('read')).toBeInTheDocument()
  })

  it('names the offline engine and its command instead of a blank transcript', async () => {
    routeState({
      engine: 'offline', last_seq: 0, busy: false,
      pending_interrupts: [], steering: [], follow_up: [],
    })
    renderPage()

    expect(await screen.findByText('agent.offline.engine')).toBeInTheDocument()
    expect(screen.getByText('npm --prefix frontend run dev:all')).toBeInTheDocument()
    // No stale transcript, no composer with nothing to talk to, and no stream opened.
    expect(screen.queryByText('Final authoritative summary')).toBeNull()
    expect(screen.queryByRole('textbox')).toBeNull()
    expect(FakeEventSource.instances).toHaveLength(0)
  })
})
