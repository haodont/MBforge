/** The offline state: named, not a blank page (plan §2, §11 risk 3).
 *
 *  Two different things look like a dead chat and they need different commands: no
 *  HTTP answer at all (the backend, or the `/api/v1/agent` routes, are not running)
 *  versus a backend that answers `engine:"offline"` or `"failed"` because the
 *  in-process engine could not start. Neither is retried silently — a failure that
 *  fixes itself is a failure nobody can read.
 */

import { useTranslation } from 'react-i18next'

import Caption from '@/components/ui/Caption'
import EmptyState from '@/components/ui/EmptyState'
import InlineAlert from '@/components/ui/InlineAlert'
import { BotIcon } from '@/components/icons'

export type OfflineVariant = 'backend' | 'engine' | 'failed'

export default function EngineOffline({
  variant,
  detail,
  onRetry,
}: {
  variant: OfflineVariant
  detail: string | null
  onRetry: () => void
}) {
  const { t } = useTranslation()
  const command = 'npm --prefix frontend run dev:all'
  const messageKey =
    variant === 'backend'
      ? 'agent.offline.backend'
      : variant === 'failed'
        ? 'agent.offline.failed'
        : 'agent.offline.engine'

  return (
    <div className="agent-offline">
      <EmptyState
        message={t(messageKey)}
        icon={<BotIcon size={28} />}
        action={{ label: t('agent.offline.retry'), onClick: onRetry }}
      />
      <InlineAlert tone="warning" title={t('agent.offline.start')}>
        <p className="agent-offline__line">
          <code>{command}</code>
        </p>
        <Caption>{t('agent.offline.note')}</Caption>
        {detail && <Caption className="agent-offline__detail">{detail}</Caption>}
      </InlineAlert>
    </div>
  )
}
