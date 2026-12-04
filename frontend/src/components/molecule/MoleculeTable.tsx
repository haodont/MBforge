import { useCallback, memo } from 'react'
import { useTranslation } from 'react-i18next'
import type { MoleculeRecord } from '@/types'
import type {
  MoleculeSort,
  MoleculeSortField,
} from '@/hooks/useMoleculeLibrary'
import Skeleton from '@/components/ui/Skeleton'
import EmptyState from '@/components/ui/EmptyState'
import Button from '@/components/ui/Button'
import Badge, { type BadgeTone } from '@/components/ui/Badge'
import { useOptionalAppContext } from '@/context/AppContext'
import { documentEntry } from '@/utils/documentEntry'
import { shortDocId } from '@/utils/documentId'
import './MoleculeTable.css'

interface MoleculeTableProps {
  molecules: MoleculeRecord[]
  loading: boolean
  sort: MoleculeSort
  onSort: (field: MoleculeSortField) => void
  onRowClick: (mol: MoleculeRecord) => void
}

const headers: { key: MoleculeSortField; label: string }[] = [
  { key: 'name', label: 'Name' },
  { key: 'activity', label: 'Activity' },
  { key: 'status', label: 'Status' },
  { key: 'created_at', label: 'Created' },
]

export default function MoleculeTable({
  molecules,
  loading,
  sort,
  onSort,
  onRowClick,
}: MoleculeTableProps) {
  const { t } = useTranslation()
  const appContext = useOptionalAppContext()
  const libraryRoot = appContext?.libraryRoot ?? ''

  const handleOpenSource = useCallback((event: React.MouseEvent, mol: MoleculeRecord) => {
    event.stopPropagation()
    if (!libraryRoot) return
    const evidence = mol.evidence?.[0]
    const docId = evidence?.doc_id || mol.source_doc
    if (!docId) return
    appContext?.openTab({
      type: 'document',
      title: docId,
      doc: documentEntry(docId),
      libraryRoot,
      initialPage: evidence?.page ?? undefined,
      initialBbox: evidence?.bbox
        ? [evidence.bbox.x0, evidence.bbox.y0, evidence.bbox.x1, evidence.bbox.y1]
        : undefined,
      initialEvidenceId: evidence?.evidence_id ?? undefined,
    })
  }, [appContext, libraryRoot])

  if (loading) {
    return (
      <div style={{ padding: '16px 0' }}>
        <Skeleton variant="row" count={8} />
      </div>
    )
  }

  if (molecules.length === 0) {
    return <EmptyState message={t('mol.empty')} />
  }

  return (
    <div className="molecule-table-wrapper">
      <table className="molecule-table">
        <thead>
          <tr className="molecule-table-header-row">
            {headers.map((h) => (
              <th
                key={h.key}
                scope="col"
                className="molecule-table-header-cell"
                aria-sort={sort.field === h.key ? (sort.direction === 'asc' ? 'ascending' : 'descending') : 'none'}
              >
                <Button
                  variant="ghost"
                  size="sm"
                  className="molecule-table-sort-button"
                  onClick={() => onSort(h.key)}
                >
                  {h.label}
                  <span className="molecule-table-sort-indicator" aria-hidden>
                    {sort.field === h.key ? (sort.direction === 'asc' ? '↑' : '↓') : '↕'}
                  </span>
                </Button>
              </th>
            ))}
            <th className="molecule-table-source-header" scope="col">
              Source
            </th>
          </tr>
        </thead>
        <tbody>
          {molecules.map((mol) => (
            <MoleculeTableRow
              key={mol.mol_id}
              molecule={mol}
              onRowClick={onRowClick}
              onOpenSource={handleOpenSource}
            />
          ))}
        </tbody>
      </table>
    </div>
  )
}

interface MoleculeTableRowProps {
  molecule: MoleculeRecord
  onRowClick: (mol: MoleculeRecord) => void
  onOpenSource: (event: React.MouseEvent, mol: MoleculeRecord) => void
}

const MoleculeTableRow = memo(function MoleculeTableRow({
  molecule,
  onRowClick,
  onOpenSource,
}: MoleculeTableRowProps) {
  const { t } = useTranslation()

  const handleRowKeyDown = (e: React.KeyboardEvent<HTMLTableRowElement>) => {
    if ((e.target as HTMLElement).closest('input, button, select, textarea')) return
    if (e.key === 'Enter') {
      e.preventDefault()
      onRowClick(molecule)
    }
  }

  return (
    <tr
      onClick={() => onRowClick(molecule)}
      onKeyDown={handleRowKeyDown}
      tabIndex={0}
      className="molecule-table-row"
    >
      <td className="molecule-table-cell">
        <div className="molecule-table-name">{molecule.name || molecule.mol_id}</div>
        <div className="molecule-table-esmiles">
          {molecule.esmiles}
        </div>
      </td>
      <td className="molecule-table-cell">
        {molecule.activity !== null
          ? `${molecule.activity.toFixed(2)} ${molecule.units || 'nM'}`
          : <Badge tone="warning">{t('mol.activityMissing')}</Badge>}
      </td>
      <td className="molecule-table-cell">
        <StatusBadge status={molecule.status} label={t(`mol.status.${molecule.status}`)} />
      </td>
      <td className="molecule-table-cell molecule-table-muted-cell">
        {new Date(molecule.created_at).toLocaleDateString()}
      </td>
      <td className="molecule-table-cell molecule-table-muted-cell">
        {molecule.source_doc ? (
          <Button
            variant="ghost"
            size="sm"
            className="molecule-table-source-link"
            title={molecule.source_doc}
            onClick={(event) => onOpenSource(event, molecule)}
          >
            {shortDocId(molecule.source_doc)}
          </Button>
        ) : '-'}
      </td>
    </tr>
  )
})

function StatusBadge({ status, label }: { status: string; label: string }) {
  const toneMap: Record<string, BadgeTone> = {
    confirmed: 'success',
    pending: 'warning',
    corrected: 'info',
    rejected: 'danger',
  }
  const colorClass: Record<string, string> = {
    confirmed: 'status-badge-confirmed',
    pending: 'status-badge-pending',
    corrected: 'status-badge-corrected',
    rejected: 'status-badge-rejected',
  }
  const badgeClass = colorClass[status] || 'status-badge-default'
  return (
    <Badge
      tone={toneMap[status] ?? 'neutral'}
      className={`status-badge ${badgeClass}`}
      title={status === 'pending' ? '模型自动识别结果，尚未人工修正' : undefined}
    >
      {label}
    </Badge>
  )
}