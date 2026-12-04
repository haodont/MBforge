/**
 * Covers `ModelsPage` (./ModelsPage.tsx): the saved-profile list, the add-model
 * POST body, the activate action, and the invariant that a stored API key is
 * never painted. Pure transport and DTOs are covered by api/http tests.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import { createQueryClient } from '@/api/query/client'
import ModelsPage from './ModelsPage'

vi.mock('react-i18next', () => ({
  initReactI18next: { type: '3rdParty', init: () => {} },
  I18nextProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  useTranslation: () => ({ t: (key: string) => key, i18n: { language: 'en' } }),
}))

const profileA = {
  id: 'a1',
  name: 'Model A',
  provider: 'openai_compatible',
  model: 'model-a',
  base_url: 'https://a.example/v1',
  has_api_key: true,
  temperature: 0.7,
  top_p: 1,
  max_tokens: null,
  request_timeout: 60,
  context_window: 128000,
  active: true,
}

const profileB = {
  ...profileA,
  id: 'b2',
  name: 'Model B',
  model: 'model-b',
  base_url: 'https://b.example/v1',
  has_api_key: false,
  active: false,
}

const json = (payload: unknown) =>
  new Response(JSON.stringify(payload), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  })

const urlOf = (input: RequestInfo | URL): string =>
  typeof input === 'string' ? input : input instanceof URL ? input.href : input.url

const catalogProvider = {
  id: 'commandcode',
  name: 'CommandCode',
  api: 'https://api.commandcode.ai/provider/v1',
  env: ['CMD_API_KEY'],
  doc: 'https://commandcode.ai/docs/provider',
  compatible: true,
  model_count: 1,
}

const catalogModel = {
  id: 'deepseek/deepseek-v4.1-flash',
  name: 'DeepSeek V4.1 Flash',
  family: 'deepseek',
  context_window: 1000000,
  max_tokens: 384000,
  tool_call: true,
  reasoning: true,
  attachment: false,
  release_date: '2026-01-01',
  modalities: { input: ['text'], output: ['text'] },
}

const originalFetch = globalThis.fetch
const fetchMock = vi.fn<typeof globalThis.fetch>()

const renderPage = () =>
  render(
    <MemoryRouter>
      <QueryClientProvider client={createQueryClient()}>
        <ModelsPage />
      </QueryClientProvider>
    </MemoryRouter>,
  )

describe('ModelsPage', () => {
  beforeEach(() => {
    fetchMock.mockReset()
    globalThis.fetch = fetchMock
    fetchMock.mockImplementation((input, init) => {
      const url = urlOf(input)
      if (url === '/api/v1/settings/llm' && (!init || init.method !== 'POST')) {
        return Promise.resolve(
          json({ profiles: [profileA, profileB], active_id: profileA.id }),
        )
      }
      if (url === '/api/v1/settings/llm/catalog') {
        return Promise.resolve(
          json({
            providers: [catalogProvider],
            fetched_at: 1760000000,
            stale: false,
            source: 'https://models.dev/api.json',
          }),
        )
      }
      if (url === '/api/v1/settings/llm/catalog/commandcode') {
        return Promise.resolve(
          json({
            provider: catalogProvider,
            models: [catalogModel],
            fetched_at: 1760000000,
            stale: false,
            source: 'https://models.dev/api.json',
          }),
        )
      }
      if (url === '/api/v1/settings/llm/profiles') {
        return Promise.resolve(
          json({
            profiles: [
              profileA,
              profileB,
              {
                ...profileB,
                id: 'c3',
                name: 'Model C',
                model: 'model-c',
                base_url: 'https://c.example/v1',
              },
            ],
            active_id: profileA.id,
            agent_reload: 'applied',
          }),
        )
      }
      if (url === '/api/v1/settings/llm/profiles/b2/activate') {
        return Promise.resolve(
          json({
            profiles: [
              { ...profileA, active: false },
              { ...profileB, active: true },
            ],
            active_id: profileB.id,
            agent_reload: 'applied',
          }),
        )
      }
      return Promise.resolve(json({ success: true }))
    })
  })

  afterEach(() => {
    globalThis.fetch = originalFetch
  })

  it('lists profiles, never paints a saved key, adds one, and activates it', async () => {
    renderPage()

    expect(await screen.findByText('Model A')).toBeInTheDocument()
    expect(screen.getByText('Model B')).toBeInTheDocument()
    expect(screen.getAllByText('settings.models.active')).toHaveLength(1)
    expect(screen.queryByText(/secret/i)).toBeNull()
    expect(screen.getByText('settings.models.keyStored')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'settings.models.add' }))
    fireEvent.change(screen.getByPlaceholderText('settings.models.namePlaceholder'), {
      target: { value: 'Model C' },
    })
    fireEvent.change(screen.getByPlaceholderText('settings.models.modelPlaceholder'), {
      target: { value: 'model-c' },
    })
    fireEvent.change(screen.getByPlaceholderText('https://api.openai.com/v1'), {
      target: { value: 'https://c.example/v1' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'settings.models.save' }))

    await waitFor(() => {
      const call = fetchMock.mock.calls.find(
        ([input, init]) =>
          urlOf(input) === '/api/v1/settings/llm/profiles' &&
          init?.method === 'POST',
      )
      expect(call).toBeTruthy()
      const raw = call?.[1]?.body
      const body = (
        typeof raw === 'string' ? JSON.parse(raw) : {}
      ) as Record<string, unknown>
      expect(body).toMatchObject({
        name: 'Model C',
        model: 'model-c',
        base_url: 'https://c.example/v1',
      })
    })
    expect(await screen.findByText('Model C')).toBeInTheDocument()

    fireEvent.click(screen.getAllByRole('button', { name: 'settings.models.setActive' })[0])
    await waitFor(() => {
      expect(
        fetchMock.mock.calls.some(
          ([input, init]) =>
            urlOf(input) === '/api/v1/settings/llm/profiles/b2/activate' &&
            init?.method === 'POST',
        ),
      ).toBe(true)
    })
  })

  it('fills the form from the models.dev provider and model catalog', async () => {
    renderPage()
    expect(await screen.findByText('Model A')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'settings.models.add' }))
    const provider = await screen.findByRole('combobox', {
      name: 'settings.models.catalogProvider',
    })
    await waitFor(() => expect(provider).not.toBeDisabled())
    fireEvent.change(provider, { target: { value: 'commandcode' } })

    const model = await screen.findByRole('combobox', {
      name: 'settings.models.catalogModel',
    })
    await waitFor(() => expect(model).not.toBeDisabled())
    fireEvent.change(model, { target: { value: catalogModel.id } })

    expect(
      screen.getByDisplayValue('https://api.commandcode.ai/provider/v1'),
    ).toHaveValue('https://api.commandcode.ai/provider/v1')
    expect(screen.getByDisplayValue(catalogModel.id)).toHaveValue(catalogModel.id)
  })
})
