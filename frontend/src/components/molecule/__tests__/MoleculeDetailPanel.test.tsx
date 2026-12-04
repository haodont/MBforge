import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { QueryClientProvider } from '@tanstack/react-query'
import { createQueryClient } from '@/api/query/client'

vi.mock('react-i18next', () => ({
  initReactI18next: { type: '3rdParty', init: () => {} },
  useTranslation: () => ({
    t: (key: string, params?: Record<string, number>) => {
      if (typeof key !== 'string') return ''
      const dict: Record<string, string> = {
        'evidence.chainTitle': '证据链 · {{count}} 处',
        'evidence.structureComparison': '结构对照',
        'evidence.originalEvidence': '原始证据',
        'evidence.currentEsiles': '当前 E-SMILES 结构',
        'evidence.documentsCount': '{{count}} 篇文献',
        'evidence.showMore': '展开 {{count}} 篇文献',
        'evidence.showLess': '收起文献',
        'evidence.correctionHistory': '修正历史',
        'evidence.rdkitRenderError': 'RDKit 无法渲染此结构',
        'evidence.originalEvidenceAlt': '{{docId}} 原始分子图',
        'evidence.currentRdkitAlt': '当前 E-SMILES 的 RDKit 结构图',
        'evidence.generatingRdkit': '正在生成当前 E-SMILES 结构图…',
        'evidence.kindFigure': '图',
        'evidence.kindText': '文',
        'evidence.kindTable': '表',
        'evidence.pageNumber': '第 {{page}} 页',
        'evidence.textMention': '文本提及',
        'evidence.tableEvidence': '表格',
        'evidence.confidence': '置信度 {{pct}}%',
        'evidence.noLibraryRoot': 'library_root 未配置',
        'evidence.openInPdf': '在 PDF 查看器中打开',
        'evidence.openOriginal': '打开原文',
      }
      let value = dict[key] ?? key
      if (params) {
        for (const [k, v] of Object.entries(params)) {
          value = value.replace(`{{${k}}}`, String(v))
        }
      }
      return value
    },
  }),
}))

import MoleculeDetailPanel from '../MoleculeDetailPanel'
import type { MoleculeRecord } from '@/types'

vi.mock('@/api/http/molecule_chem', () => ({
  smilesToRdkitSvg: vi.fn().mockResolvedValue('<svg />'),
  chemDescriptors: vi.fn().mockResolvedValue({
    molecular_weight: 46.07,
    logp: -0.3,
    tpsa: 20.2,
    hba: 1,
    hbd: 1,
    rotatable_bonds: 0,
    formula: 'C2H6O',
  }),
}))

vi.mock('@/api/http/molecule_store', () => ({
  moleculeCorrections: vi.fn().mockResolvedValue([]),
  moleculeByLocation: vi.fn().mockResolvedValue([]),
}))

const molecule: MoleculeRecord = {
  mol_id: 'mol-1',
  esmiles: 'CCO',
  name: 'Test',
  source_doc: 'doc-1',
  source_type: 'image',
  activity: null,
  activity_type: '',
  units: '',
  status: 'pending',
  properties: {},
  tags: [],
  notes: '提取自实施例 7',
  created_at: '2026-01-01T00:00:00Z',
  evidence: [
    {
      id: 1,
      doc_id: 'doc-1',
      page: 2,
      bbox: null,
      crop_url: '/source-crop.png',
      context_text: 'Compound 7 inhibited the target at 12 nM.',
      code_text: null,
      role: 'primary',
      kind: 'figure',
      confidence: 0.9,
      source_type: 'text',
      created_at: '2026-01-01T00:00:00Z',
    },
    {
      id: 2,
      doc_id: 'doc-1',
      page: 3,
      bbox: null,
      crop_url: null,
      context_text: 'Compound 7 inhibited the target at 12 nM.',
      code_text: null,
      role: 'supporting',
      kind: 'text',
      confidence: 0.8,
      source_type: 'text',
      created_at: '2026-01-01T00:00:00Z',
    },
  ],
}

describe('MoleculeDetailPanel', () => {
  it('lays out the evidence chain and related text above the read-only record, with no edit control', () => {
    const client = createQueryClient()
    render(
      <QueryClientProvider client={client}>
        <MoleculeDetailPanel molecule={molecule} libraryRoot="C:/library" />
      </QueryClientProvider>,
    )

    const panel = screen.getByTestId('molecule-detail-panel')

    // Structure comparison: source crop beside the current E-SMILES render.
    expect(screen.getByLabelText('结构对照')).toBeInTheDocument()
    expect(screen.getByText('原始证据')).toBeInTheDocument()
    expect(screen.getByText('当前 E-SMILES 结构')).toBeInTheDocument()
    expect(screen.getAllByText('E-SMILES')).toHaveLength(1)

    // Related text is deduplicated across evidence rows.
    expect(screen.getByText('相关文本')).toBeInTheDocument()
    expect(screen.getAllByText('Compound 7 inhibited the target at 12 nM.')).toHaveLength(1)
    expect(panel.lastElementChild).toBe(screen.getByText('备注').closest('div'))

    // The evidence chain stays above the record fields.
    const panelText = panel.textContent
    expect(panelText.indexOf('证据链 · 2 处')).toBeLessThan(panelText.indexOf('名称'))

    // Corrections are CLI operations: the panel must not offer a write path.
    expect(screen.queryByRole('button', { name: /编辑结构/ })).toBeNull()
    expect(screen.queryByRole('button', { name: /保存/ })).toBeNull()
    expect(screen.queryByRole('textbox')).toBeNull()
  })
})