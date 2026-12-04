/** Read the saved model profiles for the Settings page. */

import { useQuery } from '@tanstack/react-query'
import { getLlmSettings } from '../../http/settings'
import { queryKeys } from '../keys'

export function useLlmSettings() {
  return useQuery({
    queryKey: queryKeys.settings.llm(),
    queryFn: getLlmSettings,
    staleTime: 0,
  })
}
