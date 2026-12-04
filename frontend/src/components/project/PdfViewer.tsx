import { forwardRef, useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import PdfCanvas from '@/components/PdfCanvas'
import ScrollColumn from '../ui/ScrollColumn'
import { LoadingState } from '../ui/LoadingState'
import type { DocumentEntry, ExtractionResult, PdfSidePaneTab } from '@/types'
import { usePdfViewer } from './pdf/usePdfViewer'
import { usePdfSidebarState } from './pdf/usePdfSidebarState'
import { usePdfDeepLink } from './pdf/usePdfDeepLink'
import PdfOverlays from './pdf/PdfOverlays'
import PdfSidebar from './pdf/PdfSidebar'
import PdfFloatingControls from './pdf/PdfFloatingControls'
import PdfContinuousView from './pdf/PdfContinuousView'
import LocationHighlight from './pdf/LocationHighlight'
import { savePersistedViewerState } from './pdf/viewerSnapshots'
import { resolveDocumentEvidence } from '@/api/http/library'
import type { DocumentEvidenceItem, PatentFactsSection } from '@/api/http/library'
import { InlineAlert } from '@/components/ui'
import { getUserFacingError } from '@/utils/errors'
import { useDocumentPatentFacts } from '@/api/query/hooks'

/** Imperative handle exposed to a parent (DocumentViewer). */
export interface PdfViewerHandle {
  setCurrentPage: (page: number) => void
  scrollToDetection: (detection: ExtractionResult) => void
}

interface Props {
  doc: DocumentEntry
  libraryRoot: string
  onClose: () => void
  onMoleculeClick?: (info: {
    page: number
    bbox?: [number, number, number, number] | null
  }) => void
  initialPage?: number
  initialBbox?: [number, number, number, number]
  initialEvidenceId?: string
  initialSidePaneTab?: PdfSidePaneTab
  sidePaneRequestId?: string
  viewerKey?: string
}

const PdfViewer = forwardRef<PdfViewerHandle, Props>(function PdfViewer(
  { doc, libraryRoot, onClose: _onClose, onMoleculeClick, initialPage, initialBbox, initialEvidenceId, initialSidePaneTab, sidePaneRequestId, viewerKey },
  ref,
) {
  const { t } = useTranslation()
  const persistKey = doc.doc_id
  // Destructure at the hook call site: the hook's return object also carries
  // refs (pdfScrollRef / pageInfoRef), and reading properties off that object
  // during render trips react-hooks/refs. Destructured values are plain state.
  const {
    currentPage, setCurrentPage,
    selectedDetection, setSelectedDetection,
    pageInfo, pageInfoRef, pdfScale, setPdfScale,
    showTextLayer, setShowTextLayer,
    showMoleculeOverlay, setShowMoleculeOverlay,
    showOcrOverlay, setShowOcrOverlay,
    pageJumpInput, setPageJumpInput,
    pdfPageCount,
    ocrBlocks, selectedOcrIndex, setSelectedOcrIndex,
    pdfUrl, pdfLoading, pdfScrollRef,
    currentDetections, pageDetections, hasTextLayer,
    handlePageRendered, handlePageCount, handleTextContent,
    handleZoomIn, handleZoomOut, handleZoomReset,
    handleJumpToPage, handleKeyDown, handleWheel, scrollToDetection,
  } = usePdfViewer(doc, libraryRoot, viewerKey, initialPage)
  const {
    isResultPaneCollapsed, setIsResultPaneCollapsed,
    sourcePaneWidth,
    sidePaneTab, setSidePaneTab,
    selectedEvidenceId, setSelectedEvidenceId,
    continuousMode, toggleContinuousMode,
  } = usePdfSidebarState({ pageInfo, initialSidePaneTab, sidePaneRequestId, viewerKey: persistKey })
  const { data: patentFactsResult } = useDocumentPatentFacts(doc.doc_id, libraryRoot)
  const patentFacts = patentFactsResult?.ok ? patentFactsResult.data : null
  const [evidenceTarget, setEvidenceTarget] = useState<(DocumentEvidenceItem & { requestId: number }) | null>(null)
  const [hoveredEvidence, setHoveredEvidence] = useState<DocumentEvidenceItem | null>(null)
  const [evidenceError, setEvidenceError] = useState('')
  const [sectionHighlight, setSectionHighlight] = useState<{
    page: number
    bbox: [number, number, number, number]
    label: string
  } | null>(null)
  const evidenceRequest = useRef(0)
  const sectionRequest = useRef(0)
  const openPatentEvidence = useCallback((evidenceId: string) => {
    const request = ++evidenceRequest.current
    setEvidenceError('')
    void resolveDocumentEvidence(doc.doc_id, evidenceId, libraryRoot).then(evidence => {
      if (request !== evidenceRequest.current) return
      if (evidence.doc_id !== doc.doc_id || evidence.page < 1 || evidence.page > pdfPageCount) throw new Error(t('patentAnalysis.sourceUnavailable'))
      setEvidenceTarget({ ...evidence, requestId: request })
      setSidePaneTab('evidence')
    }).catch((error: unknown) => {
      if (request === evidenceRequest.current) setEvidenceError(getUserFacingError(error, t('patentAnalysis.sourceUnavailable')))
    })
  }, [doc.doc_id, libraryRoot, pdfPageCount, setSidePaneTab, t])
  const selectEvidenceItem = useCallback((item: DocumentEvidenceItem) => {
    const request = ++evidenceRequest.current
    setEvidenceError('')
    setHoveredEvidence(item)
    setEvidenceTarget({ ...item, requestId: request })
    setSidePaneTab('evidence')
  }, [setSidePaneTab])
  const handleEvidenceHover = useCallback((item: DocumentEvidenceItem | null) => {
    setHoveredEvidence(item)
  }, [])
  const fitScale = useCallback((mode: 'width' | 'page') => {
    const container = pdfScrollRef.current
    const info = pageInfoRef.current
    if (!container || !info) return
    const width = Math.max(1, container.clientWidth - 32)
    const height = Math.max(1, container.clientHeight - 32)
    const aspect = info.originalWidth / info.originalHeight
    const scale = continuousMode
      ? mode === 'width'
        ? width / info.originalWidth
        : Math.min(width / info.originalWidth, height / info.originalHeight)
      : mode === 'width'
        ? (width / height) * (info.originalHeight / info.originalWidth)
        : Math.min(1, width / (height * aspect))
    setPdfScale(Math.min(5, Math.max(0.5, scale)))
  }, [continuousMode, pageInfoRef, pdfScrollRef, setPdfScale])
  const pdfCanvasStyle = useMemo(() => ({
    background: 'var(--media-paper)',
    boxShadow: 'var(--shadow-md)',
  }), [])
  const handleContinuousPageChange = useCallback((page: number) => setCurrentPage(page), [setCurrentPage])

  // Contents navigation: in continuous mode the page elements already exist as
  // placeholders, so scrolling the target into view also moves the render window.
  const goToPage = useCallback((page: number) => {
    setCurrentPage(page)
    setSelectedDetection(null)
    if (!continuousMode) return
    requestAnimationFrame(() => {
      const target = pdfScrollRef.current?.querySelector<HTMLElement>(`[data-page="${page}"]`)
      target?.scrollIntoView({ block: 'start' })
    })
  }, [continuousMode, pdfScrollRef, setCurrentPage, setSelectedDetection])

  // The first evidence row of a section is its printed heading; boxing that row
  // tells the reader which example the contents jump landed on.
  const selectSection = useCallback((section: PatentFactsSection) => {
    goToPage(section.page_start)
    setSectionHighlight(null)
    setHoveredEvidence(null)
    setEvidenceTarget(null)
    evidenceRequest.current += 1
    const evidenceId = section.evidence_ids[0]
    if (!evidenceId) return
    const request = ++sectionRequest.current
    void resolveDocumentEvidence(doc.doc_id, evidenceId, libraryRoot).then(evidence => {
      if (request !== sectionRequest.current || evidence.doc_id !== doc.doc_id) return
      if (evidence.page !== section.page_start) goToPage(evidence.page)
      setSectionHighlight({
        page: evidence.page,
        bbox: evidence.bbox,
        label: section.title.split(/[：:]/)[0].trim() || section.title,
      })
    }).catch(() => {
      // The page jump already happened; a missing heading bbox is not an error.
    })
  }, [doc.doc_id, goToPage, libraryRoot])

  useEffect(() => {
    savePersistedViewerState(persistKey, {
      currentPage,
      pdfScale,
      showTextLayer,
      showMoleculeOverlay,
      showOcrOverlay,
      continuousMode,
    })
  }, [
    persistKey,
    currentPage,
    pdfScale,
    showTextLayer,
    showMoleculeOverlay,
    showOcrOverlay,
    continuousMode,
  ])

  const highlighted = useMemo<{
    bbox: [number, number, number, number]
    label?: string
  } | null>(() => {
    if (hoveredEvidence?.page === currentPage) return { bbox: hoveredEvidence.bbox }
    if (evidenceTarget?.page === currentPage) return { bbox: evidenceTarget.bbox }
    if (sectionHighlight?.page === currentPage) return { bbox: sectionHighlight.bbox, label: sectionHighlight.label }
    if (initialPage === currentPage && initialBbox) return { bbox: initialBbox }
    return null
  }, [hoveredEvidence, evidenceTarget, sectionHighlight, currentPage, initialPage, initialBbox])

  // Structures carry the section id the overlay assigned by reading order.
  const moleculeCounts = useMemo(() => {
    const counts: Record<string, number> = {}
    for (const rows of pageDetections.values()) {
      for (const detection of rows) {
        if (!detection.section_id) continue
        counts[detection.section_id] = (counts[detection.section_id] ?? 0) + 1
      }
    }
    return counts
  }, [pageDetections])

  // 覆盖层读源：文档打开时一次性加载全文 bbox（流水线 v2 证据 ∪ 交互识别写入的
  // molecule_detections，后端逐页去重，含低置信/被拒候选，框颜色编码置信度）；
  // MoleculeOverlay 自身保留 bbox 有效性过滤。
  const visibleDetections = currentDetections

  usePdfDeepLink({
    initialPage: evidenceTarget?.page ?? initialPage,
    initialBbox: evidenceTarget?.bbox ?? initialBbox,
    initialEvidenceId: evidenceTarget?.evidence_id ?? initialEvidenceId,
    navigationRequestId: evidenceTarget?.requestId,
    currentPage,
    setCurrentPage,
    pageInfo,
    scrollToDetection,
    setSelectedEvidenceId,
    setSelectedOcrIndex,
  })

  useImperativeHandle(ref, () => ({
    setCurrentPage: (page: number) => setCurrentPage(page),
    scrollToDetection: (detection: ExtractionResult) => scrollToDetection(detection),
  }), [scrollToDetection, setCurrentPage])

  return (
    <div className="pdf-viewer">
      {evidenceError && <InlineAlert tone="danger">{evidenceError}</InlineAlert>}
      <div
        className={`pdf-dual-pane${sourcePaneWidth !== null ? ' pdf-dual-pane--source-locked' : ''}${isResultPaneCollapsed ? ' pdf-dual-pane--result-collapsed' : ''}`}
        style={sourcePaneWidth !== null ? { '--pdf-source-width': `${sourcePaneWidth}px` } : undefined}
      >
        {/* 左侧：PDF 内容 + 所有 bbox overlay */}
        <div className="pdf-source-pane">
          <ScrollColumn
            ref={pdfScrollRef}
            tabIndex={0}
            onKeyDown={handleKeyDown}
            onWheel={handleWheel}
            className="pdf-single-page"
            style={{ background: 'var(--bg-base)' }}
          >
            <div className="pdf-canvas-wrap">
              {pdfLoading || !pdfUrl ? (
                <LoadingState
                  variant="spinner"
                  message={t('pdf.loading')}
                  className="pdf-loading"
                />
              ) : continuousMode ? (
                <PdfContinuousView
                  url={pdfUrl}
                  pageCount={pdfPageCount}
                  currentPage={currentPage}
                  scale={pdfScale}
                  showTextLayer={showTextLayer && hasTextLayer}
                  scrollRootRef={pdfScrollRef}
                  overlay={(
                    <>
                      <PdfOverlays
                        detections={visibleDetections}
                        ocrBlocks={ocrBlocks}
                        pageInfo={pageInfo}
                        currentPage={currentPage}
                        selectedDetection={selectedDetection}
                        selectedOcrIndex={selectedOcrIndex}
                        showMolecules={showMoleculeOverlay}
                        showOcr={showOcrOverlay}
                        onMoleculeClick={onMoleculeClick}
                        setSelectedDetection={setSelectedDetection}
                        setSelectedOcrIndex={setSelectedOcrIndex}
                        setSelectedEvidenceId={setSelectedEvidenceId}
                      />
                      {highlighted && pageInfo && (
                        <LocationHighlight bbox={highlighted.bbox} pageInfo={pageInfo} label={highlighted.label} />
                      )}
                    </>
                  )}
                  onPageChange={handleContinuousPageChange}
                  onPageRendered={handlePageRendered}
                  onTextContent={handleTextContent}
                  onPageCount={handlePageCount}
                />
              ) : (
                <PdfCanvas
                  url={pdfUrl}
                  pageNumber={currentPage}
                  scale={pdfScale}
                  fitContainerRef={pdfScrollRef}
                  showTextLayer={showTextLayer && hasTextLayer}
                  onPageRendered={handlePageRendered}
                  onTextContent={handleTextContent}
                  onPageCount={handlePageCount}
                  style={pdfCanvasStyle}
                />
              )}
              {!continuousMode && <>
                <PdfOverlays
                  detections={visibleDetections}
                  ocrBlocks={ocrBlocks}
                  pageInfo={pageInfo}
                  currentPage={currentPage}
                  selectedDetection={selectedDetection}
                  selectedOcrIndex={selectedOcrIndex}
                  showMolecules={showMoleculeOverlay}
                  showOcr={showOcrOverlay}
                  onMoleculeClick={onMoleculeClick}
                  setSelectedDetection={setSelectedDetection}
                  setSelectedOcrIndex={setSelectedOcrIndex}
                  setSelectedEvidenceId={setSelectedEvidenceId}
                />
                {highlighted && pageInfo && (
                  <LocationHighlight bbox={highlighted.bbox} pageInfo={pageInfo} label={highlighted.label} />
                )}
              </>}
            </div>
          </ScrollColumn>

          <PdfFloatingControls
            pdfScale={pdfScale}
            onZoomIn={handleZoomIn}
            onZoomOut={handleZoomOut}
            onZoomReset={handleZoomReset}
            onFitWidth={() => fitScale('width')}
            onFitPage={() => fitScale('page')}
            currentPage={currentPage}
            pdfPageCount={pdfPageCount}
            pageJumpInput={pageJumpInput}
            onPageJumpInputChange={setPageJumpInput}
            onJumpToPage={handleJumpToPage}
            onPrevPage={() => { setCurrentPage(p => Math.max(1, p - 1)); setSelectedDetection(null); requestAnimationFrame(() => pdfScrollRef.current?.focus()) }}
            onNextPage={() => { setCurrentPage(p => p + 1); requestAnimationFrame(() => pdfScrollRef.current?.focus()) }}
            continuousMode={continuousMode}
            onToggleContinuous={toggleContinuousMode}
            showMolecules={showMoleculeOverlay}
            onToggleMolecules={() => setShowMoleculeOverlay(v => !v)}
            showOcr={showOcrOverlay}
            onToggleOcr={() => setShowOcrOverlay(v => !v)}
            showTextLayer={showTextLayer}
            onToggleTextLayer={() => setShowTextLayer(v => !v)}
          />
        </div>

        {/* 右侧：当前页 SQL 证据与分子；事实证据显示在分子卡片内 */}
        <PdfSidebar
          docId={doc.doc_id}
          libraryRoot={libraryRoot}
          currentPage={currentPage}
          isResultPaneCollapsed={isResultPaneCollapsed}
          setIsResultPaneCollapsed={setIsResultPaneCollapsed}
          sidePaneTab={sidePaneTab}
          setSidePaneTab={setSidePaneTab}
          selectedEvidenceId={selectedEvidenceId}
          detections={visibleDetections}
          patentFacts={patentFacts}
          patentFactsLoadError={patentFactsResult?.ok === false}
          moleculeCounts={moleculeCounts}
          onSelectSection={selectSection}
          onOpenEvidence={openPatentEvidence}
          onEvidenceSelect={selectEvidenceItem}
          onEvidenceHover={handleEvidenceHover}
          setSelectedDetection={setSelectedDetection}
        />
      </div>
    </div>
  )
})

export default PdfViewer
