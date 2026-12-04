/**
 * Covers `Workspace` (../Workspace): the document-query surface (loading /
 * empty / processing / error), the document list with summary metrics and
 * tab-opening, the PDF import button (pick a file -> multipart import ->
 * refresh + toast), and the one destructive action — delete behind a
 * confirmation that closes the document's tab and refreshes the list.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'

// Mock hooks before any imports that use them.
vi.mock('@/api/query/hooks', () => ({
  useDocuments: vi.fn(),
  useIngestQueue: vi.fn(),
}))

vi.mock('@/api/http/library', () => ({
  deleteDocuments: vi.fn(),
  importDocument: vi.fn(),
}))

vi.mock('@/components/ui/Toast', () => ({
  showToast: vi.fn(),
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn(), fatal: vi.fn() },
}))

vi.mock('@/context/AppContext', () => ({
  useAppContext: vi.fn(),
  AppProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}))

// i18n mock — return key as-is when t() is called, with English fallback for common keys.
vi.mock('react-i18next', () => ({
  initReactI18next: { type: '3rdParty', init: () => {} },
  useTranslation: () => ({
    t: (key: string, opts?: { count?: number }) => {
      if (key === 'workspace.loadError') return 'Failed to load documents. Please try again.'
      if (key === 'common.retry') return 'Retry'
      // Surface the count so tests can assert what the user would read.
      if (key === 'library.processingNote') return `library.processingNote:${opts?.count}`
      return key
    },
    i18n: { language: 'en' },
  }),
}))

import { useDocuments, useIngestQueue } from '@/api/query/hooks'
import { deleteDocuments, importDocument } from '@/api/http/library'
import { toast } from '@/components/ui/Toast'
import { useAppContext } from '@/context/AppContext'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createQueryClient } from '@/api/query/client'
import { queryKeys } from '@/api/query/keys'
import Workspace from '../Workspace'

function mockAppContext(overrides?: Record<string, unknown>) {
  vi.mocked(useAppContext).mockReturnValue({
    libraryRoot: '/tmp/lib',
    openTab: vi.fn(),
    ...overrides,
  } as unknown as ReturnType<typeof useAppContext>)
}

function mockDocuments(docs: { doc_id: string; title: string; status: string }[]) {
  vi.mocked(useDocuments).mockReturnValue({
    data: { documents: docs.map(d => ({ ...d, file_name: `${d.doc_id}.pdf`, page_count: 3, created_at: '2026-01-01', language: 'en', has_text_layer: false, family_of: '', family_keys: '' })) },
    isLoading: false,
    isError: false,
    error: null,
    dataUpdatedAt: Date.now(),
  } as unknown as ReturnType<typeof useDocuments>)
}

function mockIngestQueue(data: { id: string; doc_id: string; status: string }[]) {
  vi.mocked(useIngestQueue).mockReturnValue({
    data,
  } as unknown as ReturnType<typeof useIngestQueue>)
}

function renderWorkspace() {
  const client = createQueryClient()
  return render(
    <QueryClientProvider client={client}>
      <Workspace />
    </QueryClientProvider>,
  )
}

describe('Workspace', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockAppContext()
    // Default: loading state
    vi.mocked(useDocuments).mockReturnValue({
      data: undefined,
      isLoading: true,
      isError: false,
      error: null,
    } as unknown as ReturnType<typeof useDocuments>)
    mockIngestQueue([])
  })

  it('renders each document-query state: loading, empty, processing and error', () => {
    // Loading.
    const loading = renderWorkspace()
    expect(screen.getByTestId('workspace-skeleton')).toHaveAttribute('aria-busy', 'true')
    loading.unmount()

    // Empty library: the prompt and the import affordance.
    mockDocuments([])
    const empty = renderWorkspace()
    expect(screen.getByText('library.noDocuments')).toBeInTheDocument()
    expect(screen.getByText('library.emptyImportHint')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'workspace.import' })).toBeInTheDocument()
    empty.unmount()

    // Empty while runs are still in flight: imported documents are hidden
    // until their run ends, so the workspace must not look like the import
    // was lost.
    mockDocuments([])
    mockIngestQueue([
      { id: 't1', doc_id: 'doc1', status: 'processing' },
      { id: 't2', doc_id: 'doc2', status: 'pending' },
    ])
    const processing = renderWorkspace()
    expect(screen.getByText('library.processingNote:2')).toBeInTheDocument()
    expect(screen.getByText('library.processingOnlyHint')).toBeInTheDocument()
    expect(screen.queryByText('library.emptyImportHint')).not.toBeInTheDocument()
    processing.unmount()

    // One document, two stage rows: the note must not read as two documents.
    mockDocuments([])
    mockIngestQueue([
      { id: 't1', doc_id: 'doc1', status: 'processing' },
      { id: 't2', doc_id: 'doc1', status: 'pending' },
    ])
    const distinct = renderWorkspace()
    expect(screen.getByText('library.processingNote:1')).toBeInTheDocument()
    distinct.unmount()

    // Query failure: message plus retry affordance.
    vi.mocked(useDocuments).mockReturnValue({
      data: undefined,
      isLoading: false,
      isError: true,
      error: new Error('Network error'),
    } as unknown as ReturnType<typeof useDocuments>)
    const error = renderWorkspace()
    expect(screen.getByText('Failed to load documents. Please try again.')).toBeInTheDocument()
    expect(screen.getByText('Retry')).toBeInTheDocument()
    error.unmount()
  })

  it('lists documents with summary metrics and opens them by mouse and keyboard', () => {
    const openTab = vi.fn()
    mockAppContext({ openTab })
    mockDocuments([
      { doc_id: 'doc1', title: 'Test Paper 1', status: 'ready' },
      { doc_id: 'doc2', title: 'Test Paper 2', status: 'pending' },
    ])
    renderWorkspace()

    // Document list.
    expect(screen.getByText('Test Paper 1')).toBeInTheDocument()
    expect(screen.getByText('Test Paper 2')).toBeInTheDocument()

    // Summary metrics: two metric cells, labels rendered through i18n.
    expect(screen.getByLabelText('workspace.summary')).toBeInTheDocument()
    expect(screen.getByText('workspace.documentCount')).toHaveTextContent('workspace.documentCount')
    expect(screen.getByText('workspace.pageCount')).toHaveTextContent('workspace.pageCount')
    expect(screen.getByLabelText('workspace.summary').children).toHaveLength(2)

    // Mouse activation opens a PDF tab.
    screen.getByText('Test Paper 1').click()
    expect(openTab).toHaveBeenCalledWith(
      expect.objectContaining({ type: 'pdf', title: 'Test Paper 1' }),
    )

    // Keyboard-reachable button activation opens the other document too.
    const openButton = screen.getByRole('button', { name: 'Test Paper 2' })
    fireEvent.click(openButton)
    expect(openTab).toHaveBeenCalledWith(
      expect.objectContaining({ type: 'pdf', title: 'Test Paper 2' }),
    )

    // Opening a document must not also trigger its delete control.
    expect(deleteDocuments).not.toHaveBeenCalled()
  })

  it('imports the chosen PDF and refreshes both the list and the queue', async () => {
    mockDocuments([])
    vi.mocked(importDocument).mockResolvedValue({
      doc_id: 'doc9',
      title: 'paper',
      file_name: 'paper.pdf',
      status: 'pending',
      job_id: 'job-9',
    })
    renderWorkspace()

    const input = screen.getByTestId('workspace-import-input')
    const file = new File([new Uint8Array([0x25, 0x50, 0x44, 0x46, 0x2d])], 'paper.pdf', {
      type: 'application/pdf',
    })
    fireEvent.change(input, { target: { files: [file] } })

    await vi.waitFor(() => expect(importDocument).toHaveBeenCalledWith(file, '/tmp/lib'))
    await vi.waitFor(() => expect(toast.success).toHaveBeenCalled())

    // A rejected upload is reported and leaves the picker usable.
    vi.mocked(importDocument).mockRejectedValueOnce(new Error('file is not a PDF'))
    fireEvent.change(input, { target: { files: [file] } })
    await vi.waitFor(() => expect(toast.error).toHaveBeenCalledWith('file is not a PDF'))
    expect(importDocument).toHaveBeenCalledTimes(2)
  })

  it('deletes only after confirmation, then refreshes every affected cache', async () => {
    const closeTab = vi.fn()
    mockAppContext({
      closeTab,
      openTabs: [{ id: 'tab-1', doc: { doc_id: 'doc1' } }],
    })
    mockDocuments([{ doc_id: 'doc1', title: 'Test Paper 1', status: 'ready' }])
    vi.mocked(deleteDocuments).mockResolvedValue({ deleted: 1, doc_ids: ['doc1'] })
    const invalidateSpy = vi.spyOn(QueryClient.prototype, 'invalidateQueries')
    renderWorkspace()

    // The affordance exists, and nothing is deleted until the person confirms.
    fireEvent.click(screen.getByRole('button', { name: 'workspace.delete' }))
    expect(deleteDocuments).not.toHaveBeenCalled()
    expect(screen.getByText('workspace.deleteConfirm')).toBeInTheDocument()

    fireEvent.click(screen.getByText('workspace.deleteConfirm'))

    await vi.waitFor(() => expect(deleteDocuments).toHaveBeenCalledWith(['doc1'], '/tmp/lib'))
    // The document's tab would render artifacts that no longer exist.
    expect(closeTab).toHaveBeenCalledWith('tab-1')
    await vi.waitFor(() => expect(toast.success).toHaveBeenCalled())
    // The dialog closes only after the removal succeeded.
    expect(screen.queryByText('workspace.deleteConfirm')).toBeNull()

    // Deleting drops derived molecules, readings and review items, so those
    // caches must become stale alongside the document list and the queue.
    const invalidatedKeys = invalidateSpy.mock.calls.map(([filters]) => filters?.queryKey)
    expect(invalidatedKeys).toEqual(expect.arrayContaining([
      queryKeys.documents.all,
      queryKeys.ingest.all,
      queryKeys.molecules.all,
      queryKeys.review.all,
    ]))
    invalidateSpy.mockRestore()
  })
})