/**
 * molecule_admin.ts — molecule read HTTP wrappers (covered module at top).
 *
 * One usage test over the mocked `_utils` boundary: it protects the list
 * parameter normalisation the backend route requires and the single-record
 * envelope, where "not found" must read as null rather than an empty record.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'

vi.mock('../_utils', () => ({
  httpPost: vi.fn(),
  invokeWithError: vi.fn((_fn: () => Promise<unknown>) => _fn()),
}))

import { httpPost } from '../_utils'
import { molAdminGet, molAdminListPage } from '../molecule_admin'

const mockHttpPost = vi.mocked(httpPost)

const mockRecord = {
  mol_id: 'mol-1',
  esmiles: 'CCO',
  name: 'ethanol',
  source_doc: 'doc-1',
  source_type: 'patent',
  activity: null,
  activity_type: '',
  units: '',
  status: 'pending',
  properties: {},
  tags: [],
  notes: '',
  created_at: '2026-06-15T00:00:00Z',
}

describe('moleculeAdmin API', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('normalises list params and reads a missing record as null', async () => {
    mockHttpPost.mockResolvedValue({ items: [mockRecord], total: 1 })
    await expect(
      molAdminListPage('/project', { page: 2, pageSize: 10, status: 'pending', sourceType: 'patent' }),
    ).resolves.toMatchObject({ items: [mockRecord], total: 1 })
    expect(httpPost).toHaveBeenCalledWith('/api/v1/molecule/list', {
      library_root: '/project',
      page: 2,
      page_size: 10,
      status: 'pending',
      source_type: 'patent',
      source_doc: '',
      activity_presence: 'all',
      activity_min: null,
      activity_max: null,
      query: '',
      sort_field: 'created_at',
      sort_direction: 'desc',
    })

    // Absent filters must still send the empty-string defaults the route expects.
    mockHttpPost.mockResolvedValue({ items: [], total: 0 })
    await molAdminListPage('/project', { page: 1, pageSize: 5 })
    expect(httpPost).toHaveBeenLastCalledWith('/api/v1/molecule/list', {
      library_root: '/project',
      page: 1,
      page_size: 5,
      status: '',
      source_type: '',
      source_doc: '',
      activity_presence: 'all',
      activity_min: null,
      activity_max: null,
      query: '',
      sort_field: 'created_at',
      sort_direction: 'desc',
    })

    mockHttpPost.mockResolvedValue({ success: true, molecule: mockRecord })
    await expect(molAdminGet('/project', 'mol-1')).resolves.toEqual(mockRecord)
    mockHttpPost.mockResolvedValue({ success: false })
    await expect(molAdminGet('/project', 'missing')).resolves.toBeNull()
    mockHttpPost.mockRejectedValue(new Error('db locked'))
    await expect(molAdminGet('/project', 'mol-1')).rejects.toThrow('db locked')
  })
})