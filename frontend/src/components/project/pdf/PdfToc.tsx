/** Right-hand contents navigation for the PDF workbench.
 *
 *  The queue of sections comes from the committed patent facts artifact: the
 *  document is split at its example headings, so the list is the same "实施例"
 *  structure the extraction used. Clicking a row jumps to the section's first
 *  page; the row for the page currently on screen stays highlighted.
 */

import { useMemo } from 'react'
import { useTranslation } from 'react-i18next'
import type { PatentFactsArtifact, PatentFactsSection } from '@/api/http/library'
import './PdfToc.css'

interface Props {
  facts: PatentFactsArtifact | null
  loadError?: boolean
  currentPage: number
  moleculeCounts?: Record<string, number>
  onSelectSection: (section: PatentFactsSection) => void
}

function exampleSections(facts: PatentFactsArtifact | null): PatentFactsSection[] {
  if (!facts) return []
  const examples = facts.sections.filter(section => section.kind === 'example')
  const sections = examples.length > 0 ? examples : facts.sections
  return [...sections].sort(
    (left, right) => left.page_start - right.page_start || left.page_end - right.page_end,
  )
}

function pageLabel(section: PatentFactsSection): string {
  return section.page_end > section.page_start
    ? `${section.page_start}–${section.page_end}`
    : String(section.page_start)
}

export default function PdfToc({ facts, loadError, currentPage, moleculeCounts = {}, onSelectSection }: Props) {
  const { t } = useTranslation()
  const sections = useMemo(() => exampleSections(facts), [facts])
  // A section boundary page belongs to the section that starts there, so only
  // one row is marked even when the previous section's range also includes it.
  const activeSectionId = useMemo(() => {
    let active: PatentFactsSection | null = null
    for (const section of sections) {
      if (currentPage < section.page_start || currentPage > section.page_end) continue
      if (!active || section.page_start > active.page_start) active = section
    }
    return active?.section_id ?? null
  }, [currentPage, sections])

  if (loadError) return <p className="pdf-toc__empty">{t('pdf.tocLoadError')}</p>
  if (sections.length === 0) return <p className="pdf-toc__empty">{t('pdf.tocEmpty')}</p>

  return (
    <nav className="pdf-toc" aria-label={t('pdf.toc')}>
      <div className="pdf-toc__header">
        <strong>{t('pdf.toc')}</strong>
        <span>{t('pdf.tocCount', { count: sections.length })}</span>
      </div>
      <ol className="pdf-toc__list">
        {sections.map(section => {
          const active = section.section_id === activeSectionId
          const molecules = moleculeCounts[section.section_id] ?? 0
          return (
            <li key={section.section_id}>
              <button
                type="button"
                className={`pdf-toc__item${active ? ' is-active' : ''}`}
                aria-current={active ? 'location' : undefined}
                onClick={() => onSelectSection(section)}
              >
                <span className="pdf-toc__title" title={section.title}>{section.title}</span>
                <span className="pdf-toc__pages">
                  {pageLabel(section)}
                  {molecules > 0 && (
                    <span className="pdf-toc__count" title={t('pdf.tocMoleculeCount', { count: molecules })}>{molecules}</span>
                  )}
                </span>
              </button>
            </li>
          )
        })}
      </ol>
    </nav>
  )
}
