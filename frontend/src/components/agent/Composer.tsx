/** The composer: prompt, steer-while-busy, queued follow-up, abort (§7 W2).
 *
 *  Every button posts one of the five session actions and nothing else: the library
 *  is still written only through a capability the model invokes, so this box never
 *  reaches a write endpoint (plan §8 invariant 2). The queue list is rendered from the
 *  `queue_pending` snapshot, so what is waiting is what the engine says is waiting.
 *
 *  Images are prompt content, not library references: the browser reads the file and
 *  sends inline base64 with `PromptAction.images`. They are only attached to a new
 *  turn; a steering message has no image channel, so the attach control is disabled
 *  while the engine is busy.
 */

import { useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { useTranslation } from 'react-i18next'

import Badge from '@/components/ui/Badge'
import Button from '@/components/ui/Button'
import Caption from '@/components/ui/Caption'
import CollapsibleSection from '@/components/ui/CollapsibleSection'
import { ImageIcon, SendIcon, XIcon } from '@/components/icons'
import type { ImagePart } from '@/api/http/agent'

const MAX_IMAGES = 4
const MAX_IMAGE_BYTES = 6 * 1024 * 1024
const IMAGE_TYPES: Record<string, true | undefined> = {
  'image/png': true,
  'image/jpeg': true,
  'image/webp': true,
  'image/gif': true,
}

export interface ComposerProps {
  busy: boolean
  /** No engine to talk to: the box explains itself instead of 404-ing. */
  disabled: boolean
  steering: string[]
  followUp: string[]
  /** A prompt handed over from another surface (e.g. the review center). */
  initialDraft?: string
  onPrompt: (text: string, images: ImagePart[]) => Promise<void>
  onSteer: (text: string) => Promise<void>
  onFollowUp: (text: string) => Promise<void>
  onAbort: () => Promise<void>
}

async function readImage(file: File): Promise<ImagePart> {
  const dataUrl = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => {
      if (typeof reader.result === 'string') resolve(reader.result)
      else reject(new Error('image read produced no data URL'))
    }
    reader.onerror = () => reject(reader.error ?? new Error('image could not be read'))
    reader.readAsDataURL(file)
  })
  const comma = dataUrl.indexOf(',')
  if (comma < 0) throw new Error('image read produced no payload')
  return {
    type: 'image',
    mime_type: file.type,
    data_base64: dataUrl.slice(comma + 1),
  }
}

export default function Composer({
  busy,
  disabled,
  steering,
  followUp,
  initialDraft,
  onPrompt,
  onSteer,
  onFollowUp,
  onAbort,
}: ComposerProps) {
  const { t } = useTranslation()
  const [text, setText] = useState(initialDraft ?? '')
  const [images, setImages] = useState<ImagePart[]>([])
  const [attachmentError, setAttachmentError] = useState<string | null>(null)
  const [sending, setSending] = useState(false)
  const inputRef = useRef<HTMLTextAreaElement>(null)
  const fileRef = useRef<HTMLInputElement>(null)
  const queued = steering.length + followUp.length

  // The review center can hand over a draft while this page is already mounted,
  // so the initial state alone is not enough.
  useEffect(() => {
    if (initialDraft) setText(initialDraft)
  }, [initialDraft])

  // Grow with the prompt up to a readable cap instead of hiding the tail of a
  // multi-line question behind a fixed two-row box.
  useEffect(() => {
    const node = inputRef.current
    if (!node) return
    node.style.height = 'auto'
    node.style.height = `${Math.min(node.scrollHeight, 200)}px`
  }, [text])

  const addFiles = async (files: FileList | File[]): Promise<void> => {
    setAttachmentError(null)
    const accepted: ImagePart[] = []
    for (const file of Array.from(files)) {
      if (images.length + accepted.length >= MAX_IMAGES) {
        setAttachmentError(t('agent.composer.imageLimit', { n: MAX_IMAGES }))
        break
      }
      if (!IMAGE_TYPES[file.type]) {
        setAttachmentError(t('agent.composer.imageType'))
        continue
      }
      if (file.size > MAX_IMAGE_BYTES) {
        setAttachmentError(t('agent.composer.imageSize'))
        continue
      }
      try {
        accepted.push(await readImage(file))
      } catch {
        setAttachmentError(t('agent.composer.imageRead'))
      }
    }
    if (accepted.length > 0) setImages(current => [...current, ...accepted])
  }

  const submit = async (kind: 'prompt' | 'steer' | 'followUp'): Promise<void> => {
    const value = text.trim()
    const attached = kind === 'prompt' ? images : []
    if (sending || (value === '' && attached.length === 0)) return
    setSending(true)
    setText('')
    if (kind === 'prompt') {
      setImages([])
      setAttachmentError(null)
    }
    inputRef.current?.focus()
    try {
      if (kind === 'prompt') await onPrompt(value, attached)
      else if (kind === 'steer') await onSteer(value)
      else await onFollowUp(value)
    } finally {
      setSending(false)
    }
  }

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>): void => {
    if (event.key !== 'Enter' || event.shiftKey) return
    event.preventDefault()
    void submit(busy ? 'steer' : 'prompt')
  }

  const canSend =
    !disabled &&
    !sending &&
    (busy ? text.trim() !== '' : text.trim() !== '' || images.length > 0)

  return (
    <section className="agent-composer" aria-label={t('agent.composer.label')}>
      {(queued > 0) && (
        <CollapsibleSection
          title={t('agent.composer.queued', { n: queued })}
          defaultOpen={false}
          badge={queued}
        >
          {steering.length > 0 && (
            <div className="agent-composer__queue">
              <Caption truncate>{t('agent.composer.steering')}</Caption>
              <ul>{steering.map((item, index) => <li key={`steer:${index}`}>{item}</li>)}</ul>
            </div>
          )}
          {followUp.length > 0 && (
            <div className="agent-composer__queue">
              <Caption truncate>{t('agent.composer.followUp')}</Caption>
              <ul>{followUp.map((item, index) => <li key={`follow:${index}`}>{item}</li>)}</ul>
            </div>
          )}
        </CollapsibleSection>
      )}
      {images.length > 0 && (
        <div className="agent-composer__attachments">
          {images.map((image, index) => (
            <div className="agent-composer__attachment" key={`${image.mime_type}:${index}`}>
              <img
                src={`data:${image.mime_type};base64,${image.data_base64}`}
                alt={t('agent.composer.attachmentAlt', { n: index + 1 })}
              />
              <Button
                variant="ghost"
                size="sm"
                className="agent-composer__attachment-remove"
                icon={<XIcon size={12} />}
                ariaLabel={t('agent.composer.removeAttachment', { n: index + 1 })}
                onClick={() => setImages(current => current.filter((_, i) => i !== index))}
              />
            </div>
          ))}
        </div>
      )}
      {attachmentError && (
        <Caption color="var(--danger)" className="agent-composer__error">
          {attachmentError}
        </Caption>
      )}
      <textarea
        ref={inputRef}
        className="ui-input agent-composer__input"
        value={text}
        rows={2}
        disabled={disabled}
        placeholder={disabled ? t('agent.composer.offline') : busy ? t('agent.composer.placeholderBusy') : t('agent.composer.placeholderIdle')}
        onChange={(event) => setText(event.target.value)}
        onKeyDown={onKeyDown}
        onPaste={(event) => {
          const files = event.clipboardData.files
          if (files.length === 0) return
          event.preventDefault()
          void addFiles(files)
        }}
        aria-label={t('agent.composer.label')}
      />
      <input
        ref={fileRef}
        className="agent-composer__file"
        type="file"
        accept="image/png,image/jpeg,image/webp,image/gif"
        multiple
        tabIndex={-1}
        onChange={(event) => {
          if (event.target.files) void addFiles(event.target.files)
          event.target.value = ''
        }}
      />
      <div className="agent-composer__actions">
        <Caption>{busy ? t('agent.composer.hintBusy') : t('agent.composer.hintIdle')}</Caption>
        <div className="agent-composer__buttons">
          {busy && queued > 0 && <Badge tone="info" size="sm">{t('agent.composer.queued', { n: queued })}</Badge>}
          <Button
            variant="ghost"
            size="sm"
            className="agent-composer__attach"
            icon={<ImageIcon size={15} />}
            disabled={disabled || busy || sending || images.length >= MAX_IMAGES}
            ariaLabel={t('agent.composer.attach')}
            title={t('agent.composer.attachHint')}
            onClick={() => fileRef.current?.click()}
          />
          {busy && (
            <>
              <Button variant="secondary" size="sm" disabled={disabled || !text.trim()}
                onClick={() => void submit('followUp')}>
                {t('agent.composer.followUpButton')}
              </Button>
              <Button variant="danger" size="sm" icon={<XIcon size={14} />} onClick={() => void onAbort()}>
                {t('agent.composer.abort')}
              </Button>
            </>
          )}
          <Button variant="primary" size="sm" icon={<SendIcon size={14} />}
            disabled={!canSend} loading={sending}
            onClick={() => void submit(busy ? 'steer' : 'prompt')}>
            {busy ? t('agent.composer.steer') : t('agent.composer.send')}
          </Button>
        </div>
      </div>
    </section>
  )
}
