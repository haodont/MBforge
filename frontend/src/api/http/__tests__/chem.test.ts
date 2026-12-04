/**
 * molecule_chem.ts — `validateSmiles` (covered function at top).
 *
 * One usage test: the SMILES validation contract — a one-item array envelope,
 * the guard against an unexpected result count, and the mapping of a failed
 * validation into the `{valid, canonical_smiles, issues}` shape the UI consumes.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'

vi.mock('../_utils', () => ({
  httpPost: vi.fn(),
  invokeWithError: vi.fn((_fn: () => Promise<unknown>) => _fn()),
}))

import { httpPost } from '../_utils'
import { validateSmiles } from '../molecule'

const mockHttpPost = vi.mocked(httpPost)

describe('chem API (HTTP chematic)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('unwraps the one-item validation array and maps failures to ValidationIssues', async () => {
    mockHttpPost.mockResolvedValue([{ valid: true, canonical_smiles: 'CCO', error: null }])
    await expect(validateSmiles('CCO')).resolves.toEqual({
      valid: true,
      canonical_smiles: 'CCO',
      issues: [],
    })
    expect(httpPost).toHaveBeenCalledWith('/api/v1/chem/validate-smiles', { smiles: 'CCO' })

    // A malformed SMILES becomes a SYNTAX issue carrying the backend's message.
    mockHttpPost.mockResolvedValue([
      { valid: false, canonical_smiles: null, error: 'SMILES parse failed: UnexpectedEnd' },
    ])
    await expect(validateSmiles('XYZ[')).resolves.toEqual({
      valid: false,
      canonical_smiles: null,
      issues: [{ code: 'SYNTAX', severity: 'error', message: 'SMILES parse failed: UnexpectedEnd' }],
    })

    // A response that is not exactly one item must fail loudly, not silently
    // pick a half-parsed result.
    mockHttpPost.mockResolvedValue([
      { valid: true, canonical_smiles: 'CCO', error: null },
      { valid: true, canonical_smiles: 'CCO', error: null },
    ])
    await expect(validateSmiles('CCO')).rejects.toThrow('unexpected result count')
  })
})