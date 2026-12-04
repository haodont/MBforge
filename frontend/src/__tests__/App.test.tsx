/**
 * Covers the `App` shell bootstrap (`@/App`): the library-status gate between
 * the Welcome screen and the AppShell, and the sidebar resource navigation.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { QueryClientProvider } from '@tanstack/react-query'
import { createQueryClient } from '@/api/query/client'
import { AppProvider } from '@/context/AppContext'
import { ToastProvider } from '@/components/ui'
import { getLibraryStatus } from '@/api/http/library'
import App from '@/App'

// Mock library status endpoint — default to "not configured".
vi.mock('@/api/http/library', () => ({
  getLibraryStatus: vi.fn().mockResolvedValue({ configured: false, root: '', doc_count: 0 }),
  listDocuments: vi.fn().mockResolvedValue({ documents: [] }),
  importDocument: vi.fn(),
  deleteDocuments: vi.fn(),
  getEvidenceLocation: vi.fn().mockReturnValue(new Promise(() => {})),
}))

// Mock i18n — just render children without translation context.
vi.mock('react-i18next', () => ({
  I18nextProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  useTranslation: () => ({
    t: (key: string) => key,
    i18n: { language: 'en' },
  }),
  initReactI18next: { type: '3rdParty' },
}))

function LocationProbe() {
  const location = useLocation()
  return <span data-testid="path">{location.pathname}</span>
}

function renderApp(initialEntries: string[] = ['/']) {
  const qc = createQueryClient()
  return render(
    <MemoryRouter initialEntries={initialEntries}>
      <LocationProbe />
      <QueryClientProvider client={qc}>
        <AppProvider>
          <ToastProvider>
            <App />
          </ToastProvider>
        </AppProvider>
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('App', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('gates the shell on the backend library status', async () => {
    // Unconfigured backend: LibraryBootstrap renders the Welcome screen.
    const welcome = renderApp()
    expect(await screen.findByText('library.configureLibrary')).toBeInTheDocument()
    welcome.unmount()

    // The backend is the single source of truth for the library root.
    vi.mocked(getLibraryStatus).mockResolvedValueOnce({
      configured: true,
      root: '/tmp/test-lib',
      doc_count: 0,
    })

    renderApp()
    const workspaceNav = await screen.findByRole('button', { name: 'nav.workspace' })
    expect(workspaceNav).toHaveAttribute('aria-pressed', 'true')
    fireEvent.click(screen.getByRole('button', { name: 'nav.molecules' }))
    expect(await screen.findByRole('button', { name: 'nav.molecules' })).toHaveAttribute(
      'aria-pressed',
      'true',
    )
  })

  it('keeps a short evidence link on its resolver route before the lookup settles', async () => {
    vi.mocked(getLibraryStatus).mockResolvedValueOnce({
      configured: true,
      root: '/tmp/test-lib',
      doc_count: 0,
    })

    renderApp(['/e/86e20979da5fd114bfc2e556dc11073c'])
    await screen.findByRole('button', { name: 'nav.workspace' })
    await waitFor(() =>
      expect(screen.getByTestId('path')).toHaveTextContent(
        '/e/86e20979da5fd114bfc2e556dc11073c',
      ),
    )
  })
})
