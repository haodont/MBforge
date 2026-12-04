/** React Query hook for the document list. */

import { useQuery } from '@tanstack/react-query'
import { listDocuments } from '../../http/library'
import { queryKeys } from '../keys'

/**
 * List documents in the library.
 *
 * Imports are backend operations, so the list is refreshed by the
 * pipeline-outcome notifications; a delete invalidates the list explicitly.
 */
export function useDocuments() {
  return useQuery({
    queryKey: queryKeys.documents.list(),
    queryFn: () => listDocuments(),
  })
}