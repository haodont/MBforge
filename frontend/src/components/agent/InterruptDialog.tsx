/** The interrupt dialog: all four methods, and it expires its own card (§6).
 *
 *  `confirm` answers a **boolean**, not the words "yes"/"no": the engine records
 *  `confirmed`, so a string here would answer a different question than was asked.
 *  A `timeout_ms` card is the client's responsibility — the engine auto-resolves at
 *  its deadline and sends nothing — so this component watches the clock and calls
 *  `onExpire` rather than waiting for an event that never arrives.
 */

import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'

import Badge from '@/components/ui/Badge'
import Button from '@/components/ui/Button'
import Caption from '@/components/ui/Caption'
import Input from '@/components/ui/Input'
import Modal from '@/components/ui/Modal'
import type { InterruptView } from './useAgentStream'

export interface InterruptDialogProps {
  interrupt: InterruptView
  onAnswer: (id: string, answer: string | boolean | null, cancelled?: boolean) => Promise<void>
  /** The engine's deadline passed with no answer: close the card locally. */
  onExpire: (id: string) => void
}

export default function InterruptDialog({ interrupt, onAnswer, onExpire }: InterruptDialogProps) {
  const { t } = useTranslation()
  const { ui } = interrupt
  const [value, setValue] = useState('')
  const [remaining, setRemaining] = useState<number | null>(null)
  const expiredRef = useRef(false)

  // An editor opens with the engine's draft in the box; nothing else prefills.
  useEffect(() => {
    setValue(ui.prefill ?? '')
  }, [interrupt.id, ui.prefill])

  useEffect(() => {
    if (interrupt.deadline === null) {
      setRemaining(null)
      return
    }
    const tick = (): void => {
      const left = interrupt.deadline !== null ? interrupt.deadline - Date.now() : null
      setRemaining(left)
      if (left !== null && left <= 0 && !expiredRef.current) {
        expiredRef.current = true
        onExpire(interrupt.id)
      }
    }
    tick()
    const timer = window.setInterval(tick, 1_000)
    return () => window.clearInterval(timer)
  }, [interrupt.deadline, interrupt.id, onExpire])

  const answer = (next: string | boolean | null, cancelled = false): void => {
    void onAnswer(interrupt.id, next, cancelled)
  }
  const title = ui.title || t('agent.interrupt.title')
  const seconds = remaining !== null ? Math.max(0, Math.ceil(remaining / 1000)) : null

  return (
    <Modal
      open
      onClose={() => answer(null, true)}
      width={520}
      title={title}
      footer={
        <div className="agent-interrupt__footer">
          {seconds !== null && (
            <Badge tone={seconds <= 5 ? 'danger' : 'warning'} size="sm">{`${seconds}s`}</Badge>
          )}
          <Caption>{seconds !== null ? t('agent.interrupt.expires', { seconds }) : t('agent.interrupt.waiting')}</Caption>
          <Button variant="ghost" size="sm" onClick={() => answer(null, true)}>
            {t('agent.interrupt.dismiss')}
          </Button>
        </div>
      }
    >
      {ui.message && <p className="agent-interrupt__message">{ui.message}</p>}
      {ui.method === 'select' && (
        <div className="agent-interrupt__options">
          {(ui.options ?? []).map((option, index) => (
            <Button key={`${option}:${index}`} variant="secondary" onClick={() => answer(option)}>
              {option}
            </Button>
          ))}
          {(ui.options ?? []).length === 0 && <Caption>{t('agent.interrupt.noOptions')}</Caption>}
        </div>
      )}
      {ui.method === 'confirm' && (
        <div className="agent-interrupt__options">
          {/* A boolean, because that is what the engine asks for. */}
          <Button variant="primary" onClick={() => answer(true)}>{t('agent.interrupt.confirm')}</Button>
          <Button variant="danger" onClick={() => answer(false)}>{t('agent.interrupt.decline')}</Button>
        </div>
      )}
      {ui.method === 'input' && (
        <div className="agent-interrupt__field">
          <Input
            autoFocus
            value={value}
            ariaLabel={title}
            placeholder={ui.placeholder ?? t('agent.interrupt.placeholder')}
            onChange={(event) => setValue(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && value.trim()) answer(value.trim())
            }}
          />
          <Button variant="primary" size="sm" disabled={!value.trim()} onClick={() => answer(value.trim())}>
            {t('agent.interrupt.answer')}
          </Button>
        </div>
      )}
      {ui.method === 'editor' && (
        <div className="agent-interrupt__field">
          <textarea
            className="ui-input agent-interrupt__editor"
            rows={6}
            value={value}
            aria-label={title}
            placeholder={ui.placeholder ?? t('agent.interrupt.placeholder')}
            onChange={(event) => setValue(event.target.value)}
          />
          <Button variant="primary" size="sm" disabled={!value.trim()} onClick={() => answer(value)}>
            {t('agent.interrupt.answer')}
          </Button>
        </div>
      )}
    </Modal>
  )
}
