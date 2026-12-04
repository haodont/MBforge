/** One clickable citation for an evidence id (plan §5).
 *
 *  The chip holds an id and nothing else. The handoff is the existing short citation
 *  route `/e/<evidence_id>`, which `useEvidenceDeepLink` resolves through
 *  `GET /api/v1/library/evidence/{id}` into a document tab positioned on the page
 *  with the bbox and molecule overlay lit — so no URL is composed from model text,
 *  and no document, page or box is trusted straight off the payload.
 */

import { useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'

import Button from '@/components/ui/Button'
import { useEvidenceLocation } from '@/api/query/hooks'
import { formatEvidenceId, type EvidenceRef } from './agentEvidenceRefs'

export default function EvidenceChip({
  evidence,
  libraryRoot,
}: {
  evidence: EvidenceRef
  libraryRoot: string
}) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const query = useEvidenceLocation(evidence.id, libraryRoot)
  // The payload's own page hint shows while the id is still being resolved.
  const page = query.data?.page ?? evidence.page
  const category = query.data?.category ?? query.data?.kind ?? null
  const label = page
    ? `p.${page}${category ? ` · ${category}` : ''}`
    : formatEvidenceId(evidence.id)

  return (
    <Button
      variant="ghost"
      size="sm"
      className="agent-evidence-chip"
      title={query.isError ? t('agent.evidence.unresolved') : evidence.id}
      onClick={() => {
        // A route, not a URL: the deep-link hook owns resolution and the tab.
        void navigate(`/e/${encodeURIComponent(evidence.id)}`)
      }}
    >
      {label}
    </Button>
  )
}
