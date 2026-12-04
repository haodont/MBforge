/** HTTP client for the unified human-review queue. */

import { httpGet, httpPost, invokeWithError } from './_utils'
import { ErrorCode } from '@/utils/errors'

export type ReviewKind =
  | 'low_conf_molecule'
  | 'review_required'
  | 'unparsable_smiles'
  | 'missing_evidence'
  | 'ambiguous_label'
  | 'smiles_correction'
  | 'ai_review'
  | 'designation_unbound'
  | 'table_cell_ocr'
export type ReviewStatus = 'pending' | 'confirmed' | 'rejected'
export type ReviewAction = 'confirm' | 'reject' | 'reopen'

export type ReviewBbox = [number | null, number | null, number | null, number | null]

/** One drawn structure a reviewer can bind a printed reading to. */
export interface DesignationUnboundCandidate {
  mol_id: string
  smiles: string
  name: string
  /** 1-based, matching the review item's own ``page``. */
  page: number | null
  /** PDF points, bottom-left origin. */
  bbox: ReviewBbox | null
  crop_relpath: string | null
}

/** A printed reading with no bound structure: the reviewer picks one candidate. */
export interface DesignationUnboundPayload {
  kind: 'designation_unbound'
  doc_id: string
  measurement_id: string
  designation: string
  metric: string | null
  value: unknown
  page: number | null
  section_id: string | null
  evidence_ids: string[]
  candidates: DesignationUnboundCandidate[]
}

/** Payload keyed by review kind — add/refine per kind as backend fields stabilize. */
export type ReviewPayload =
  | { kind: 'low_conf_molecule'; mol_id?: string; evidence?: unknown }
  | { kind: 'review_required'; reason?: string }
  | { kind: 'unparsable_smiles'; smiles?: string }
  | { kind: 'missing_evidence'; notes?: string }
  | { kind: 'table_cell_ocr'; evidence_id?: string; row?: number; column?: number; text?: string; confidence?: number }
  | { kind: 'ambiguous_label'; mol_id?: string; ocr_labels?: string[]; label_primary?: string }
  | DesignationUnboundPayload

export type ReviewNecessityLevel = 'blocking' | 'quality' | 'record_only'

/** Why an item is in the queue and what a decision changes in SAR output. */
export interface ReviewNecessity {
  level: ReviewNecessityLevel
  reason: string
  sar_effect: string
}

export interface ReviewQueueItem {
  id: string
  kind: ReviewKind
  doc_id: string | null
  page: number | null
  bbox: ReviewBbox | null
  crop_relpath: string | null
  smiles: string | null
  name: string | null
  confidence: number | null
  reasons: string[]
  context_text: string | null
  status: ReviewStatus
  payload: Record<string, unknown> & Partial<ReviewPayload>
  necessity: ReviewNecessity | null
  created_at: string | null
  resolved_at: string | null
}

export interface ReviewQueueResponse {
  items: ReviewQueueItem[]
  total: number
  page: number
  page_size: number
}

export interface ReviewStatsResponse {
  items: Array<{ kind: ReviewKind; status: ReviewStatus; count: number }>
  pending: number
}

export interface ReviewHistoryEntry {
  kind: ReviewKind
  status: ReviewStatus
  action: ReviewAction
  reason?: string | null
  created_at?: string | null
  [key: string]: unknown
}

export interface ReviewHistoryResponse {
  entity_type: string
  entity_id: string
  history: ReviewHistoryEntry[]
}

export interface ReviewDecisionResponse {
  updated: number
  skipped: number
  results: Array<Record<string, unknown>>
}

export interface ReviewDecisionInput {
  kind: ReviewKind
  itemId: string
  action: 'confirm' | 'reject'
  reason?: string
  choice?: string | null
}

function query(params: Record<string, string | number | undefined>): string {
  const values = Object.entries(params)
    .filter(([, value]) => value !== undefined && value !== '')
    .map(([key, value]) => `${encodeURIComponent(key)}=${encodeURIComponent(String(value))}`)
  return values.length ? `?${values.join('&')}` : ''
}

export async function reviewQueue(
  libraryRoot: string,
  filters: { kind?: ReviewKind; status?: ReviewStatus; docId?: string; page?: number; pageSize?: number } = {},
): Promise<ReviewQueueResponse> {
  return await invokeWithError(
    () => httpGet<ReviewQueueResponse>(`/api/v1/review/queue${query({
      library_root: libraryRoot,
      kind: filters.kind,
      status: filters.status,
      doc_id: filters.docId,
      page: filters.page ?? 1,
      page_size: filters.pageSize ?? 50,
    })}`),
    ErrorCode.MoleculeSearch,
  )
}

export async function reviewStats(libraryRoot: string): Promise<ReviewStatsResponse> {
  return await invokeWithError(
    () => httpGet<ReviewStatsResponse>(`/api/v1/review/stats${query({ library_root: libraryRoot })}`),
    ErrorCode.MoleculeSearch,
  )
}

export async function reviewItem(libraryRoot: string, kind: ReviewKind, id: string): Promise<ReviewQueueItem> {
  return await invokeWithError(
    () => httpGet<ReviewQueueItem>(`/api/v1/review/items/${encodeURIComponent(kind)}/${encodeURIComponent(id)}${query({ library_root: libraryRoot })}`),
    ErrorCode.MoleculeSearch,
  )
}

export async function reviewHistory(libraryRoot: string, entityId: string): Promise<ReviewHistoryResponse> {
  return await invokeWithError(
    () => httpGet<ReviewHistoryResponse>(`/api/v1/review/history${query({ library_root: libraryRoot, entity_id: entityId })}`),
    ErrorCode.MoleculeSearch,
  )
}

/** Record the reviewer's confirm/reject from the review center itself. */
export async function decideReview(
  libraryRoot: string,
  input: ReviewDecisionInput,
): Promise<ReviewDecisionResponse> {
  return await invokeWithError(
    () => httpPost<ReviewDecisionResponse>(
      `/api/v1/review/decide${query({ library_root: libraryRoot })}`,
      {
        kind: input.kind,
        item_id: input.itemId,
        action: input.action,
        reason: input.reason ?? '',
        choice: input.choice ?? null,
      },
    ),
    ErrorCode.Unknown,
  )
}
