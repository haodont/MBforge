/**
 * useMoleculeLibrary.ts — molecule library hook (covered module at top).
 *
 * Protects the state transitions callers depend on: the mount fetch populating
 * data/metadata, and pagination/filter changes resetting the page and refetching.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { renderHook, waitFor, act } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { createElement, type ReactNode } from 'react'
import { useMoleculeLibrary } from '../useMoleculeLibrary'
import { createQueryClient } from '@/api/query/client'
import type { MoleculeRecord } from '@/types'

vi.mock('@/api/http/molecule_admin', () => ({
  molAdminListPage: vi.fn(),
}))

import { molAdminListPage } from '@/api/http/molecule_admin'

const mockList = vi.mocked(molAdminListPage)

const mockMolecule = {
  mol_id: 'm1',
  name: 'A',
  esmiles: 'C',
  status: 'confirmed',
  activity: 10,
  activity_type: 'IC50',
  units: 'nM',
  source_doc: 'doc1',
  source_type: 'text',
  properties: {},
  tags: [],
  notes: '',
  created_at: '2026-01-01',
}

const secondMolecule = { ...mockMolecule, mol_id: 'm2', name: 'B' }

function renderLibrary(root: string) {
  const client = createQueryClient()
  return renderHook(() => useMoleculeLibrary(root), {
    wrapper: ({ children }: { children: ReactNode }) =>
      createElement(QueryClientProvider, { client }, children),
  })
}

function page(items: MoleculeRecord[], total: number) {
  return {
    items,
    total,
    matching_ids: items.map((item) => item.mol_id),
    source_types: ['text'],
    source_docs: ['doc1'],
  }
}

describe('useMoleculeLibrary', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('loads on mount, then pages and refilters without losing the server total', async () => {
    mockList
      .mockResolvedValueOnce(page([mockMolecule, secondMolecule], 2))
      .mockResolvedValueOnce(page([mockMolecule], 2))
      .mockResolvedValueOnce(page([{ ...secondMolecule, activity: null }], 1))

    const { result } = renderLibrary('/project')

    expect(result.current.loading).toBe(true)
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(result.current.molecules).toEqual([mockMolecule, secondMolecule])
    expect(result.current.totalCount).toBe(2)
    expect(result.current.error).toBeNull()
    expect(result.current.sourceDocOptions).toEqual(['doc1'])

    act(() => {
      result.current.setPagination({ page: 1, pageSize: 1 })
    })
    await waitFor(() => expect(result.current.molecules).toHaveLength(1))

    // A filter change resets to page 1 and replaces the visible rows.
    act(() => {
      result.current.setFilters((previous) => ({
        ...previous,
        activityPresence: 'missing',
      }))
    })
    await waitFor(() => expect(result.current.totalCount).toBe(1))
    expect(result.current.molecules.map((item) => item.mol_id)).toEqual(['m2'])
    expect(result.current.pagination.page).toBe(1)
  })
})