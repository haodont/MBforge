import { useMemo } from 'react'
import { useChemDescriptors } from '@/api/query/hooks/useMolecules'
import type { EvidenceItem, MoleculeRecord } from '@/types'
import EvidencePanel from './EvidencePanel'
import MoleculeRecordView from './detail/MoleculeRecordView'
import ReadOnlyMeta from './detail/ReadOnlyMeta'
import RelatedTextPanel from './detail/RelatedTextPanel'
import DocumentFactsSection from './detail/DocumentFactsSection'
import { designationsFor } from './moleculeUtils'
import DescGrid from './detail/DescGrid'
import FormField from './detail/FormField'

interface MoleculeDetailPanelProps {
  molecule: MoleculeRecord
  libraryRoot?: string | null
  onOpenPdf?: (
    docId: string,
    page: number | null,
    bbox: EvidenceItem['bbox'],
    evidenceId?: string | null,
  ) => void
}

/** One stored molecule: its record, evidence chain, descriptors and the
 *  document facts its designation appears in. Corrections run from the conversation. */
export default function MoleculeDetailPanel({
  molecule,
  libraryRoot,
  onOpenPdf,
}: MoleculeDetailPanelProps) {
  // RDKit parses plain SMILES only, so Layer-1 `smiles` wins over `esmiles`,
  // which may carry <sep> tags.
  const displayEsmiles = molecule.smiles || molecule.esmiles
  const descriptorsQuery = useChemDescriptors(displayEsmiles)
  const descriptors = descriptorsQuery.data ?? null
  const descLoading = descriptorsQuery.isFetching

  const relatedTexts = useMemo(
    () => Array.from(new Set(
      molecule.evidence
        ?.map((item) => item.context_text?.trim())
        .filter((text): text is string => Boolean(text)) ?? [],
    )),
    [molecule.evidence],
  )

  return (
    <div data-testid="molecule-detail-panel" className="molecule-detail-panel">
      <MoleculeRecordView
        record={molecule}
        evidence={
          molecule.evidence && molecule.evidence.length > 0 ? (
            <EvidencePanel
              items={molecule.evidence}
              esmiles={displayEsmiles}
              libraryRoot={libraryRoot ?? null}
              molId={molecule.mol_id}
              evidenceTotal={molecule.evidence_total}
              onOpenPdf={(docId, page, bbox, evidenceId) => onOpenPdf?.(docId, page, bbox, evidenceId)}
            />
          ) : null
        }
      />

      <section>
        <div className="molecule-detail-panel__section-header">
          <div className="molecule-detail-panel__section-title">理化性质</div>
          <span className="molecule-detail-panel__section-hint">基于当前 E-SMILES</span>
        </div>
        <div className="molecule-detail-panel__desc-grid">
          <DescGrid descriptors={descriptors} loading={descLoading} />
        </div>
      </section>

      <ReadOnlyMeta record={molecule} />

      {relatedTexts.length > 0 && <RelatedTextPanel texts={relatedTexts} />}

      <DocumentFactsSection
        docId={molecule.evidence?.[0]?.doc_id ?? null}
        labelKeys={designationsFor(molecule.name)}
        libraryRoot={libraryRoot}
        onOpenPdf={onOpenPdf}
      />

      {molecule.notes && <FormField label="备注">{molecule.notes}</FormField>}
    </div>
  )
}