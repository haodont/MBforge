import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { describe, expect, it, vi } from 'vitest'
import type { ReactElement } from 'react'
import { createQueryClient } from '@/api/query/client'
import type { ReviewQueueItem } from '@/api/http/review'

const api = vi.hoisted(() => ({ smilesToRdkitSvg: vi.fn() }))
vi.mock('@/api/http/molecule_chem', () => api)

import ReviewEvidenceComparison from './ReviewEvidenceComparison'

const item: ReviewQueueItem = {
  id: 'review-1',
  kind: 'low_conf_molecule',
  doc_id: 'document-1',
  page: 3,
  bbox: [12, 24, 48, 96],
  crop_relpath: 'crop.png',
  smiles: 'CCO',
  name: 'ethanol',
  confidence: 0.4,
  reasons: [],
  context_text: null,
  status: 'pending',
  payload: {},
  necessity: null,
  created_at: null,
  resolved_at: null,
}

function renderComparison(ui: ReactElement) {
  const client = createQueryClient()
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>)
}

describe('ReviewEvidenceComparison', () => {
  it('shows source-first evidence and its original PDF, or states the missing crop and RDKit failure explicitly', async () => {
    const onOpenPdf = vi.fn()
    api.smilesToRdkitSvg.mockResolvedValue('<svg><title>ethanol</title></svg>')

    renderComparison(
      <ReviewEvidenceComparison
        item={item}
        cropUrl="/api/crops/document-1/crop.png"
        libraryRoot="/library"
        onOpenPdf={onOpenPdf}
      />,
    )

    expect(screen.getByRole('img', { name: '来源结构图' })).toHaveAttribute('src', '/api/crops/document-1/crop.png')
    expect(screen.getByText('来源：document-1 · 第 3 页')).toBeInTheDocument()
    expect(screen.getByText('CCO')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '打开原文' }))
    expect(onOpenPdf).toHaveBeenCalledWith('document-1', 3, [12, 24, 48, 96])

    await waitFor(() => expect(api.smilesToRdkitSvg).toHaveBeenCalledWith('CCO', 360, 240))
    expect(await screen.findByRole('img', { name: 'RDKit 2D 结构图' })).toHaveAttribute(
      'src',
      expect.stringContaining('data:image/svg+xml;charset=utf-8,'),
    )

    cleanup()

    // Missing crop, missing source document and a failing RDKit render all have
    // to be stated instead of silently rendering nothing.
    api.smilesToRdkitSvg.mockReset()
    api.smilesToRdkitSvg.mockRejectedValue(new Error('render unavailable'))

    renderComparison(
      <ReviewEvidenceComparison
        item={{ ...item, doc_id: null, page: null, bbox: null }}
        cropUrl={null}
        libraryRoot={null}
        onOpenPdf={vi.fn()}
      />,
    )

    expect(screen.getByText('暂无来源结构图')).toBeInTheDocument()
    expect(screen.getByText('来源：无来源文档')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '打开原文' })).toBeDisabled()
    expect(await screen.findByText('RDKit 2D 结构图生成失败：render unavailable')).toBeInTheDocument()
  })
})
