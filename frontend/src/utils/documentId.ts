/** Length of the legacy full-digest doc id. */
const LEGACY_DOC_ID_LENGTH = 64

/**
 * Show a doc_id as its quotable form.
 *
 * New documents are identified by the first eight hex characters of their
 * content hash, so the id is already short. A library created before that
 * change stores the full 64-character digest; it is displayed by its first
 * eight characters while the stored value keeps resolving.
 */
export function shortDocId(docId: string): string {
  return docId.length === LEGACY_DOC_ID_LENGTH ? docId.slice(0, 8) : docId
}

/** The human label for a document: its title, or the doc_id. */
export function documentLabel(document: {
  doc_id: string
  title?: string
}): string {
  return document.title?.trim() || shortDocId(document.doc_id)
}
