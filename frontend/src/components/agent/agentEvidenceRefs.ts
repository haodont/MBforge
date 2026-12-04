/** Evidence ids read out of a raw capability payload (plan §5, §16).
 *
 *  This is the ONE place the frontend knows which field names a capability happens
 *  to use. The transport forwards `tool_result.payload` whole and uninterpreted —
 *  a server-side extraction would need a per-capability map, which §4 constraint 1
 *  rejects — so that display knowledge lands here instead of in every row renderer.
 *
 *  No chemistry or patent judgement happens in this file: it matches key names and
 *  id shapes, nothing else. Three payload shapes carry an id today: the
 *  `evidence_locations[]` a table capability publishes, the per-row
 *  `evidence_ids` / `structure_evidence_id` halves `analyze_series` returns, and the
 *  agent's own `evidenceIndex` mirror of the first.
 *
 *  A 2-character session handle (`ref: "e7"`) is NOT citable here: it resolves only
 *  through that session's handle map, so an unexpanded handle stays literal text.
 */

/** One citable region, with whatever page hint the payload happened to carry. */
export interface EvidenceRef {
  id: string
  page: number | null
  docId: string | null
}

/** The id shape the store mints (`foundation/ids.stable_id`): a 32-char hex digest. */
const EVIDENCE_ID_SHAPE = /^[0-9a-f]{8,64}$/i

const ID_KEYS = new Set(['evidence_id', 'structure_evidence_id'])
const LIST_KEYS = new Set(['evidence_ids'])
/** Keys that hold a page number, in the order the capabilities print them. */
const PAGE_KEYS = ['page', 'page_num', 'structure_page'] as const
/** Payload keys that already pair each id with its document and page. */
const EXPLICIT_LIST_KEYS = ['evidence_locations', 'evidenceIndex'] as const

/** Walk bounds: a `truncated` payload can still be large, and a chip list longer
 *  than this is noise rather than a citation index. */
const MAX_DEPTH = 4
const MAX_NODES = 400
const MAX_REFS = 24

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

/** An id must read as a stored key: hex, bounded length, never a locator. */
export function isEvidenceId(value: unknown): value is string {
  return typeof value === 'string' && EVIDENCE_ID_SHAPE.test(value)
}

function readPage(record: Record<string, unknown>): number | null {
  for (const key of PAGE_KEYS) {
    const value = record[key]
    if (typeof value === 'number' && Number.isFinite(value) && value > 0) {
      return Math.trunc(value)
    }
  }
  return null
}

function readDocId(record: Record<string, unknown>): string | null {
  const value = record.doc_id ?? record.docId
  return typeof value === 'string' && value.length > 0 ? value : null
}

/** An explicit index row, in either keying the producers use today. */
function readExplicitRow(row: unknown): EvidenceRef | null {
  if (!isRecord(row)) return null
  const id = isEvidenceId(row.evidence_id)
    ? row.evidence_id
    : isEvidenceId(row.id)
      ? row.id
      : null
  if (id === null) return null
  return { id, page: readPage(row), docId: readDocId(row) }
}

/**
 * Collect every citable evidence id in a payload, in first-seen order.
 *
 * A payload that publishes an explicit location list has already resolved the
 * document and page for each id, so those rows answer on their own and the walk
 * stops there; otherwise ids are gathered from the per-row fields by recursion.
 */
export function extractEvidenceRefs(payload: unknown): EvidenceRef[] {
  const refs = new Map<string, EvidenceRef>()
  let nodes = 0

  const remember = (ref: EvidenceRef): void => {
    if (refs.size >= MAX_REFS || refs.has(ref.id)) return
    refs.set(ref.id, ref)
  }

  if (isRecord(payload)) {
    for (const key of EXPLICIT_LIST_KEYS) {
      const value = payload[key]
      if (!Array.isArray(value)) continue
      const rows = value.map(readExplicitRow).filter((row): row is EvidenceRef => row !== null)
      if (rows.length === 0) continue
      for (const row of rows) remember(row)
      return [...refs.values()]
    }
  }

  const walk = (value: unknown, depth: number, inheritedDocId: string | null): void => {
    if (refs.size >= MAX_REFS || nodes++ >= MAX_NODES) return
    if (Array.isArray(value)) {
      for (const item of value) {
        if (refs.size >= MAX_REFS || nodes >= MAX_NODES) return
        walk(item, depth + 1, inheritedDocId)
      }
      return
    }
    if (!isRecord(value) || depth > MAX_DEPTH) return

    const docId = readDocId(value) ?? inheritedDocId
    const page = readPage(value)
    for (const [key, child] of Object.entries(value)) {
      if (refs.size >= MAX_REFS || nodes >= MAX_NODES) return
      if (ID_KEYS.has(key)) {
        if (isEvidenceId(child)) remember({ id: child, page, docId })
        continue
      }
      if (LIST_KEYS.has(key)) {
        if (!Array.isArray(child)) continue
        for (const item of child) {
          if (isEvidenceId(item)) remember({ id: item, page, docId })
        }
        continue
      }
      walk(child, depth + 1, docId)
    }
  }

  walk(payload, 0, null)
  return [...refs.values()]
}

/** The ids alone, for a transcript row that stores a flat citation list. */
export function extractEvidenceIds(payload: unknown): string[] {
  return extractEvidenceRefs(payload).map((ref) => ref.id)
}

/** Short display form of an id, matching how the agent cites it (`e7ab…`). */
export function formatEvidenceId(id: string): string {
  return id.length <= 8 ? id : `${id.slice(0, 4)}…`
}
