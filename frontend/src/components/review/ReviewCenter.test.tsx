import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { QueryClientProvider } from '@tanstack/react-query'
import { createQueryClient } from '@/api/query/client'

vi.mock('react-i18next', () => ({
  initReactI18next: { type: '3rdParty', init: () => {} },
  useTranslation: () => ({
    t: (key: string, values?: Record<string, unknown>) => key === 'review.conversationDraft'
      ? `draft:${String(values?.id)}`
      : Object.entries(values ?? {}).reduce((text, [name, value]) => text.replace(`{{${name}}}`, String(value)), key),
  }),
}))

const api = vi.hoisted(() => ({
  reviewQueue: vi.fn(),
  reviewStats: vi.fn(),
  reviewHistory: vi.fn(),
  decideReview: vi.fn(),
  navigate: vi.fn(),
  openTab: vi.fn(),
}))
vi.mock('@/api/http/review', () => api)
vi.mock('@/api/http/molecule_chem', () => ({ smilesToRdkitSvg: vi.fn().mockResolvedValue('<svg />') }))
vi.mock('@/context/AppContext', () => ({
  useAppContext: () => ({ libraryRoot: '/library', openTab: api.openTab }),
}))
vi.mock('react-router-dom', () => ({ useNavigate: () => api.navigate }))
vi.mock('@/components/ui/Toast', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

import ReviewCenter from './ReviewCenter'

const item = {
  id: 'r-1', kind: 'low_conf_molecule', doc_id: 'doc-1', page: 2,
  bbox: [1, 2, 3, 4], crop_relpath: null, smiles: 'CCO', name: 'ethanol',
  confidence: 0.4, reasons: ['low confidence'], context_text: 'context',
  status: 'pending', payload: {},
  necessity: { level: 'blocking', reason: 'reading_without_structure', sar_effect: 'missing_structure_activity_pair' },
  created_at: null, resolved_at: null,
}

describe('ReviewCenter', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    api.reviewQueue.mockResolvedValue({ items: [item], total: 1, page: 1, page_size: 25 })
    api.reviewStats.mockResolvedValue({ items: [], pending: 1 })
    api.reviewHistory.mockResolvedValue({ entity_type: 'review_item', entity_id: 'r-1', history: [] })
    api.decideReview.mockResolvedValue({ updated: 1, skipped: 0, results: [] })
  })

  it('records a direct decision and hands the item to the conversation', async () => {
    const client = createQueryClient()
    render(
      <QueryClientProvider client={client}>
        <ReviewCenter />
      </QueryClientProvider>,
    )

    expect(await screen.findByRole('heading', { name: 'ethanol' })).toBeInTheDocument()
    expect(screen.getAllByText('CCO').length).toBeGreaterThan(0)
    expect(screen.getByText('review.decideHint')).toBeInTheDocument()
    expect(screen.getAllByText('review.necessity.blocking').length).toBeGreaterThan(0)
    expect(screen.getByText(/review\.necessity\.reason\.reading_without_structure/)).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText('review.reason'), { target: { value: 'structure is clear' } })
    fireEvent.click(screen.getByRole('button', { name: 'review.confirm' }))
    await waitFor(() => expect(api.decideReview).toHaveBeenCalledWith('/library', {
      kind: 'low_conf_molecule',
      itemId: 'r-1',
      action: 'confirm',
      reason: 'structure is clear',
      choice: null,
    }))

    fireEvent.click(screen.getByRole('button', { name: 'review.inConversation' }))
    expect(api.navigate).toHaveBeenCalledWith('/agent', {
      state: { draft: 'draft:r-1' },
    })
  })
})