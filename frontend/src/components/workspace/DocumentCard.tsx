/** Workspace document card (grid view). */

import type { ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { PdfIcon, TrashIcon } from '@/components/icons'
import IconButton from '@/components/ui/IconButton'
import type { DocumentInfo } from '@/api/http/library'
import DocumentTags from './DocumentTags'

export type DocumentItemProps = {
  doc: DocumentInfo
  onOpen: (doc: DocumentInfo) => void
  onDelete: (doc: DocumentInfo) => void
  statusBadge: (doc: DocumentInfo) => ReactNode
}

export default function DocumentCard({
  doc,
  onOpen,
  onDelete,
  statusBadge,
}: DocumentItemProps) {
  const { t } = useTranslation()
  return (
    <article className="doc-card">
      <button
        type="button"
        className="doc-card-open"
        aria-label={doc.title}
        onClick={() => onOpen(doc)}
      >
        <span className="doc-card-icon">
          <PdfIcon size={26} />
        </span>
        <span className="doc-card-info">
          <span className="doc-card-title" title={doc.title}>
            {doc.title}
          </span>
          <DocumentTags doc={doc} />
          <span className="doc-card-meta">
            <span>{doc.file_name}</span>
            {doc.page_count > 0 && <span>{t('workspace.pages', { count: doc.page_count })}</span>}
          </span>
        </span>
        <span className="doc-card-status">
          {statusBadge(doc)}
        </span>
      </button>
      {/* Its own control, outside the open button: a delete affordance nested in
          the row's activate target would fire both actions. */}
      <IconButton
        size={28}
        className="doc-card-delete"
        style={{ background: 'var(--surface-glass)' }}
        title={t('workspace.delete')}
        ariaLabel={t('workspace.delete')}
        onClick={() => onDelete(doc)}
      >
        <TrashIcon size={14} />
      </IconButton>
    </article>
  )
}
