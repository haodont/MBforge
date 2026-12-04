/**
 * PDF viewer detection state — the ``selectedDetection`` overlay selection and
 * the ROI-text enrichment of the rows the document overlay request returned.
 *
 * The map itself is owned by the viewer façade and seeded by that single
 * request (``usePdfOverlay``); recognition and correction run through
 * capabilities, so nothing here writes to the backend.
 */

import { useEffect, useState } from 'react'
import type { ExtractionResult } from '@/types'
import type { TextItem } from '@/utils/roiText'
import { viewerSnapshots } from './viewerSnapshots'

export interface UsePdfDetectionsArgs {
  viewerKey: string
  currentPage: number
  pageTextItems: Map<number, TextItem[]>
  enrichResults: (results: ExtractionResult[], pageNum: number) => ExtractionResult[]
  /** Façade-owned detection map, seeded by the document overlay request. */
  pageDetections: Map<number, ExtractionResult[]>
  setPageDetections: React.Dispatch<React.SetStateAction<Map<number, ExtractionResult[]>>>
}

export interface UsePdfDetectionsResult {
  selectedDetection: number | null
  setSelectedDetection: React.Dispatch<React.SetStateAction<number | null>>
}

export function usePdfDetections({
  viewerKey,
  currentPage,
  pageTextItems,
  enrichResults,
  setPageDetections,
}: UsePdfDetectionsArgs): UsePdfDetectionsResult {
  const [selectedDetection, setSelectedDetection] = useState<number | null>(
    viewerSnapshots.get(viewerKey)?.selectedDetection ?? null,
  )

  // Any page change drops the overlay selection, including changes not routed
  // through the façade's keyboard/wheel/jump wrappers.
  useEffect(() => {
    setSelectedDetection(null)
  }, [currentPage])

  // Text-layer items arrive after the page renders, usually later than the
  // document overlay request; fill in the ROI text once the page's text is ready.
  const currentTextItemCount = pageTextItems.get(currentPage)?.length ?? 0
  useEffect(() => {
    setPageDetections(prev => {
      const rows = prev.get(currentPage)
      if (!rows || rows.length === 0 || !rows.some(r => !r.context_text)) return prev
      const enriched = enrichResults(rows, currentPage)
      if (enriched === rows) return prev
      const next = new Map(prev)
      next.set(currentPage, enriched)
      return next
    })
  }, [currentPage, currentTextItemCount, enrichResults, setPageDetections])

  return { selectedDetection, setSelectedDetection }
}