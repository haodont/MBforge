import type { ReactNode } from 'react'
import type { MoleculeRecord } from '@/types'
import FormField from './FormField'

interface Props {
  record: MoleculeRecord
  evidence: ReactNode
}

/** The stored molecule record as text. Corrections run from the conversation. */
export default function MoleculeRecordView({ record, evidence }: Props) {
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ fontSize: '16px', fontWeight: 600 }}>{record.name || record.mol_id}</div>

      {evidence}

      <FormField label="名称">{record.name || '—'}</FormField>
      <FormField label="E-SMILES">{record.esmiles || '—'}</FormField>

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: 10 }}>
        <FormField label="活性">{record.activity?.toString() ?? '—'}</FormField>
        <FormField label="活性类型">{record.activity_type || '—'}</FormField>
        <FormField label="单位">{record.units || '—'}</FormField>
      </div>

      <FormField label="状态">{record.status}</FormField>
    </div>
  )
}