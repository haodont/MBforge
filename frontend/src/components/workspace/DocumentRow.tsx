/** Workspace document row (list view). */

import { useTranslation } from 'react-i18next'
import { PdfIcon, TrashIcon } from '@/components/icons'
import IconButton from '@/components/ui/IconButton'
import type { DocumentItemProps } from './DocumentCard'
import DocumentTags from './DocumentTags'

export default function DocumentRow({
  doc,
  onOpen,
  onDelete,
  statusBadge,
}: DocumentItemProps) {
  const { t } = useTranslation()
  return (
    <div className="doc-list__row" role="listitem">
      <button
        type="button"
        className="doc-list__main"
        onClick={() => onOpen(doc)}
      >
        <span className="doc-list__icon">
          <PdfIcon size={18} />
        </span>
        <span className="doc-list__title-block">
          <span className="doc-list__title" title={doc.title}>{doc.title}</span>
          <DocumentTags doc={doc} />
          <span className="doc-list__file" title={doc.file_name}>{doc.file_name}</span>
        </span>
        <span className="doc-list__pages">
          {doc.page_count > 0
            ? t('workspace.pages', { count: doc.page_count })
            : '—'}
        </span>
        <span className="doc-list__status">{statusBadge(doc)}</span>
      </button>
      <IconButton
        size={28}
        className="doc-list__delete"
        title={t('workspace.delete')}
        ariaLabel={t('workspace.delete')}
        onClick={() => onDelete(doc)}
      >
        <TrashIcon size={14} />
      </IconButton>
    </div>
  )
}
