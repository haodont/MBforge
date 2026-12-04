/** Workspace toolbar — library summary, PDF import and the grid/list toggle. */

import { useTranslation } from 'react-i18next'
import Button from '@/components/ui/Button'
import { GridIcon, TableIcon, UploadIcon } from '@/components/icons'
import type { DocumentInfo } from '@/api/http/library'

export type ViewMode = 'grid' | 'list'

export interface WorkspaceToolbarProps {
  documents: DocumentInfo[]
  viewMode: ViewMode
  onViewChange: (mode: ViewMode) => void
  /** Opens the hidden file picker; the upload itself lives in `Workspace`. */
  onImport: () => void
  importing: boolean
}

export default function WorkspaceToolbar({
  documents,
  viewMode,
  onViewChange,
  onImport,
  importing,
}: WorkspaceToolbarProps) {
  const { t } = useTranslation()
  const totalPages = documents.reduce((total, doc) => total + Math.max(0, doc.page_count), 0)

  return (
    <div className="workspace-toolbar">
      <div className="workspace-summary" aria-label={t('workspace.summary')}>
        <span>{t('workspace.documentCount', { count: documents.length })}</span>
        <span>{t('workspace.pageCount', { count: totalPages })}</span>
      </div>
      <div className="workspace-toolbar-actions">
        <Button
          variant="primary"
          size="sm"
          icon={<UploadIcon size={16} />}
          loading={importing}
          ariaLabel={t('workspace.import')}
          title={t('workspace.import')}
          onClick={onImport}
        >
          {importing ? t('workspace.importing') : t('workspace.import')}
        </Button>
        <span className="workspace-view-label">{viewMode === 'grid' ? t('workspace.viewGrid') : t('workspace.viewList')}</span>
        <div
          className="workspace-view-toggle"
          role="group"
          aria-label={t('workspace.documents')}
        >
          <Button
            variant="ghost"
            size="sm"
            ariaPressed={viewMode === 'grid'}
            ariaLabel={t('workspace.viewGrid')}
            title={t('workspace.viewGrid')}
            className={`workspace-view-toggle__btn${viewMode === 'grid' ? ' is-active' : ''}`}
            onClick={() => onViewChange('grid')}
          >
            <GridIcon size={16} />
          </Button>
          <Button
            variant="ghost"
            size="sm"
            ariaPressed={viewMode === 'list'}
            ariaLabel={t('workspace.viewList')}
            title={t('workspace.viewList')}
            className={`workspace-view-toggle__btn${viewMode === 'list' ? ' is-active' : ''}`}
            onClick={() => onViewChange('list')}
          >
            <TableIcon size={16} />
          </Button>
        </div>
      </div>
    </div>
  )
}
