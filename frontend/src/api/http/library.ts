/** Library API — unified document library. */

import { apiUrl, httpFetch, httpGet, httpGetText, httpPost, invokeWithError } from './_utils'
import { AppError, ErrorCode } from '@/utils/errors'

// ── Types ───────────────────────────────────────────

export interface DocumentInfo {
  doc_id: string
  title: string
  file_name: string
  page_count: number
  status: string
  created_at: string
  language: string
  has_text_layer: boolean | null
  family_of: string
  family_keys: string
}

/** What `POST /library/documents/import` returns for one uploaded PDF. */
export interface ImportedDocument {
  doc_id: string
  title: string
  file_name: string
  status: string
  /** Null when `ingest.auto_enqueue_on_import` is disabled or enqueueing failed. */
  job_id: string | null
}

export interface DocumentEvidenceItem {
  evidence_id: string
  doc_id: string
  page: number
  bbox: [number, number, number, number]
  raw_text: string
  kind: string
  category: string
  /**
   * Paragraph this row belongs to (empty when the row is not in one), the
   * patent's own paragraph number (null when unnumbered), and whether this row
   * contributed the paragraph's first fragment. A paragraph split across a page
   * break shares one paragraph_id; its later rows carry paragraph_start=false.
   */
  paragraph_id: string
  paragraph_number: string | null
  paragraph_start: boolean
  /** Line index inside the paragraph, and that line's left-edge depth. */
  paragraph_line: number
  indent_level: number
}

export interface EvidenceLocation {
  evidence_id: string
  doc_id: string
  page: number
  bbox: [number, number, number, number]
  kind: string
  category: string
}

export interface PatentFactsSection {
  section_id: string
  title: string
  kind: string
  page_start: number
  page_end: number
  evidence_ids: string[]
}

export interface PatentFactsName {
  name_id: string
  label_key: string
  label_raw: string
  name_raw: string
  name_clean: string
  page: number | null
  evidence_ids: string[]
  attribution: 'resolved' | 'unresolved'
}

export interface PatentFactsCharacterization {
  characterization_id: string
  technique: 'nmr' | 'ms' | 'elemental'
  raw_text: string
  label_key: string
  page: number | null
  evidence_ids: string[]
  attribution: 'resolved' | 'unresolved'
}

export interface PatentFactsSynthesisStep {
  step_no: number
  text: string
  evidence_ids: string[]
}

export interface PatentFactsSynthesisRoute {
  route_id: string
  section_id: string
  kind: string
  title: string
  label_raw: string
  label_key: string
  product_label: string
  page_start: number | null
  page_end: number | null
  evidence_ids: string[]
  steps: PatentFactsSynthesisStep[]
  step_count: number
  yield_raw: string
  method_note: string
  attribution: 'resolved' | 'unresolved'
}

export interface PatentFactsEntry {
  entry_id: string
  label_raw: string
  label_key: string
  entry_role: string
  name_raw: string
  section_id: string
  entity_id: string | null
  structure_status: string
  extraction_status: string
  linking_status: string
  review_status: string
  evidence_ids: string[]
}

export interface PatentFactsMeasurement {
  measurement_id: string
  doc_id: string
  compound_entry_id: string | null
  assay_method_id: string | null
  mol_id: string | null
  metric: string | null
  linking_status: string
  value: {
    raw_text: string
    operator: string
    original_value: number | null
    original_unit: string
    canonical_value: number | null
    canonical_unit: string
    qualitative_value: string
  }
  evidence_ids: string[]
  provenance: Record<string, unknown>
}

export interface PatentFactsAssayMethod {
  assay_method_id: string
  doc_id: string
  target: string | null
  system: string | null
  endpoint: string | null
  assay_type: string | null
  conditions: Record<string, unknown>
  raw_text: string
  section_id: string
  page_start: number
  page_end: number
  evidence_ids: string[]
}

export interface PatentFactsExample {
  example_idx: number
  page_num: number
  heading: string
  labels: string[]
  evidence_ids: string[]
}

export interface PatentFactsIssue {
  code?: string
  message?: string
  severity?: string
  evidence_ids?: string[]
  related_fact_id?: string | null
}

export interface PatentFactsArtifact {
  doc_id: string
  revision?: number
  projection_status?: 'current' | 'pending' | 'legacy' | null
  sections: PatentFactsSection[]
  entries: PatentFactsEntry[]
  /** Printed chemistry names for a designation (verbsatim, never derived). */
  names?: PatentFactsName[]
  /** Printed spectra / elemental lines, verbatim, with their owner. */
  characterizations?: PatentFactsCharacterization[]
  /** Preparation routes: verbatim steps, the printed yield, the section's pages. */
  synthesis_steps: PatentFactsSynthesisRoute[]
  assay_methods: PatentFactsAssayMethod[]
  examples: PatentFactsExample[]
  measurements: PatentFactsMeasurement[]
  issues: PatentFactsIssue[]
  stats: Record<string, unknown>
  analysis_status?: 'disabled' | 'succeeded' | 'fallback'
  extraction_mode?: 'deterministic' | 'hybrid'
}

export interface LibraryStatus {
  configured: boolean
  root: string
  doc_count: number
}

// ── Status ──────────────────────────────────────────

export async function getLibraryStatus(): Promise<LibraryStatus> {
  return invokeWithError(() => httpGet<LibraryStatus>('/api/v1/library/status'))
}

// ── Documents ───────────────────────────────────────

export async function listDocuments(): Promise<{ documents: DocumentInfo[] }> {
  return invokeWithError(() =>
    httpPost('/api/v1/library/documents', {})
  )
}

/**
 * Delete documents: stored PDF, artifacts, SQL rows and their jobs.
 *
 * Irreversible — the readings a document owns go with it. The caller confirms
 * with the person first; a live job is cancelled server-side before the rows
 * are removed.
 */
export async function deleteDocuments(
  docIds: string[],
  libraryRoot: string,
): Promise<{ deleted: number; doc_ids: string[] }> {
  return invokeWithError(
    () => httpPost('/api/v1/library/documents/delete', {
      library_root: libraryRoot,
      doc_ids: docIds,
    }),
    ErrorCode.Unknown,
  )
}

/**
 * Upload a PDF into the active library and queue its first pipeline run.
 *
 * The browser holds the bytes, so this is a multipart POST rather than a
 * capability invoke; the agent's `import_pdf` capability imports an existing
 * library path instead. The backend owns validation, content addressing and the
 * enqueue decision (`ingest.auto_enqueue_on_import`).
 */
export async function importDocument(
  file: File,
  libraryRoot: string,
  title = '',
): Promise<ImportedDocument> {
  const form = new FormData()
  form.append('file', file)
  form.append('library_root', libraryRoot)
  if (title) form.append('title', title)
  return invokeWithError(
    () => httpFetch<ImportedDocument>('/api/v1/library/documents/import', {
      method: 'POST',
      body: form,
    }),
    ErrorCode.Unknown,
  )
}

// ── Pipeline artifacts (used by DocumentViewer) ───────────

function artifactUrl(path: string, libraryRoot: string, extraParams?: Record<string, string>): string {
  const params = new URLSearchParams({ library_root: libraryRoot })
  if (extraParams) {
    for (const [k, v] of Object.entries(extraParams)) {
      params.set(k, v)
    }
  }
  return apiUrl(`/api/v1/library${path}?${params.toString()}`)
}

export async function fetchDocumentMarkdown(
  docId: string,
  libraryRoot: string
): Promise<{ ok: true; text: string } | { ok: false; error: string }> {
  try {
    const text = await httpGetText(artifactUrl(`/documents/${encodeURIComponent(docId)}/markdown`, libraryRoot))
    return { ok: true, text }
  } catch (e) {
    return { ok: false, error: e instanceof Error ? e.message : String(e) }
  }
}

export async function fetchPatentFacts(
  docId: string,
  libraryRoot: string
): Promise<{ ok: true; data: PatentFactsArtifact | null } | { ok: false; error: string }> {
  try {
    const data = await httpGet<PatentFactsArtifact>(artifactUrl(`/documents/${encodeURIComponent(docId)}/patent-facts`, libraryRoot))
    return { ok: true, data }
  } catch (e) {
    // Patent analysis runs on demand, so a document that has not been analyzed
    // yet legitimately has no facts. That is an empty state, not a load
    // failure: callers show the "not analyzed" pane and must not retry a 404.
    if (e instanceof AppError && e.context?.http_status === 404) return { ok: true, data: null }
    return { ok: false, error: e instanceof Error ? e.message : String(e) }
  }
}

export async function fetchDocumentEvidence(
  docId: string,
  page: number,
  libraryRoot: string
): Promise<{ ok: true; data: DocumentEvidenceItem[] } | { ok: false; error: string }> {
  try {
    const data = await httpGet<DocumentEvidenceItem[]>(
      artifactUrl(
        `/documents/${encodeURIComponent(docId)}/evidence`,
        libraryRoot,
        { page: String(page) },
      )
    )
    return { ok: true, data }
  } catch (e) {
    return { ok: false, error: e instanceof Error ? e.message : String(e) }
  }
}

export function cropImageUrl(docId: string, relPath: string, libraryRoot: string): string {
  return artifactUrl(
    `/documents/${encodeURIComponent(docId)}/crop`,
    libraryRoot,
    { rel_path: relPath }
  )
}

export async function resolveDocumentEvidence(docId: string, evidenceId: string, libraryRoot: string): Promise<DocumentEvidenceItem> {
  return httpGet<DocumentEvidenceItem>(artifactUrl(`/documents/${encodeURIComponent(docId)}/evidence/${encodeURIComponent(evidenceId)}`, libraryRoot))
}

/**
 * Resolve a bare evidence id to its document page region.
 *
 * The agent cites with a short `/e/<evidence_id>` link that carries no document,
 * page or bbox; the viewer asks here instead of trusting a long URL.
 */
export async function getEvidenceLocation(evidenceId: string, libraryRoot: string): Promise<EvidenceLocation> {
  return httpGet<EvidenceLocation>(artifactUrl(`/evidence/${encodeURIComponent(evidenceId)}`, libraryRoot))
}