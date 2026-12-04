/** Model profile settings — the human-owned write surface.
 *
 *  Reads never include a stored API key: `has_api_key` is the only hint. On an
 *  update, omit `api_key` to keep the saved value and send `""` to clear it.
 */

import { httpGet, httpPost } from './_utils'

export interface LlmProfile {
  id: string
  name: string
  provider: string
  model: string
  base_url: string
  has_api_key: boolean
  temperature: number
  top_p: number
  max_tokens: number | null
  request_timeout: number
  context_window: number
  active: boolean
}

export interface LlmSettings {
  profiles: LlmProfile[]
  active_id: string | null
  agent_reload?: string | null
}

export interface LlmProfileInput {
  name?: string
  provider?: string
  model: string
  base_url: string
  api_key?: string
  temperature?: number
  top_p?: number
  max_tokens?: number | null
  request_timeout?: number
  context_window?: number
}

export interface LlmTestInput {
  profile_id?: string
  provider?: string
  model: string
  base_url: string
  api_key?: string
  temperature?: number
  top_p?: number
  max_tokens?: number | null
  request_timeout?: number
  context_window?: number
}

export interface LlmTestResult {
  ok: boolean
  latency_ms: number
  message: string
}

const asBody = (input: object): Record<string, unknown> => ({ ...input })

export async function getLlmSettings(): Promise<LlmSettings> {
  return httpGet<LlmSettings>('/api/v1/settings/llm')
}

export async function createLlmProfile(input: LlmProfileInput): Promise<LlmSettings> {
  return httpPost<LlmSettings>('/api/v1/settings/llm/profiles', asBody(input))
}

export async function updateLlmProfile(
  profileId: string,
  input: Partial<LlmProfileInput>,
): Promise<LlmSettings> {
  return httpPost<LlmSettings>(
    `/api/v1/settings/llm/profiles/${encodeURIComponent(profileId)}`,
    asBody(input),
  )
}

export async function deleteLlmProfile(profileId: string): Promise<LlmSettings> {
  return httpPost<LlmSettings>(
    `/api/v1/settings/llm/profiles/${encodeURIComponent(profileId)}/delete`,
  )
}

export async function activateLlmProfile(profileId: string): Promise<LlmSettings> {
  return httpPost<LlmSettings>(
    `/api/v1/settings/llm/profiles/${encodeURIComponent(profileId)}/activate`,
  )
}

export async function testLlmProfile(input: LlmTestInput): Promise<LlmTestResult> {
  return httpPost<LlmTestResult>('/api/v1/settings/llm/test', asBody(input))
}

export interface CatalogProvider {
  id: string
  name: string
  api: string
  env: string[]
  doc: string
  compatible: boolean
  model_count: number
}

export interface CatalogModel {
  id: string
  name: string
  family: string
  context_window: number | null
  max_tokens: number | null
  tool_call: boolean
  reasoning: boolean
  attachment: boolean
  release_date: string
  modalities: Record<string, unknown>
}

export interface CatalogProviderList {
  providers: CatalogProvider[]
  fetched_at: number
  stale: boolean
  source: string
}

export interface CatalogProviderDetail {
  provider: CatalogProvider
  models: CatalogModel[]
  fetched_at: number
  stale: boolean
  source: string
}

export async function getLlmCatalog(): Promise<CatalogProviderList> {
  return httpGet<CatalogProviderList>('/api/v1/settings/llm/catalog')
}

export async function refreshLlmCatalog(): Promise<CatalogProviderList> {
  return httpPost<CatalogProviderList>('/api/v1/settings/llm/catalog/refresh')
}

export async function getLlmProviderCatalog(
  providerId: string,
): Promise<CatalogProviderDetail> {
  return httpGet<CatalogProviderDetail>(
    `/api/v1/settings/llm/catalog/${encodeURIComponent(providerId)}`,
  )
}
