import { useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import PageContainer from '@/components/ui/PageContainer'
import IconButton from '@/components/ui/IconButton'
import Pagination from '@/components/ui/Pagination'
import Select from '@/components/ui/Select'
import { useAppContext } from '@/context/AppContext'
import { useMoleculeLibrary } from '@/hooks/useMoleculeLibrary'
import MoleculeFiltersComponent from '@/components/molecule/MoleculeFilters'
import MoleculeSearchBox from '@/components/molecule/MoleculeSearchBox'
import MoleculeTable from '@/components/molecule/MoleculeTable'
import MoleculeCardGrid from '@/components/molecule/MoleculeCardGrid'
import MoleculeDetailDrawer from '@/components/molecule/MoleculeDetailDrawer'
import { GridIcon, TableIcon } from '@/components/icons'
import type { MoleculeRecord } from '@/types'
import type { MoleculeSortField } from '@/hooks/useMoleculeLibrary'
import './molecule/MoleculeLibrary.css'

export default function MoleculeLibrary() {
  const { libraryRoot } = useAppContext()
  const { t } = useTranslation()

  const {
    molecules,
    totalCount,
    loading,
    error,
    info,
    query,
    filters,
    sort,
    pagination,
    viewMode,
    setQuery,
    setFilters,
    setSort,
    setPagination,
    setViewMode,
    sourceTypeOptions,
    sourceDocOptions,
  } = useMoleculeLibrary(libraryRoot)

  const [selectedMolecule, setSelectedMolecule] = useState<MoleculeRecord | null>(null)
  const [drawerOpen, setDrawerOpen] = useState(false)

  const totalPages = useMemo(
    () => Math.max(1, Math.ceil(totalCount / pagination.pageSize)),
    [totalCount, pagination.pageSize],
  )

  const handleSort = (field: MoleculeSortField) => {
    setSort({
      field,
      direction: sort.field === field && sort.direction === 'asc' ? 'desc' : 'asc',
    })
  }

  const handleRowClick = (mol: MoleculeRecord) => {
    setSelectedMolecule(mol)
    setDrawerOpen(true)
  }

  const handleDrawerClose = () => {
    setDrawerOpen(false)
    setSelectedMolecule(null)
  }

  return (
    <PageContainer>
      <section className="molecule-library-page">
        <div className="molecule-library-workbench">
          <main className="molecule-library-results">
            <section className="molecule-library-filters">
              <div className="molecule-library-filters__toolbar">
                <div className="molecule-library-page__view-toggle" role="group" aria-label={t('mol.viewMode')}>
                  <IconButton
                    ariaLabel={t('mol.viewTable')}
                    title={t('mol.viewTable')}
                    active={viewMode === 'table'}
                    disabled={loading}
                    className="molecule-library-page__view-button molecule-library-page__view-button--table"
                    onClick={() => setViewMode('table')}
                  >
                    <TableIcon size={17} />
                  </IconButton>
                  <IconButton
                    ariaLabel={t('mol.viewCard')}
                    title={t('mol.viewCard')}
                    active={viewMode === 'card'}
                    disabled={loading}
                    className="molecule-library-page__view-button molecule-library-page__view-button--card"
                    onClick={() => setViewMode('card')}
                  >
                    <GridIcon size={17} />
                  </IconButton>
                </div>
                <MoleculeSearchBox
                  query={query}
                  onQueryChange={setQuery}
                  disabled={loading}
                />
              </div>
              <MoleculeFiltersComponent
                filters={filters}
                onFiltersChange={setFilters}
                sourceTypeOptions={sourceTypeOptions}
                sourceDocOptions={sourceDocOptions}
                disabled={loading}
              />
            </section>

            <section className="molecule-library-results__body">
              <div className="molecule-library-bulk-toolbar" role="toolbar" aria-label={t('mol.resultsCount', { count: totalCount })}>
                <div className="molecule-library-bulk-toolbar__summary">
                  <span>{totalCount.toLocaleString()}</span>
                  <span className="molecule-library-results__summary-label">{t('mol.resultsCount', { count: totalCount })}</span>
                </div>
              </div>

              <div className="molecule-library-results__scroll-area">
                {info && (
                  <div className="molecule-library-notice" role="status">
                    {t(info, { limit: 10000 })}
                  </div>
                )}
                {error ? (
                  <div className="molecule-library-error" role="alert">{error}</div>
                ) : viewMode === 'table' ? (
                  <MoleculeTable
                    molecules={molecules}
                    loading={loading}
                    sort={sort}
                    onSort={handleSort}
                    onRowClick={handleRowClick}
                  />
                ) : (
                  <MoleculeCardGrid
                    molecules={molecules}
                    loading={loading}
                    onCardClick={handleRowClick}
                  />
                )}
              </div>
            </section>

            <footer className="molecule-library-results__footer">
              <div className="molecule-library-pagination">
                <Pagination
                  current={pagination.page}
                  total={totalPages}
                  pageSize={pagination.pageSize}
                  totalItems={totalCount}
                  onChange={(page) => setPagination((prev) => ({ ...prev, page }))}
                  showTotal
                />
                <label className="molecule-library-page-size" htmlFor="page-size">
                  <span>{t('mol.pageSize')}</span>
                  <Select
                    id="page-size"
                    value={String(pagination.pageSize)}
                    onChange={(next) =>
                      setPagination({ ...pagination, pageSize: Number(next) })
                    }
                    disabled={loading}
                    showPlaceholder={false}
                    options={[
                      { value: '50', label: '50' },
                      { value: '100', label: '100' },
                      { value: '200', label: '200' },
                    ]}
                  />
                </label>
              </div>
            </footer>
          </main>
        </div>
      </section>

      <MoleculeDetailDrawer
        molecule={selectedMolecule}
        open={drawerOpen}
        libraryRoot={libraryRoot}
        onClose={handleDrawerClose}
      />
    </PageContainer>
  )
}