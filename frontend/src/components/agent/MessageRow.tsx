/** One settled or streaming message (plan §15.4).
 *
 *  Body rendering is the repository's existing chat markdown — GFM, KaTeX inline
 *  math, SMILES-aware code and Mermaid/MoleCode blocks — reused rather than forked.
 *  Raw HTML is deliberately NOT enabled here (unlike the document viewer): a chat body
 *  is model text, and `rehype-raw` would let it carry markup the workbench then runs.
 *
 *  Layout follows the conversation, not the event log: a prompt is a right-aligned
 *  bubble, an answer is a left-aligned one, and engine-injected context keeps its
 *  collapsed section. The row is memoized because the reducer preserves every
 *  untouched row object, so a streaming delta only re-renders the row it changes.
 */

import { memo, useEffect, useRef, useState, type ReactNode } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { useTranslation } from 'react-i18next'

import Badge from '@/components/ui/Badge'
import Button from '@/components/ui/Button'
import CollapsibleSection from '@/components/ui/CollapsibleSection'
import { CheckIcon, CopyIcon } from '@/components/icons'
import { renderInlineLatex } from '@/components/chat/chatUtils'
import { MermaidAwareCodeBlock } from '@/components/chat/markdownExtensions'
import EvidenceChip from './EvidenceChip'
import type { MessageRowView } from './useAgentStream'
import type { ImagePart, MessageRole } from '@/api/http/agent'

const ROLE_TONE: Record<MessageRole, 'info' | 'neutral' | 'warning' | 'success'> = {
  user: 'info',
  assistant: 'neutral',
  tool: 'neutral',
  bash: 'warning',
  custom: 'neutral',
  summary: 'success',
}

/** Markdown with the chat extensions, shared by every text body on this page. */
export function AgentMarkdown({ text }: { text: string }) {
  return (
    <div className="agent-markdown">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          code: MermaidAwareCodeBlock as never,
          p: ({ children }: { children?: ReactNode }) => <p>{renderInlineLatex(children)}</p>,
          li: ({ children }: { children?: ReactNode }) => <li>{renderInlineLatex(children)}</li>,
          // A wide evidence table must scroll inside the bubble, not stretch the row.
          table: ({ children }: { children?: ReactNode }) => (
            <div className="agent-markdown__table"><table>{children}</table></div>
          ),
        }}
      >
        {text}
      </ReactMarkdown>
    </div>
  )
}

/** Copy the settled body without pretending the thinking trace is part of it. */
function CopyButton({ text }: { text: string }) {
  const { t } = useTranslation()
  const [copied, setCopied] = useState(false)
  const timer = useRef<number | null>(null)

  useEffect(
    () => () => {
      if (timer.current !== null) window.clearTimeout(timer.current)
    },
    [],
  )

  const copy = async (): Promise<void> => {
    try {
      await navigator.clipboard.writeText(text)
    } catch {
      return
    }
    setCopied(true)
    if (timer.current !== null) window.clearTimeout(timer.current)
    timer.current = window.setTimeout(() => setCopied(false), 1_500)
  }

  const label = copied ? t('agent.copied') : t('agent.copy')
  return (
    <Button
      variant="ghost"
      size="sm"
      className="agent-message__copy"
      icon={copied ? <CheckIcon size={13} /> : <CopyIcon size={13} />}
      ariaLabel={label}
      title={label}
      onClick={() => void copy()}
    />
  )
}

function MessageRow({ row, libraryRoot }: { row: MessageRowView; libraryRoot: string }) {
  const { t } = useTranslation()
  const images = (row.parts ?? []).filter(
    (part): part is ImagePart => part.type === 'image',
  )
  const injected = row.role === 'custom' || row.role === 'summary'

  return (
    <article
      className={`agent-row agent-message agent-message--${row.role}${row.streaming ? ' agent-message--streaming' : ''}`}
    >
      <header className="agent-message__meta">
        <Badge tone={ROLE_TONE[row.role]} size="sm">{t(`agent.role.${row.role}`)}</Badge>
        {row.streaming && <Badge tone="loading" size="sm" dot>{t('agent.streaming')}</Badge>}
        {row.local && !row.streaming && <Badge tone="neutral" size="sm">{t('agent.queued')}</Badge>}
        {row.text !== '' && !row.streaming && <CopyButton text={row.text} />}
      </header>
      {row.thinking && (
        <CollapsibleSection title={t('agent.thinking')} defaultOpen={false}>
          <AgentMarkdown text={row.thinking} />
        </CollapsibleSection>
      )}
      {row.text &&
        (injected ? (
          // Engine-injected context is not something the person said or the agent
          // answered; left as prose it buries the turn it belongs to (§16.0b).
          <CollapsibleSection title={t('agent.injected')} defaultOpen={false}>
            <AgentMarkdown text={row.text} />
          </CollapsibleSection>
        ) : (
          <div className="agent-message__body">
            <AgentMarkdown text={row.text} />
          </div>
        ))}
      {images.map((image, index) => (
        <img
          key={`${row.id}:${index}`}
          className="agent-message__image"
          alt={t('agent.image.alt')}
          src={`data:${image.mime_type};base64,${image.data_base64}`}
        />
      ))}
      {row.evidence.length > 0 && (
        <div className="agent-row__evidence">
          {row.evidence.map((evidence) => (
            <EvidenceChip key={evidence.id} evidence={evidence} libraryRoot={libraryRoot} />
          ))}
        </div>
      )}
    </article>
  )
}

export default memo(MessageRow)
