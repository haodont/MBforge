/**
 * agentEvidenceRefs.ts — `extractEvidenceRefs` (covered function at top).
 *
 * Protects the one place the frontend reads ids out of an uninterpreted capability
 * payload (plan §4 constraint 1, §16): both halves of an `analyze_series` row must
 * surface (the drawn structure and each reading), an explicit `evidence_locations`
 * index must win over the recursion, and a look-alike string that is not a stored
 * evidence key must never become a clickable chip.
 */

import { describe, expect, it } from 'vitest'

import {
  extractEvidenceIds,
  extractEvidenceRefs,
  formatEvidenceId,
  isEvidenceId,
} from './agentEvidenceRefs'

const STRUCTURE = 'e7ab1c2d3e4f5061728394a5b6c7d8e9'
const READING = '0f1e2d3c4b5a69788796a5b4c3d2e1f0'
const DOC = '31fc28463eaa4b0c9d8e7f6a5b4c3d2e'

describe('extractEvidenceRefs', () => {
  it('takes both halves of an activity row and keeps its page hint', () => {
    const payload = {
      doc_id: DOC,
      table: '| Compound | IC50 |\n| 3a | 0.012 |',
      items: [
        {
          mol_id: 'mol-1',
          smiles: 'CC(=O)Oc1ccccc1C(=O)O',
          structure_evidence_id: STRUCTURE,
          structure_page: 12,
          activities: [
            { metric: 'IC50', value: 0.012, evidence_ids: [READING, READING] },
          ],
        },
      ],
    }
    const refs = extractEvidenceRefs(payload)
    expect(refs.map((ref) => ref.id)).toEqual([STRUCTURE, READING])
    expect(refs[0]).toEqual({ id: STRUCTURE, page: 12, docId: DOC })
    // The reading inherits the document but not the structure's page.
    expect(refs[1].page).toBeNull()
    expect(refs[1].docId).toBe(DOC)
    expect(extractEvidenceIds(payload)).toEqual([STRUCTURE, READING])
  })

  it('prefers an explicit evidence_locations index and stops there', () => {
    const payload = {
      evidence_locations: [
        { evidence_id: READING, doc_id: DOC, page: 7 },
        { evidence_id: STRUCTURE, doc_id: DOC, page: 12 },
      ],
      // A second copy inside the rows must not duplicate the chips.
      items: [{ evidence_ids: [READING], page: 99 }],
    }
    expect(extractEvidenceRefs(payload)).toEqual([
      { id: READING, page: 7, docId: DOC },
      { id: STRUCTURE, page: 12, docId: DOC },
    ])
  })

  it('refuses anything that is not a stored evidence key', () => {
    const payload = {
      // A fetch address, a session handle, a molecule id and prose numbers all
      // look like an id to a field-name-only scan.
      evidence_ids: ['storage/31fc/source.pdf', 'e7', 'mol-1', '12', STRUCTURE],
      evidence_id: 'https://example.com/e/0f1e2d3c4b5a69788796a5b4c3d2e1f0',
      structure_evidence_id: `${DOC.slice(0, 28)}zzzz`,
      note: 'cite as [[ev:e7]]',
    }
    expect(extractEvidenceRefs(payload).map((ref) => ref.id)).toEqual([STRUCTURE])
    expect(isEvidenceId('e7')).toBe(false)
    expect(isEvidenceId(STRUCTURE)).toBe(true)
    expect(extractEvidenceRefs(null)).toEqual([])
    expect(extractEvidenceRefs({ table: 'no ids here' })).toEqual([])
  })
})

describe('formatEvidenceId', () => {
  it('shortens an id the same way the CLI cites it', () => {
    expect(formatEvidenceId(STRUCTURE)).toBe('e7ab…')
    expect(formatEvidenceId('e7')).toBe('e7')
  })
})
