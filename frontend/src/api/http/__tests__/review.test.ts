/**
 * review.ts — `decideReview` (covered function at top).
 *
 * Protects the review-center decision call: the route, the library scope and the
 * snake_case body the backend's `ReviewDecisionRequest` expects.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../_utils', () => ({
  httpGet: vi.fn(),
  httpPost: vi.fn(),
  invokeWithError: vi.fn((fn: () => Promise<unknown>) => fn()),
}))

import { httpPost } from '../_utils'
import { decideReview } from '../review'

const mockHttpPost = vi.mocked(httpPost)

describe('decideReview', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('posts one item decision with the library scope and the reviewer choice', async () => {
    mockHttpPost.mockResolvedValue({ updated: 1, skipped: 0, results: [] })

    await expect(
      decideReview('/library', {
        kind: 'designation_unbound',
        itemId: 'r-1',
        action: 'confirm',
        reason: 'the reading matches this drawing',
        choice: 'mol-7',
      }),
    ).resolves.toEqual({ updated: 1, skipped: 0, results: [] })

    expect(mockHttpPost).toHaveBeenCalledWith(
      '/api/v1/review/decide?library_root=%2Flibrary',
      {
        kind: 'designation_unbound',
        item_id: 'r-1',
        action: 'confirm',
        reason: 'the reading matches this drawing',
        choice: 'mol-7',
      },
    )
  })
})
