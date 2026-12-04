/** models.dev catalog queries for the model editor. */

import { useQuery } from '@tanstack/react-query'
import { getLlmCatalog, getLlmProviderCatalog } from '../../http/settings'
import { queryKeys } from '../keys'

export function useLlmCatalog(enabled: boolean) {
  return useQuery({
    queryKey: queryKeys.settings.catalog(),
    queryFn: getLlmCatalog,
    enabled,
    staleTime: 5 * 60_000,
  })
}

export function useLlmProviderCatalog(providerId: string | null) {
  return useQuery({
    queryKey: queryKeys.settings.provider(providerId ?? ''),
    queryFn: () => getLlmProviderCatalog(providerId as string),
    enabled: Boolean(providerId),
    staleTime: 5 * 60_000,
  })
}
