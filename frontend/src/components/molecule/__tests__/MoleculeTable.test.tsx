// MoleculeTable usage test: row rendering + row click forwarding, plus the
// status/activity indicators derived from the record. Selection is gone with
// the bulk write actions, so the table must not render a checkbox.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import MoleculeTable from '../MoleculeTable'

vi.mock('react-i18next', () => ({
  initReactI18next: { type: '3rdParty', init: () => {} },
  useTranslation: () => ({ t: (key: string) => key }),
}))

const mockMolecules = [
  {
    mol_id: 'm1',
    name: 'A',
    esmiles: 'C',
    status: 'confirmed',
    activity: 10,
    activity_type: 'IC50',
    units: 'nM',
    source_doc: 'doc1',
    source_type: 'text',
    properties: {},
    tags: [],
    notes: '',
    created_at: '2026-01-01',
  },
]

const defaultProps = {
  molecules: mockMolecules,
  loading: false,
  sort: { field: 'name' as const, direction: 'asc' as const },
  onSort: vi.fn(),
  onRowClick: vi.fn(),
}

describe('MoleculeTable', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('renders molecule rows with status/activity indicators and forwards row clicks', () => {
    const onRowClick = vi.fn()
    const view = render(<MoleculeTable {...defaultProps} onRowClick={onRowClick} />)

    expect(screen.getByText('A')).toBeInTheDocument()
    expect(screen.queryByRole('checkbox')).toBeNull()

    fireEvent.click(screen.getByText('A'))
    expect(onRowClick).toHaveBeenCalledWith(mockMolecules[0])

    // Auto-detected records surface the translated status label with its hint.
    view.rerender(
      <MoleculeTable
        {...defaultProps}
        molecules={[{ ...mockMolecules[0], status: 'pending' }]}
      />,
    )
    expect(screen.getByText('mol.status.pending')).toHaveAttribute(
      'title',
      '模型自动识别结果，尚未人工修正',
    )

    // Records without activity are flagged as missing it.
    view.rerender(
      <MoleculeTable
        {...defaultProps}
        molecules={[{ ...mockMolecules[0], activity: null }]}
      />,
    )
    expect(screen.getByText('mol.activityMissing')).toBeInTheDocument()
  })
})