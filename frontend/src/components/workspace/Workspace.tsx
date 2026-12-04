import { useCallback, useRef, useState, type ChangeEvent } from 'react'
import { motion } from 'framer-motion'
import { useTranslation } from 'react-i18next'
import { useQueryClient } from '@tanstack/react-query'
import { fadeUp } from '@/hooks/useAnimations'
import { useAppContext } from '@/context/AppContext'
import { useDocuments } from '@/api/query/hooks'
import { deleteDocuments, importDocument } from '@/api/http/library'
import { queryKeys } from '@/api/query/keys'
import { getUserFacingError } from '@/utils/errors'
import { PdfIcon } from '@/components/icons'
import Button from '@/components/ui/Button'
import InlineAlert from '@/components/ui/InlineAlert'
import Modal from '@/components/ui/Modal'
import Skeleton from '@/components/ui/Skeleton'
import { toast } from '@/components/ui/Toast'
import type { DocumentInfo } from '@/api/http/library'
import DocumentCard from './DocumentCard'
import DocumentRow from './DocumentRow'
import DocumentStatusBadge from './DocumentStatusBadge'
import WorkspaceToolbar, { type ViewMode } from './WorkspaceToolbar'
import { useWorkspaceQueueStatus } from './useWorkspaceQueueStatus'

export default function Workspace() {
  const { t } = useTranslation()
  const { libraryRoot, openTab, openTabs, closeTab } = useAppContext()
  const { data, isLoading, isError } = useDocuments()
  const queryClient = useQueryClient()
  const documents = data?.documents ?? []
  const [deleteTarget, setDeleteTarget] = useState<DocumentInfo | null>(null)
  const [deleting, setDeleting] = useState(false)
  const [importing, setImporting] = useState(false)
  const fileInputRef = useRef<HTMLInputElement>(null)

  const { processingCount, getDocStatus } = useWorkspaceQueueStatus(libraryRoot)

  const [viewMode, setViewMode] = useState<ViewMode>(() => {
    if (typeof window === 'undefined') return 'grid'
    const stored = window.localStorage.getItem('mbforge.workspace.view')
    return stored === 'list' || stored === 'grid' ? stored : 'grid'
  })

  const setView = useCallback((next: ViewMode) => {
    setViewMode(next)
    if (typeof window !== 'undefined') {
      window.localStorage.setItem('mbforge.workspace.view', next)
    }
  }, [])

  const handleOpenDocument = (doc: DocumentInfo) => {
    openTab({
      type: 'pdf',
      title: doc.title,
      doc: {
        doc_id: doc.doc_id,
        path: doc.file_name,
        doc_type: 'pdf',
        title: doc.title,
      },
      libraryRoot,
    })
  }

  const statusBadge = (doc: DocumentInfo) => {
    const { status, progress } = getDocStatus(doc)
    return <DocumentStatusBadge status={status} progress={progress} />
  }

  const handleDelete = async () => {
    if (!deleteTarget || deleting) return
    setDeleting(true)
    try {
      await deleteDocuments([deleteTarget.doc_id], libraryRoot)
      // A tab showing the deleted document would render from artifacts that no
      // longer exist, so it closes before the list refresh lands.
      for (const tab of openTabs) {
        if (tab.doc.doc_id === deleteTarget.doc_id) closeTab(tab.id)
      }
      // Deleting also discards the document's job rows, derived molecules,
      // readings and review items, so those caches are stale too — refresh
      // everything the deletion touched, exactly as the Import button does for
      // a newly registered document.
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: queryKeys.documents.all }),
        queryClient.invalidateQueries({ queryKey: queryKeys.ingest.all }),
        queryClient.invalidateQueries({ queryKey: queryKeys.molecules.all }),
        queryClient.invalidateQueries({ queryKey: queryKeys.review.all }),
      ])
      toast.success(t('workspace.deleted', { name: deleteTarget.title }))
      setDeleteTarget(null)
    } catch (err) {
      toast.error(getUserFacingError(err, t('workspace.deleteFailed')))
    } finally {
      setDeleting(false)
    }
  }

  const handleImportClick = useCallback(() => {
    if (!importing) fileInputRef.current?.click()
  }, [importing])

  const handleImportFile = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0]
    // Clear so choosing the same file again still fires change.
    event.target.value = ''
    if (!file || importing) return
    setImporting(true)
    try {
      const imported = await importDocument(file, libraryRoot)
      // The registered document and its queued job are both new state: refresh
      // the list and the queue note together.
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: queryKeys.documents.all }),
        queryClient.invalidateQueries({ queryKey: queryKeys.ingest.all }),
      ])
      toast.success(t('workspace.imported', { name: imported.title || imported.file_name }))
    } catch (err) {
      toast.error(getUserFacingError(err, t('workspace.importFailed')))
    } finally {
      setImporting(false)
    }
  }

  const documentItemProps = (doc: DocumentInfo) => ({
    doc,
    onOpen: handleOpenDocument,
    onDelete: setDeleteTarget,
    statusBadge,
  })

  const renderGrid = () => (
    <div className="doc-grid">
      {documents.map(doc => (
        <DocumentCard key={doc.doc_id} {...documentItemProps(doc)} />
      ))}
    </div>
  )

  const renderList = () => (
    <div className="doc-list" role="list">
      <div className="doc-list__header" role="presentation">
        <span className="doc-list__col--icon" aria-hidden="true" />
        <span className="doc-list__col doc-list__col--title">{t('workspace.documents')}</span>
        <span className="doc-list__col doc-list__col--meta">{t('workspace.pages', { count: 0 }).replace('0', '')}</span>
        <span className="doc-list__col doc-list__col--status">{t('doc.status')}</span>
      </div>
      {documents.map(doc => (
        <DocumentRow key={doc.doc_id} {...documentItemProps(doc)} />
      ))}
    </div>
  )

  return (
    <motion.div
      className="workspace-page"
      variants={fadeUp}
      initial="hidden"
      animate="visible"
    >
      <section className="workspace-documents">
        <input
          ref={fileInputRef}
          type="file"
          accept="application/pdf,.pdf"
          hidden
          data-testid="workspace-import-input"
          onChange={(event) => void handleImportFile(event)}
        />
        <WorkspaceToolbar
          documents={documents}
          viewMode={viewMode}
          onViewChange={setView}
          onImport={handleImportClick}
          importing={importing}
        />
        {processingCount > 0 && (
          <div className="workspace-processing-note">
            <InlineAlert tone="info">
              {t('library.processingNote', { count: processingCount })}
            </InlineAlert>
          </div>
        )}

        <div className="workspace-content">
        {isLoading ? (
          <div className="workspace-skeleton" data-testid="workspace-skeleton" aria-busy="true">
            <div className="workspace-skeleton__title" />
            <div className="doc-grid">
              {Array.from({ length: 6 }, (_, index) => (
                <div key={index} className="workspace-skeleton__card">
                  <Skeleton variant="text" height={16} style={{ width: '72%' }} />
                  <Skeleton variant="text" height={12} style={{ width: '48%' }} />
                  <Skeleton variant="text" height={20} style={{ width: '28%', marginTop: 'auto' }} />
                </div>
              ))}
            </div>
          </div>
        ) : isError ? (
          <div className="workspace-empty">
            <div className="workspace-empty-title">{t('errors.UNKNOWN')}</div>
            <div className="workspace-empty-desc">{t('workspace.loadError')}</div>
            <Button variant="secondary" size="sm" onClick={() => window.location.reload()}>
              {t('common.retry')}
            </Button>
          </div>
        ) : documents.length === 0 ? (
          <div className="workspace-empty">
            <PdfIcon size={48} className="workspace-empty-icon" />
            <div className="workspace-empty-title">{t('library.noDocuments')}</div>
            <div className="workspace-empty-desc">
              {processingCount > 0
                ? t('library.processingOnlyHint')
                : t('library.emptyImportHint')}
            </div>
          </div>
        ) : (
          viewMode === 'grid' ? renderGrid() : renderList()
        )}
        </div>
      </section>

      <Modal
        open={deleteTarget !== null}
        onClose={() => { if (!deleting) setDeleteTarget(null) }}
        title={t('workspace.deleteTitle')}
        width="90%"
        maxWidth={460}
        height="auto"
        maxHeight={320}
        footer={(
          <div className="workspace-delete-actions">
            <Button
              variant="secondary"
              size="sm"
              disabled={deleting}
              onClick={() => setDeleteTarget(null)}
            >
              {t('common.cancel')}
            </Button>
            <Button
              variant="danger"
              size="sm"
              loading={deleting}
              onClick={() => void handleDelete()}
            >
              {t('workspace.deleteConfirm')}
            </Button>
          </div>
        )}
      >
        <div className="workspace-delete-body">
          <p>{t('workspace.deleteBody', { name: deleteTarget?.title ?? '' })}</p>
          <InlineAlert tone="warning">{t('workspace.deleteWarn')}</InlineAlert>
        </div>
      </Modal>
    </motion.div>
  )
}