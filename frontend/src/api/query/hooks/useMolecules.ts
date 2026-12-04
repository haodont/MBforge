/** React Query hooks for the molecule library and chem reads. */

import { keepPreviousData, useQuery } from '@tanstack/react-query'

import { molAdminGet, molAdminListPage } from '@/api/http/molecule_admin'
import type { MoleculeListPage, MoleculeListParams } from '@/api/http/molecule_admin'
import { moleculeByLocation, moleculeCorrections } from '@/api/http/molecule_store'
import type { MoleculeCorrection, MoleculeLocationMatch } from '@/api/http/molecule_store'
import { chemDescriptors, smilesToRdkitSvg } from '@/api/http/molecule_chem'
import type { ChemDescriptors } from '@/api/http/molecule_chem'
import { queryKeys } from '../keys'
import type { MoleculeRecord } from '@/types'

/**
 * Server-side paginated, filtered, sorted molecule listing.
 *
 * Previous-page data is kept while the next page loads so the table does
 * not blank out between fetches.
 */
export function useMoleculePage(
  libraryRoot: string | null,
  params: MoleculeListParams,
) {
  return useQuery<MoleculeListPage>({
    queryKey: queryKeys.molecules.page(libraryRoot ?? '', params),
    queryFn: () => molAdminListPage(libraryRoot as string, params),
    enabled: Boolean(libraryRoot),
    placeholderData: keepPreviousData,
  })
}

/** A single molecule record by id. */
export function useMolecule(libraryRoot: string | null, molId: string | null) {
  return useQuery<MoleculeRecord | null>({
    queryKey: queryKeys.molecules.detail(libraryRoot ?? '', molId ?? ''),
    queryFn: () => molAdminGet(libraryRoot as string, molId as string),
    enabled: Boolean(libraryRoot && molId),
  })
}

/** Molecules whose structure sits at a given PDF location. */
export function useMoleculesByLocation(
  libraryRoot: string | null,
  docId: string | null,
  page: number,
  bbox: [number, number, number, number] | null,
) {
  return useQuery<MoleculeLocationMatch[]>({
    queryKey: queryKeys.molecules.byLocation(libraryRoot ?? '', docId ?? '', page, bbox),
    queryFn: () =>
      moleculeByLocation(
        libraryRoot as string,
        docId as string,
        page,
        bbox as [number, number, number, number],
      ),
    enabled: Boolean(libraryRoot && docId && bbox),
  })
}

/** Correction audit trail for one molecule. */
export function useMoleculeCorrections(
  libraryRoot: string | null,
  molId: string | null,
) {
  return useQuery<MoleculeCorrection[]>({
    queryKey: queryKeys.molecules.corrections(libraryRoot ?? '', molId ?? ''),
    queryFn: () => moleculeCorrections(libraryRoot as string, molId as string),
    enabled: Boolean(libraryRoot && molId),
  })
}

/** Physicochemical descriptors for a SMILES string. */
export function useChemDescriptors(smiles: string | null | undefined) {
  return useQuery<ChemDescriptors>({
    queryKey: queryKeys.molecules.descriptors(smiles ?? ''),
    queryFn: () => chemDescriptors(smiles as string),
    enabled: Boolean(smiles),
  })
}

/** Server-rendered RDKit structure image (an SVG string). */
export function useSmilesToRdkitSvg(
  smiles: string | null | undefined,
  width = 360,
  height = 240,
) {
  return useQuery<string>({
    queryKey: queryKeys.molecules.svg(smiles ?? '', width, height),
    queryFn: () => smilesToRdkitSvg(smiles as string, width, height),
    enabled: Boolean(smiles),
  })
}