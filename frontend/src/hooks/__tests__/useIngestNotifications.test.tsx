/**
 * Covers `useIngestNotifications` (../useIngestNotifications): a job that
 * settles in the backend surfaces a bottom-right toast exactly once and makes
 * the Tasks page + every derived view refetch, wherever the user is.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { renderHook, waitFor } from '@testing-library/react'

vi.mock('@/api/query/hooks/useIngestQueue', () => ({
  useIngestQueue: vi.fn(),
}))

vi.mock('@/components/ui/Toast', () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn(), fatal: vi.fn() },
}))

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, options?: { name?: string }) => `${key}:${options?.name ?? ''}`,
  }),
}))

import { useIngestQueue } from '@/api/query/hooks/useIngestQueue'
import { toast } from '@/components/ui/Toast'
import { queryClient } from '@/api/query/client'
import { queryKeys } from '@/api/query/keys'
import { useIngestNotifications } from '../useIngestNotifications'
import type { IngestTask } from '@/api/http/ingest_queue'

function task(status: IngestTask['status']): IngestTask {
  return {
    id: 'job-1',
    job_id: 'job-1',
    doc_id: 'doc1',
    file_path: 'doc1.pdf',
    stage: 'patent',
    status,
    error: null,
    retry_count: 0,
    created_at: 1,
    updated_at: 2,
    started_at: 1,
    file_size_bytes: null,
    priority: 0,
    stage_statuses: {},
  }
}

function mockQueue(status: IngestTask['status']): void {
  vi.mocked(useIngestQueue).mockReturnValue({
    data: [task(status)],
    isLoading: false,
    isError: false,
  } as unknown as ReturnType<typeof useIngestQueue>)
}

describe('useIngestNotifications', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('toasts once and refreshes the task interface when a job finishes', async () => {
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    mockQueue('processing')
    const { rerender } = renderHook(() => useIngestNotifications('/lib'))

    // The baseline observation is not a notification.
    expect(toast.success).not.toHaveBeenCalled()

    mockQueue('done')
    rerender()

    await waitFor(() =>
      expect(toast.success).toHaveBeenCalledWith('queue.notifyDone:doc1', {
        duration: 5000,
      }),
    )
    const invalidated = invalidate.mock.calls.map(([filters]) => filters?.queryKey)
    expect(invalidated).toEqual(
      expect.arrayContaining([
        queryKeys.ingest.all,
        queryKeys.documents.all,
        queryKeys.molecules.all,
        queryKeys.review.all,
      ]),
    )

    // A second render with the same settled status must not toast again.
    rerender()
    expect(toast.success).toHaveBeenCalledTimes(1)
    invalidate.mockRestore()
  })

  it('reports a failed job with an error toast', async () => {
    mockQueue('processing')
    const { rerender } = renderHook(() => useIngestNotifications('/lib'))

    mockQueue('failed')
    rerender()

    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith('queue.notifyFailed:doc1', {
        duration: 5000,
      }),
    )
  })
})
