/** Chem reads the display surfaces need: SMILES validation, descriptors, SVG. */

import { httpPost, invokeWithError } from './_utils'
import { ErrorCode } from '@/utils/errors'

interface SmilesValidation {
  valid: boolean
  canonical_smiles: string | null
  error: string | null
}

async function requestSmilesValidation(smiles: string): Promise<SmilesValidation> {
  const responses = await invokeWithError(
    () => httpPost<SmilesValidation[]>('/api/v1/chem/validate-smiles', { smiles }),
    ErrorCode.ApiError,
  )
  if (responses.length !== 1) {
    throw new Error('SMILES validation returned an unexpected result count')
  }
  return responses[0]
}

export interface ValidationIssue {
  code: string
  message: string
  severity: 'error' | 'warning'
}

export interface ValidateResponse {
  valid: boolean
  canonical_smiles: string | null
  issues: ValidationIssue[]
}

export async function validateSmiles(smiles: string): Promise<ValidateResponse> {
  const raw = await requestSmilesValidation(smiles)
  if (raw.valid) {
    return { valid: true, canonical_smiles: raw.canonical_smiles, issues: [] }
  }
  const message = raw.error ?? 'SMILES 解析失败'
  return {
    valid: false,
    canonical_smiles: raw.canonical_smiles,
    issues: [{ code: 'SYNTAX', severity: 'error', message }],
  }
}

// ============================================================================
// 化学描述符
// ============================================================================

// Chem endpoints (here: /chem/properties) return `{success, result}` envelopes;
// unwrap locally so callers receive the bare value.
// See frontend/src/api/http/chem.ts for the shared convention.
type ChemEnvelope = { success: boolean; error?: string } & Record<string, unknown>
function unwrapChem<T>(raw: unknown, extract: (e: ChemEnvelope) => T): T {
  const env = raw as Record<string, unknown> | null
  if (env && typeof env === 'object' && env.success === true) {
    return extract(env as ChemEnvelope)
  }
  if (env && typeof env === 'object' && env.success === false) {
    throw new Error(typeof env.error === 'string' ? env.error : 'chem request failed')
  }
  return raw as T
}

export interface ChemDescriptors {
  molecular_weight: number
  logp: number
  tpsa: number
  hba: number
  hbd: number
  rotatable_bonds: number
  formula: string
}

export async function chemDescriptors(smiles: string): Promise<ChemDescriptors> {
  const raw = await invokeWithError(
    () => httpPost<unknown>('/api/v1/chem/properties', { smiles }),
    ErrorCode.ApiError,
  )
  return unwrapChem(raw, e => e.properties as ChemDescriptors)
}

/** Render SMILES locally with RDKit; supports Markush wildcard atoms such as `*`. */
export async function smilesToRdkitSvg(
  smiles: string,
  width = 360,
  height = 240,
): Promise<string> {
  const raw = await invokeWithError(
    () => httpPost<unknown>('/api/v1/chem/smiles-to-image', { smiles, width, height }),
    ErrorCode.ApiError,
  )
  return unwrapChem(raw, e => e.svg as string)
}

