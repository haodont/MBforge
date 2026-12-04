/**
 * PdfToc (src/components/project/pdf/PdfToc.tsx): the document's example-split
 * sections as a navigation list — example sections only, the section holding the
 * current page marked, and a click jumping to the section's first page.
 */
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import type { PatentFactsArtifact } from '@/api/http/library'
import PdfToc from './PdfToc'

vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}))

const facts: PatentFactsArtifact = {
  doc_id: 'doc-1',
  sections: [
    { section_id: 's2', title: '实施例23', kind: 'example', page_start: 52, page_end: 54, evidence_ids: [] },
    { section_id: 's1', title: '实施例13', kind: 'example', page_start: 50, page_end: 52, evidence_ids: [] },
    { section_id: 's3', title: 'Claims', kind: 'claims', page_start: 1, page_end: 2, evidence_ids: [] },
  ],
  entries: [],
  synthesis_steps: [],
  assay_methods: [],
  examples: [],
  measurements: [],
  issues: [],
  stats: {},
}

describe('PdfToc', () => {
  it('lists example splits in page order, marks the current section and selects its first page', () => {
    const onSelectSection = vi.fn()
    render(<PdfToc facts={facts} currentPage={51} moleculeCounts={{ s1: 2 }} onSelectSection={onSelectSection} />)

    const nav = screen.getByRole('navigation', { name: 'pdf.toc' })
    const rows = within(nav).getAllByRole('button')
    expect(rows).toHaveLength(2)
    expect(rows[0]).toHaveTextContent('实施例13')
    expect(rows[0]).toHaveTextContent('50–52')
    expect(rows[0].querySelector('.pdf-toc__count')).toHaveTextContent('2')
    expect(rows[1].querySelector('.pdf-toc__count')).toBeNull()
    expect(within(nav).queryByText('Claims')).toBeNull()
    expect(rows[0]).toHaveAttribute('aria-current', 'location')
    expect(rows[1]).not.toHaveAttribute('aria-current')

    fireEvent.click(rows[1])
    expect(onSelectSection).toHaveBeenCalledWith(facts.sections[0])

    cleanup()
    render(<PdfToc facts={facts} currentPage={52} onSelectSection={onSelectSection} />)
    const boundaryRows = within(screen.getByRole('navigation', { name: 'pdf.toc' })).getAllByRole('button')
    expect(boundaryRows[0]).not.toHaveAttribute('aria-current')
    expect(boundaryRows[1]).toHaveAttribute('aria-current', 'location')

    cleanup()
    render(<PdfToc facts={{ ...facts, sections: [] }} currentPage={1} onSelectSection={onSelectSection} />)
    expect(screen.getByText('pdf.tocEmpty')).toBeInTheDocument()

    cleanup()
    render(<PdfToc facts={facts} loadError currentPage={1} onSelectSection={onSelectSection} />)
    expect(screen.getByText('pdf.tocLoadError')).toBeInTheDocument()
  })
})
