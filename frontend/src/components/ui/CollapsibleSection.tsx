import { useState, type ReactNode } from 'react'
import { motion, AnimatePresence } from 'framer-motion'
import { ChevronRightIcon } from '../icons'

export interface CollapsibleSectionProps {
  title: ReactNode
  children: React.ReactNode
  defaultOpen?: boolean
  badge?: string | number
  style?: React.CSSProperties
  /** Controlled open state. Omit to let the section own it (`defaultOpen`). */
  open?: boolean
  onOpenChange?: (open: boolean) => void
  /** Quiet variant for secondary disclosures inside a row. */
  compact?: boolean
}

export default function CollapsibleSection({
  title,
  children,
  defaultOpen = true,
  badge,
  style,
  open,
  onOpenChange,
  compact = false,
}: CollapsibleSectionProps) {
  const [uncontrolledOpen, setUncontrolledOpen] = useState(defaultOpen)
  const isOpen = open ?? uncontrolledOpen

  const toggle = (): void => {
    const next = !isOpen
    if (open === undefined) setUncontrolledOpen(next)
    onOpenChange?.(next)
  }

  return (
    <div style={style}>
      <div
        role="button"
        tabIndex={0}
        aria-expanded={isOpen}
        onClick={toggle}
        onKeyDown={(event) => {
          if (event.key !== 'Enter' && event.key !== ' ') return
          event.preventDefault()
          toggle()
        }}
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          padding: compact ? '4px 0' : '12px 0',
          cursor: 'pointer',
          userSelect: 'none',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
          <motion.div
            animate={{ rotate: isOpen ? 90 : 0 }}
            transition={{ duration: 0.2 }}
          >
            <ChevronRightIcon size={14} style={{ color: 'var(--text-muted)' }} />
          </motion.div>
          <span style={compact
            ? { fontWeight: 500, fontSize: 'var(--text-sm)', color: 'var(--text-muted)' }
            : { fontWeight: 600, fontSize: 'var(--text-md)' }}
          >
            {title}
          </span>
          {badge !== undefined && (
            <span style={{
              fontSize: 'var(--text-xs)',
              fontVariantNumeric: 'tabular-nums',
              padding: '2px 6px',
              background: 'var(--bg-elevated)',
              borderRadius: 'var(--radius-pill)',
              color: 'var(--text-secondary)',
            }}>
              {badge}
            </span>
          )}
        </div>
      </div>
      
      <AnimatePresence initial={false}>
        {isOpen && (
          <motion.div
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: 'auto', opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            transition={{ duration: 0.2 }}
            style={{ overflow: 'hidden' }}
          >
            {children}
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  )
}
