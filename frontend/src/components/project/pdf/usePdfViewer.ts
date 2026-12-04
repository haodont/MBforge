/**
 * PDF viewer hook — thin façade composing three focused hooks:
 *
 * - usePdfNavigation — page index, zoom, scroll-to-detection, keyboard/wheel,
 *                      page-render state (pageInfo, text items, PDF URL/scroll
 *                      container).
 * - usePdfOverlay   — the single SQL-backed request that seeds both the OCR
 *                      layout blocks and every page's molecule bboxes.
 * - usePdfDetections — the overlay selection and the ROI-text enrichment of
 *                      the rows that request returned.
 *
 * The façade owns the overlay data (``ocrBlocks`` / ``pageDetections``), the
 * overlay toggles, snapshot persistence (spans every sub-hook), and the
 * keyboard/wheel/jump wrappers that drop the selected overlay on page change.
 * Recognition and correction run through capabilities; nothing here writes.
 */

import { useCallback, useEffect, useState } from 'react'
import type { ExtractionResult } from '@/types'
import type { OcrBlock } from '@/api/http/pdf'
import type { DocumentEntry } from '@/types'
import { usePdfNavigation } from './usePdfNavigation'
import { usePdfDetections } from './usePdfDetections'
import { usePdfOverlay } from './usePdfOverlay'
import { loadPersistedViewerState, viewerSnapshots } from './viewerSnapshots'

export { clearViewerSnapshot } from './viewerSnapshots'

export function usePdfViewer(
  doc: DocumentEntry,
  libraryRoot: string,
  viewerKey = doc.doc_id,
  initialPage?: number,
) {
  const saved = viewerSnapshots.get(viewerKey)
  const persisted = loadPersistedViewerState(doc.doc_id)

  const [showMoleculeOverlay, setShowMoleculeOverlay] = useState(
    persisted?.showMoleculeOverlay ?? true,
  )
  const [showOcrOverlay, setShowOcrOverlay] = useState(persisted?.showOcrOverlay ?? true)
  const [selectedOcrIndex, setSelectedOcrIndex] = useState<number | null>(null)

  // Overlay data — seeded from the snapshot and refreshed by the single
  // document overlay request.
  const [ocrBlocks, setOcrBlocks] = useState<OcrBlock[]>(saved?.ocrBlocks ?? [])
  const [pageDetections, setPageDetections] = useState<Map<number, ExtractionResult[]>>(
    () => new Map(saved?.pageDetections ?? []),
  )

  const navigation = usePdfNavigation({
    doc,
    libraryRoot,
    initialPage,
    initialSnapshot: saved
      ? {
          currentPage: saved.currentPage,
          pdfScale: saved.pdfScale,
          showTextLayer: saved.showTextLayer,
        }
      : persisted
        ? {
            currentPage: persisted.currentPage,
            pdfScale: persisted.pdfScale,
            showTextLayer: persisted.showTextLayer,
          }
        : undefined,
  })

  const handleOverlayLoaded = useCallback(
    (blocks: OcrBlock[], pages: Map<number, ExtractionResult[]>) => {
      setOcrBlocks(blocks)
      setPageDetections(prev => {
        const next = new Map(prev)
        for (const [page, rows] of pages) next.set(page, rows)
        return next
      })
    },
    [],
  )

  usePdfOverlay({
    doc,
    libraryRoot,
    absDocPath: navigation.absDocPath,
    // A warm snapshot already carries the overlay — skip the request.
    skip: (saved?.ocrBlocks.length ?? 0) > 0
      && saved?.ocrBlocks.every(block => Boolean(block.evidence_id)) === true,
    enrichResults: navigation.enrichResults,
    onLoaded: handleOverlayLoaded,
  })

  const detections = usePdfDetections({
    viewerKey,
    currentPage: navigation.currentPage,
    pageTextItems: navigation.pageTextItems,
    enrichResults: navigation.enrichResults,
    pageDetections,
    setPageDetections,
  })

  // Snapshot persistence — mirror the persisted UI fields and the detection map
  // into a small LRU keyed by viewerKey so reopening a document restores its
  // scroll position, zoom, panels, and detections.
  useEffect(() => {
    viewerSnapshots.set(viewerKey, {
      currentPage: navigation.currentPage,
      pdfScale: navigation.pdfScale,
      showTextLayer: navigation.showTextLayer,
      selectedDetection: detections.selectedDetection,
      pageDetections: Array.from(pageDetections.entries()),
      ocrBlocks,
    })
  }, [
    viewerKey,
    navigation.currentPage,
    navigation.pdfScale,
    navigation.showTextLayer,
    ocrBlocks,
    detections.selectedDetection,
    pageDetections,
  ])

  // Wrap the navigation handlers that change the current page so they also
  // clear the selected detection.
  const handleKeyDown = useCallback(
    (e: React.KeyboardEvent<HTMLDivElement>) => {
      navigation.handleKeyDown(e)
      detections.setSelectedDetection(null)
    },
    [navigation, detections],
  )
  const handleWheel = useCallback(
    (e: React.WheelEvent<HTMLDivElement>) => {
      navigation.handleWheel(e)
      detections.setSelectedDetection(null)
    },
    [navigation, detections],
  )
  const handleJumpToPage = useCallback(() => {
    const before = navigation.currentPage
    const after = navigation.handleJumpToPage()
    if (after !== before) detections.setSelectedDetection(null)
  }, [navigation, detections])

  const currentDetections = pageDetections.get(navigation.currentPage) || []

  return {
    // navigation state
    currentPage: navigation.currentPage, setCurrentPage: navigation.setCurrentPage,
    pdfScale: navigation.pdfScale, setPdfScale: navigation.setPdfScale,
    pdfPageCount: navigation.pdfPageCount,
    showTextLayer: navigation.showTextLayer, setShowTextLayer: navigation.setShowTextLayer,
    showMoleculeOverlay, setShowMoleculeOverlay,
    showOcrOverlay, setShowOcrOverlay,
    pageJumpInput: navigation.pageJumpInput, setPageJumpInput: navigation.setPageJumpInput,
    // scroll container / page-render state
    pdfUrl: navigation.pdfUrl, pdfLoading: navigation.pdfLoading, pdfScrollRef: navigation.pdfScrollRef,
    pageInfo: navigation.pageInfo, pageInfoRef: navigation.pageInfoRef,
    // overlays
    ocrBlocks,
    selectedOcrIndex, setSelectedOcrIndex,
    selectedDetection: detections.selectedDetection, setSelectedDetection: detections.setSelectedDetection,
    // overlay data, for section-level consumers
    pageDetections,
    // derived
    currentDetections,
    hasTextLayer: navigation.hasTextLayer,
    // handlers
    handlePageRendered: navigation.handlePageRendered,
    handlePageCount: navigation.handlePageCount,
    handleTextContent: navigation.handleTextContent,
    handleZoomIn: navigation.handleZoomIn,
    handleZoomOut: navigation.handleZoomOut,
    handleZoomReset: navigation.handleZoomReset,
    handleJumpToPage,
    handleKeyDown,
    handleWheel,
    scrollToDetection: navigation.scrollToDetection,
  }
}

export type { ExtractionResult }