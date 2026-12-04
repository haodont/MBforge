/** The goal card (plan §5: `goal` stays resident, §4.1: lifecycle verbs only).
 *
 *  Everything on it came from the engine's own goal record — the reducer never
 *  infers progress, it only merges the `requirements` a `progress` event resends.
 */

import { useTranslation } from 'react-i18next'

import Badge from '@/components/ui/Badge'
import BodyText from '@/components/ui/BodyText'
import Caption from '@/components/ui/Caption'
import CollapsibleSection from '@/components/ui/CollapsibleSection'
import { Panel } from '@/components/ui/Panel'
import type { GoalCardView } from './useAgentStream'
import type { RequirementStatus } from '@/api/http/agent'

const STATUS_TONE: Record<RequirementStatus, 'neutral' | 'info' | 'success' | 'danger'> = {
  pending: 'neutral',
  doing: 'info',
  done: 'success',
  blocked: 'danger',
}

function List({ title, items }: { title: string; items: string[] | null | undefined }) {
  if (!items || items.length === 0) return null
  return (
    <div className="agent-goal__list">
      <Caption truncate>{title}</Caption>
      <ul>{items.map((item) => <li key={item}>{item}</li>)}</ul>
    </div>
  )
}

export default function GoalCard({ goal }: { goal: GoalCardView | null }) {
  const { t } = useTranslation()
  if (!goal) return null
  const requirements = goal.snapshot.requirements ?? []
  const done = requirements.filter((item) => item.status === 'done').length
  const closed = goal.action === 'complete' || goal.action === 'cancel'

  return (
    <Panel
      className="agent-goal"
      title={
        <span className="agent-goal__title">
          {t('agent.goal.title')}
          <Badge tone={closed ? (goal.action === 'complete' ? 'success' : 'warning') : 'info'} size="sm">
            {t(`agent.goal.${goal.action}`)}
          </Badge>
        </span>
      }
      actions={requirements.length > 0
        ? <Caption>{`${done}/${requirements.length}`}</Caption>
        : undefined}
    >
      <BodyText size="sm">{goal.snapshot.title}</BodyText>
      {goal.snapshot.objective && (
        <Caption className="agent-goal__objective">{goal.snapshot.objective}</Caption>
      )}
      {requirements.length > 0 && (
        <ul className="agent-goal__requirements">
          {requirements.map((requirement) => (
            <li key={requirement.id}>
              <Badge tone={STATUS_TONE[requirement.status]} size="sm">
                {t(`agent.goal.status.${requirement.status}`)}
              </Badge>
              <span className="agent-goal__requirement">
                {requirement.text}
                {requirement.note && <Caption className="agent-goal__note"> · {requirement.note}</Caption>}
                {requirement.evidence && <Caption className="agent-goal__note"> · {requirement.evidence}</Caption>}
              </span>
            </li>
          ))}
        </ul>
      )}
      {goal.summary && <BodyText size="sm" className="agent-goal__summary">{goal.summary}</BodyText>}
      {(goal.snapshot.constraints?.length ?? 0) > 0 || (goal.snapshot.non_goals?.length ?? 0) > 0 ? (
        <CollapsibleSection title={t('agent.goal.scope')} defaultOpen={false}>
          <List title={t('agent.goal.constraints')} items={goal.snapshot.constraints} />
          <List title={t('agent.goal.nonGoals')} items={goal.snapshot.non_goals} />
        </CollapsibleSection>
      ) : null}
      <List title={t('agent.goal.verified')} items={goal.verification} />
      <List title={t('agent.goal.unmet')} items={goal.unmet} />
      <List title={t('agent.goal.risks')} items={goal.risks} />
      {goal.reason && <Caption className="agent-goal__reason">{goal.reason}</Caption>}
    </Panel>
  )
}
