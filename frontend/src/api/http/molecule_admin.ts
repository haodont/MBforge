/** Molecule library read API. Writes run through capabilities from the conversation. */

import { httpPost, invokeWithError } from './_utils'
import { ErrorCode } from '@/utils/errors'
import type { MoleculeRecord } from '@/types'

/** 按 mol_id 查询单条分子。 */
export async function molAdminGet(
  libraryRoot: string,
  molId: string,
): Promise<MoleculeRecord | null> {
  const resp = await invokeWithError(
    () => httpPost<{ success: boolean; molecule?: MoleculeRecord }>(
      '/api/v1/molecule/get',
      { library_root: libraryRoot, mol_id: molId },
    ),
    ErrorCode.MoleculeSearch,
  )
  return resp.success && resp.molecule ? resp.molecule : null
}

/** 分页列举（可选 source_type / status 过滤）。 */
export interface MoleculeListPage {
  items: MoleculeRecord[]
  total: number
  matching_ids: string[]
  source_types: string[]
  source_docs: string[]
}

export interface MoleculeListParams {
  page: number
  pageSize: number
  status?: string
  sourceType?: string
  sourceDoc?: string
  activityPresence?: 'all' | 'present' | 'missing'
  activityMin?: number | null
  activityMax?: number | null
  query?: string
  sortField?: 'name' | 'activity' | 'status' | 'created_at'
  sortDirection?: 'asc' | 'desc'
}

/** Server-side paginated list with filters and sorting. */
export async function molAdminListPage(
  libraryRoot: string,
  params: MoleculeListParams,
): Promise<MoleculeListPage> {
  return invokeWithError(
    () => httpPost<MoleculeListPage>('/api/v1/molecule/list', {
      library_root: libraryRoot,
      page: params.page,
      page_size: params.pageSize,
      status: params.status ?? '',
      source_type: params.sourceType ?? '',
      source_doc: params.sourceDoc ?? '',
      activity_presence: params.activityPresence ?? 'all',
      activity_min: params.activityMin ?? null,
      activity_max: params.activityMax ?? null,
      query: params.query ?? '',
      sort_field: params.sortField ?? 'created_at',
      sort_direction: params.sortDirection ?? 'desc',
    }),
    ErrorCode.MoleculeSearch,
  )
}