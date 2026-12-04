import { useCallback, useEffect, useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useNavigate } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import { ExternalLinkIcon, RefreshCwIcon } from '@/components/icons'
import Badge from '@/components/ui/Badge'
import Button from '@/components/ui/Button'
import Chip from '@/components/ui/Chip'
import EmptyState from '@/components/ui/EmptyState'
import IconButton from '@/components/ui/IconButton'
import InlineAlert from '@/components/ui/InlineAlert'
import Input from '@/components/ui/Input'
import Pagination from '@/components/ui/Pagination'
import Select from '@/components/ui/Select'
import { toast } from '@/components/ui/Toast'
import { cropImageUrl } from '@/api/http/library'
import { decideReview, type DesignationUnboundCandidate, type ReviewKind, type ReviewQueueItem, type ReviewStatus } from '@/api/http/review'
import { useReviewHistory, useReviewItem, useReviewQueue, useReviewStats, toQueueItems } from '@/api/query/hooks/useReview'
import { queryKeys } from '@/api/query/keys'
import { useAppContext } from '@/context/AppContext'
import { useReviewHotkeys } from '@/hooks/useReviewHotkeys'
import { getUserFacingError } from '@/utils/errors'
import { shortDocId } from '@/utils/documentId'
import ReviewCandidateCard from './ReviewCandidateCard'
import ReviewEvidenceComparison from './ReviewEvidenceComparison'
import './ReviewCenter.css'

const KINDS: Array<'all' | ReviewKind> = ['all', 'low_conf_molecule', 'review_required', 'unparsable_smiles', 'missing_evidence', 'ambiguous_label', 'smiles_correction', 'ai_review', 'designation_unbound', 'table_cell_ocr']
const PAGE_SIZE = 25

/** Read the queue location a link asked for: ``/review?kind=&status=&id=``.
 *
 * A shared link has to land on the item it names, so the filters and the
 * selection are seeded from the URL once. An ``id`` is resolved separately (see
 * ``useReviewItem``) because it is not necessarily on the first page.
 */
function locationSeed(): { kind: 'all' | ReviewKind; status: ReviewStatus | ''; id: string | null } {
  const params = new URLSearchParams(window.location.search)
  const rawKind = params.get('kind') ?? ''
  const kind: 'all' | ReviewKind = (KINDS as string[]).includes(rawKind)
    ? (rawKind as 'all' | ReviewKind)
    : 'all'
  const rawStatus = params.get('status') ?? ''
  const status: ReviewStatus | '' = ['pending', 'confirmed', 'rejected', ''].includes(rawStatus)
    ? (rawStatus as ReviewStatus | '')
    : ''
  return { kind, status, id: params.get('id') }
}

function labelForKind(kind: string, t: (key: string) => string): string {
  return t(`review.kind.${kind}`)
}

function payloadText(payload: Record<string, unknown>, key: string): string {
  const value = payload[key]
  return typeof value === 'string' ? value : ''
}

function payloadTextList(payload: Record<string, unknown>, key: string): string[] {
  const value = payload[key]
  return Array.isArray(value)
    ? value.filter((entry): entry is string => typeof entry === 'string')
    : []
}

/** A choice the backend already prefers, when the item offers one. */
function defaultChoice(item: ReviewQueueItem | null): string {
  if (!item) return ''
  if (item.kind === 'ambiguous_label') {
    const labels = payloadTextList(item.payload, 'ocr_labels')
    const primary = payloadText(item.payload, 'label_primary')
    return primary && labels.includes(primary) ? primary : labels[0] ?? ''
  }
  if (item.kind === 'smiles_correction') {
    return payloadText(item.payload, 'suggested_smiles')
  }
  return ''
}

/** A hand-off prompt that names the exact queue item the agent must ask about. */
function conversationDraft(item: ReviewQueueItem, t: (key: string, options?: Record<string, unknown>) => string): string {
  const context = [item.doc_id, item.page ? `p.${item.page}` : ''].filter(Boolean).join(' · ') || '—'
  return t('review.conversationDraft', {
    kind: labelForKind(item.kind, t),
    title: item.name || item.smiles || item.id,
    context,
    id: item.id,
  })
}

/** The review queue: what needs a human, the evidence to decide it with, and
 *  the person's own confirm/reject. The conversation remains the path when an
 *  item needs more context than the page shows. */
export default function ReviewCenter() {
  const { t } = useTranslation()
  const { libraryRoot, openTab } = useAppContext()
  const [seed] = useState(locationSeed)
  const [kind, setKind] = useState<'all' | ReviewKind>(seed.kind)
  const [status, setStatus] = useState<ReviewStatus | ''>(seed.status || 'pending')
  const [page, setPage] = useState(1)
  const [selectedId, setSelectedId] = useState<string | null>(seed.id)

  const filters = useMemo<{ kind?: ReviewKind; status?: ReviewStatus; page: number; pageSize: number }>(() => ({
    kind: kind === 'all' ? undefined : kind,
    status: status || undefined,
    page,
    pageSize: PAGE_SIZE,
  }), [kind, page, status])

  const queueQuery = useReviewQueue(libraryRoot, filters)
  const statsQuery = useReviewStats(libraryRoot)
  const linkedKind: ReviewKind | null = kind === 'all' ? 'designation_unbound' : kind
  const linkedQuery = useReviewItem(libraryRoot, linkedKind, seed.id)

  const items = toQueueItems(queueQuery.data?.items)
  const linkedItem = linkedQuery.data ?? null
  const total = queueQuery.data?.total ?? 0
  const pending = statsQuery.data?.pending ?? 0
  const loading = queueQuery.isFetching
  const error = queueQuery.error ? getUserFacingError(queueQuery.error) : null

  // Keep the selection valid as the queue changes (filter/page switch).
  useEffect(() => {
    if (seed.id && linkedItem) {
      setSelectedId(linkedItem.id)
      return
    }
    setSelectedId(current => items.some(item => item.id === current) ? current : items[0]?.id ?? null)
  }, [items, linkedItem, seed.id])

  const selectedItem = items.find(item => item.id === selectedId) ?? linkedItem
  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE))
  const move = useCallback((offset: number) => {
    if (items.length === 0) return
    const index = items.findIndex(item => item.id === selectedId)
    const next = items[Math.max(0, Math.min(items.length - 1, index + offset))]
    setSelectedId(next.id)
  }, [items, selectedId])
  useReviewHotkeys(Boolean(selectedItem), {
    onNext: () => move(1),
    onPrevious: () => move(-1),
  })

  const openSource = (item: ReviewQueueItem, evidenceId?: string) => {
    if (!item.doc_id || !item.page) return
    const bbox = item.bbox
    openTab({
      type: 'document',
      title: shortDocId(item.doc_id),
      libraryRoot,
      doc: { doc_id: item.doc_id, title: shortDocId(item.doc_id), path: `storage/${item.doc_id}/source.pdf`, doc_type: 'pdf', added_at: '', hash: '' },
      initialPage: item.page,
      initialBbox: bbox && bbox.every(value => value !== null) ? bbox as [number, number, number, number] : undefined,
      initialEvidenceId: evidenceId,
    })
  }

  if (!libraryRoot) return <div className="review-center"><p className="review-center__empty">{t('review.noLibrary')}</p></div>
  return (
    <main className="review-center" aria-label={t('review.title')}>
      <div className="review-center__header">
        <div><h1>{t('review.title')}</h1><span className="review-center__pending">{t('review.pending', { count: pending })}</span></div>
        <div className="review-center__header-actions">
          <IconButton size={32} ariaLabel={t('review.refresh')} title={t('review.refresh')} onClick={() => void queueQuery.refetch()} disabled={loading}><RefreshCwIcon size={15} /></IconButton>
        </div>
      </div>
      <InlineAlert tone="info">{t('review.decideHint')}</InlineAlert>
      <div className="review-center__toolbar">
        <div className="review-center__chips" aria-label={t('review.kindFilter')}>
          {KINDS.map(value => <Chip key={value} label={labelForKind(value, t)} active={kind === value} onClick={() => { setKind(value); setPage(1) }} />)}
        </div>
        <label className="review-center__status-filter">{t('review.status')}
          <Select value={status} onChange={value => { setStatus(value as ReviewStatus | ''); setPage(1) }}
            options={[
              { value: 'pending', label: t('review.status.pending') },
              { value: 'confirmed', label: t('review.status.confirmed') },
              { value: 'rejected', label: t('review.status.rejected') },
              { value: '', label: t('review.status.all') },
            ]} />
        </label>
      </div>
      {error && <InlineAlert tone="danger">{error}</InlineAlert>}
      <div className="review-center__layout">
        <section className="review-center__list" aria-label={t('review.queue')}>
          {items.length === 0 && !loading && <EmptyState message={t('review.empty')} />}
          {items.map(item => (
            <button type="button" key={`${item.kind}:${item.id}`} className={`review-center__row${item.id === selectedId ? ' is-selected' : ''}`} onClick={() => setSelectedId(item.id)}>
              <span className="review-center__row-main"><span className="review-center__row-title">{item.name || item.smiles || item.id}</span><span className="review-center__row-meta">{labelForKind(item.kind, t)}{item.doc_id ? ` · ${shortDocId(item.doc_id)}` : ''}{item.page ? ` · p.${item.page}` : ''}{item.necessity && <Badge tone={item.necessity.level === 'blocking' ? 'warning' : item.necessity.level === 'quality' ? 'info' : 'neutral'}>{t(`review.necessity.${item.necessity.level}`)}</Badge>}</span></span>
              <span className="review-center__status">{t(`review.status.${item.status}`)}</span>
            </button>
          ))}
          <div className="review-center__pagination">
            <Pagination current={page} total={totalPages} pageSize={PAGE_SIZE} totalItems={total} onChange={setPage} />
          </div>
        </section>
        <ReviewDetail key={selectedItem ? `${selectedItem.kind}:${selectedItem.id}` : 'none'} item={selectedItem} t={t} onOpenSource={openSource} libraryRoot={libraryRoot} />
      </div>
    </main>
  )
}

function ReviewDetail({ item, t, onOpenSource, libraryRoot }: { item: ReviewQueueItem | null; t: (key: string, options?: Record<string, unknown>) => string; onOpenSource: (item: ReviewQueueItem, evidenceId?: string) => void; libraryRoot: string }) {
  const { data: history = [] } = useReviewHistory(libraryRoot, item ? item.id : null)
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const [reason, setReason] = useState('')
  const [choice, setChoice] = useState(() => defaultChoice(item))
  const [deciding, setDeciding] = useState(false)
  const [decisionError, setDecisionError] = useState<string | null>(null)
  if (!item) return <section className="review-center__detail"><p className="review-center__empty">{t('review.selectPrompt')}</p></section>
  const pending = item.status === 'pending'
  const needsChoice = pending && item.kind === 'designation_unbound' && !choice
  const decide = async (action: 'confirm' | 'reject') => {
    if (!pending || deciding) return
    setDeciding(true)
    setDecisionError(null)
    try {
      const result = await decideReview(libraryRoot, {
        kind: item.kind,
        itemId: item.id,
        action,
        reason: reason.trim(),
        choice: choice || null,
      })
      if (result.updated === 0) {
        setDecisionError(payloadText(result.results[0] ?? {}, 'error') || t('review.decisionFailed'))
        return
      }
      toast.success(t(action === 'confirm' ? 'review.confirmed' : 'review.rejected'))
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: queryKeys.review.all }),
        queryClient.invalidateQueries({ queryKey: queryKeys.molecules.all }),
        queryClient.invalidateQueries({ queryKey: queryKeys.documents.all }),
      ])
    } catch (err) {
      setDecisionError(getUserFacingError(err, t('review.decisionFailed')))
    } finally {
      setDeciding(false)
    }
  }
  const display = (value: unknown): string => typeof value === 'string' || typeof value === 'number' ? String(value) : ''
  const cropUrl = item.doc_id && item.crop_relpath ? cropImageUrl(item.doc_id, item.crop_relpath, libraryRoot) : null
  const labels = item.kind === 'ambiguous_label' ? (item.payload as { ocr_labels?: string[]; label_primary?: string }) : null
  // An AI proposal is shown as a before/after pair: the value the store holds
  // beside the value the assistant suggests, so the reviewer sees the change.
  const aiPayload = item.kind === 'ai_review' ? (item.payload as { proposal?: { target_kind?: string; target_id?: string; field?: string; after?: string; rationale?: string }; before_actual?: string }) : null
  // A reading with no bound structure: the drawn candidates it could bind to.
  const unbound = item.kind === 'designation_unbound'
    ? (item.payload as { designation?: string; candidates?: DesignationUnboundCandidate[] })
    : null
  const tableCell = item.kind === 'table_cell_ocr'
    ? (item.payload as { text?: string; row?: number; column?: number; confidence?: number; source?: string })
    : null
  const aiProposal = aiPayload?.proposal ?? null
  return <section className="review-center__detail" aria-label={t('review.detail')}>
    <h2>{item.name || item.smiles || item.id}</h2>
    <div className="review-center__detail-meta">{labelForKind(item.kind, t)} · {t(`review.status.${item.status}`)}{item.confidence !== null ? ` · ${Math.round(item.confidence * 100)}%` : ''}</div>
    {item.necessity && (
      <InlineAlert
        tone={item.necessity.level === 'blocking' ? 'warning' : 'info'}
        title={t(`review.necessity.${item.necessity.level}`)}
        style={{ marginTop: 10 }}
      >
        {t(`review.necessity.reason.${item.necessity.reason}`)} · {t(`review.necessity.effect.${item.necessity.sar_effect}`)}
      </InlineAlert>
    )}
    <div className="review-center__detail-actions">
      {item.doc_id && item.page && <Button size="sm" variant="ghost" icon={<ExternalLinkIcon size={14} />} onClick={() => onOpenSource(item)}>{t('review.openSource')}</Button>}
    </div>
    <div className="review-center__decision">
      {pending && (
        <Input
          value={reason}
          onChange={event => setReason(event.target.value)}
          placeholder={t('review.reasonPlaceholder')}
          ariaLabel={t('review.reason')}
        />
      )}
      {pending && labels && (labels.ocr_labels?.length ?? 0) > 0 && (
        <label className="review-center__choice">{t('review.labelCandidates')}
          <Select
            value={choice}
            onChange={setChoice}
            showPlaceholder={false}
            ariaLabel={t('review.labelCandidates')}
            options={(labels.ocr_labels ?? []).map(label => ({ value: label, label }))}
          />
        </label>
      )}
      {pending && item.kind === 'smiles_correction' && (
        <Input value={choice} onChange={event => setChoice(event.target.value)} ariaLabel={t('review.smilesValue')} placeholder={t('review.smilesValue')} />
      )}
      {pending && unbound && (unbound.candidates?.length ?? 0) > 0 && (
        <label className="review-center__choice">{t('review.unboundPick')}
          <Select
            value={choice}
            onChange={setChoice}
            ariaLabel={t('review.unboundPick')}
            placeholder={t('review.chooseCandidate')}
            options={(unbound.candidates ?? []).map(candidate => ({ value: candidate.mol_id, label: candidate.name || candidate.mol_id }))}
          />
        </label>
      )}
      {decisionError && <InlineAlert tone="danger">{decisionError}</InlineAlert>}
      {needsChoice && <p className="review-center__detail-meta">{t('review.chooseCandidate')}</p>}
      <div className="review-center__decision-actions">
        {pending && <Button variant="primary" disabled={deciding || needsChoice} onClick={() => void decide('confirm')}>{t('review.confirm')}</Button>}
        {pending && <Button variant="danger" disabled={deciding} onClick={() => void decide('reject')}>{t('review.reject')}</Button>}
        <Button variant="ghost" onClick={() => navigate('/agent', { state: { draft: conversationDraft(item, t) } })}>{t('review.inConversation')}</Button>
      </div>
    </div>
    {item.kind !== 'designation_unbound' && item.kind !== 'table_cell_ocr' && (
      <ReviewEvidenceComparison item={item} cropUrl={cropUrl} libraryRoot={libraryRoot} onOpenPdf={(docId, page, bbox) => onOpenSource({ ...item, doc_id: docId, page, bbox })} />
    )}
    {tableCell && (
      <div className="review-center__proposal">
        <p><strong>{t('review.tableCell')}</strong> {tableCell.text || '—'}</p>
        <p><strong>{t('review.tableCellPosition')}</strong> r{(tableCell.row ?? 0) + 1} · c{(tableCell.column ?? 0) + 1}</p>
        <p><strong>{t('review.tableCellConfidence')}</strong> {tableCell.confidence != null ? `${Math.round(tableCell.confidence * 100)}%` : '—'}{tableCell.source ? ` · ${tableCell.source}` : ''}</p>
      </div>
    )}
    {labels && Array.isArray(labels.ocr_labels) && labels.ocr_labels.length > 0 && <div><strong>{t('review.labelCandidates')}</strong><ul>{labels.ocr_labels.map(label => <li key={label}>{label}{label === labels.label_primary ? ' · ' + t('review.labelSuggested') : ''}</li>)}</ul></div>}
    {unbound && (
      <div>
        <strong>{t('review.unboundPick')}</strong>
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12, marginTop: 6 }}>
          {(unbound.candidates ?? []).map(candidate => (
            <ReviewCandidateCard
              key={candidate.mol_id}
              docId={item.doc_id ?? ''}
              libraryRoot={libraryRoot}
              candidate={candidate}
              onOpenPdf={(page, bbox) => onOpenSource({ ...item, page, bbox })}
            />
          ))}
        </div>
      </div>
    )}
    {aiProposal && (
      <div className="review-center__proposal">
        <p><strong>{t('review.aiProposal.target', { kind: aiProposal.target_kind, id: aiProposal.target_id })}</strong></p>
        <p><strong>{t('review.aiProposal.field')}</strong> {aiProposal.field || 'name'}</p>
        <p><strong>{t('review.aiProposal.before')}</strong><br />{display(aiPayload?.before_actual) || '—'}</p>
        <p><strong>{t('review.aiProposal.after')}</strong><br />{display(aiProposal.after)}</p>
        {aiProposal.rationale && <p><strong>{t('review.aiProposal.rationale')}</strong><br />{aiProposal.rationale}</p>}
      </div>
    )}
    {item.smiles && <p><strong>SMILES</strong><br />{item.smiles}</p>}
    {item.reasons.length > 0 && <p><strong>{t('review.reasons')}</strong><br />{item.reasons.join(' · ')}</p>}
    {item.context_text && <div><strong>{t('review.context')}</strong><pre>{item.context_text}</pre></div>}
    <div><strong>{t('review.history')}</strong>{history.length === 0 ? <p className="review-center__detail-meta">{t('review.noHistory')}</p> : <ul>{history.map((entry, index) => <li key={index}>{display(entry.action)} · {display(entry.created_at)}{entry.reason ? ` · ${display(entry.reason)}` : ''}</li>)}</ul>}</div>
  </section>
}