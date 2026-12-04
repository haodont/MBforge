/**
 * library.ts — `cropImageUrl` / `fetchPatentFacts` (covered functions at top).
 *
 * Protects the URL builder that must survive Windows paths / non-ASCII
 * rel_paths without breaking the query string, and the missing-artifact read
 * that must stay an empty state rather than a load error.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { cropImageUrl, fetchPatentFacts } from '../library'

describe('cropImageUrl', () => {
  it('encodes Windows library roots and non-ASCII rel_paths into one query string', () => {
    const url = cropImageUrl('doc1', 'page_0001_mol_0002.png', 'C:\\MBForge\\lib')
    expect(url).toBe(
      '/api/v1/library/documents/doc1/crop?library_root=C%3A%5CMBForge%5Clib&rel_path=page_0001_mol_0002.png'
    )
    expect(url.split('?').length).toBe(2)
    // Trailing backslash and CJK path segments must round-trip through encoding.
    expect(cropImageUrl('doc-1', 'crop.png', 'D:\\Users\\某\\lib\\'))
      .toContain('library_root=D%3A%5CUsers%5C%E6%9F%90%5Clib%5C')
    expect(cropImageUrl('doc1', '图 1.png', 'C:\\lib')).toContain('rel_path=%E5%9B%BE+1.png')
    // The backend namespace prefix is preserved when an API base is configured.
    expect(cropImageUrl('doc1', 'crop.png', 'C:\\lib').startsWith('/api/v1/library/documents/')).toBe(true)
  })
})

describe('fetchPatentFacts', () => {
  const originalFetch = globalThis.fetch
  const fetchMock = vi.fn<typeof globalThis.fetch>()

  beforeEach(() => {
    fetchMock.mockReset()
    globalThis.fetch = fetchMock
  })
  afterEach(() => {
    globalThis.fetch = originalFetch
  })

  it('reads a missing artifact as the not-analyzed empty state and keeps real failures', async () => {
    // Patent analysis is on demand: an un-analyzed document answers 404. That
    // must not become a load error (or a retried request) in the viewer.
    fetchMock.mockResolvedValueOnce(new Response(JSON.stringify({
      success: false,
      error: 'patent_facts.json not found for doc-1',
      error_code: 'not_found',
      severity: 'error',
    }), { status: 404, statusText: 'Not Found', headers: { 'Content-Type': 'application/json' } }))

    await expect(fetchPatentFacts('doc-1', 'C:\\lib')).resolves.toEqual({ ok: true, data: null })

    fetchMock.mockResolvedValueOnce(new Response(JSON.stringify({
      success: false, error: 'disk full', error_code: 'internal_error', severity: 'fatal',
    }), { status: 500, statusText: 'Internal Server Error', headers: { 'Content-Type': 'application/json' } }))

    const failed = await fetchPatentFacts('doc-1', 'C:\\lib')
    expect(failed.ok).toBe(false)
  })
})