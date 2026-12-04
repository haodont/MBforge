/** React Query hook resolving a bare evidence id.
 *
 *  A citation the agent produces carries only an id: the document, page and bbox
 *  come from here, which is what makes a chip clickable without any locator ever
 *  being written by the model (plan §4 constraint 4).
 */

import { useQuery } from '@tanstack/react-query'

import { getEvidenceLocation } from '../../http/library'
import type { EvidenceLocation } from '../../http/library'
import { queryKeys } from '../keys'

/** Resolve one evidence id to the page region it points at. */
export function useEvidenceLocation(
  evidenceId: string | null,
  libraryRoot: string,
) {
  return useQuery<EvidenceLocation>({
    queryKey: queryKeys.library.evidence(libraryRoot, evidenceId ?? ''),
    queryFn: () => getEvidenceLocation(evidenceId as string, libraryRoot),
    enabled: Boolean(evidenceId) && Boolean(libraryRoot),
    staleTime: 60_000,
  })
}
