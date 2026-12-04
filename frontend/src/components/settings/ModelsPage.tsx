/** Model settings — the workbench's human-owned write surface.
 *
 *  The page lists saved OpenAI-compatible endpoints, adds/edits one, tests the
 *  draft against the same PydanticAI model the agent uses, and switches the
 *  active profile. Reads never receive a stored API key; an edit keeps it unless
 *  the user types a replacement or explicitly clears it.
 */

import { useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { useQueryClient } from '@tanstack/react-query'

import Badge from '@/components/ui/Badge'
import Button from '@/components/ui/Button'
import Caption from '@/components/ui/Caption'
import Card from '@/components/ui/Card'
import CollapsibleSection from '@/components/ui/CollapsibleSection'
import EmptyState from '@/components/ui/EmptyState'
import { ErrorState } from '@/components/ui/ErrorState'
import InlineAlert from '@/components/ui/InlineAlert'
import Input from '@/components/ui/Input'
import { LoadingState } from '@/components/ui/LoadingState'
import Modal from '@/components/ui/Modal'
import PageContainer from '@/components/ui/PageContainer'
import PageTitle from '@/components/ui/PageTitle'
import Select from '@/components/ui/Select'
import Switch from '@/components/ui/Switch'
import { EditIcon, PlusIcon, RefreshCwIcon, TrashIcon } from '@/components/icons'
import { showToast } from '@/hooks/useToast'
import { queryKeys } from '@/api/query/keys'
import { useLlmCatalog, useLlmProviderCatalog, useLlmSettings } from '@/api/query/hooks'
import {
  activateLlmProfile,
  createLlmProfile,
  deleteLlmProfile,
  refreshLlmCatalog,
  testLlmProfile,
  updateLlmProfile,
  type LlmProfile,
  type LlmProfileInput,
  type LlmSettings,
  type LlmTestResult,
} from '@/api/http/settings'
import './ModelsPage.css'

interface FormState {
  provider: string
  name: string
  model: string
  base_url: string
  api_key: string
  temperature: string
  top_p: string
  max_tokens: string
  request_timeout: string
  context_window: string
}

const EMPTY_FORM: FormState = {
  provider: 'openai_compatible',
  name: '',
  model: '',
  base_url: 'https://api.openai.com/v1',
  api_key: '',
  temperature: '0.7',
  top_p: '1',
  max_tokens: '',
  request_timeout: '60',
  context_window: '128000',
}

function formFromProfile(profile: LlmProfile): FormState {
  return {
    provider: profile.provider,
    name: profile.name,
    model: profile.model,
    base_url: profile.base_url,
    api_key: '',
    temperature: String(profile.temperature),
    top_p: String(profile.top_p),
    max_tokens: profile.max_tokens === null ? '' : String(profile.max_tokens),
    request_timeout: String(profile.request_timeout),
    context_window: String(profile.context_window),
  }
}

function numeric(value: string, fallback: number): number {
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : fallback
}

function errorMessage(error: unknown, fallback: string): string {
  return error instanceof Error && error.message ? error.message : fallback
}

function Field({
  label,
  hint,
  children,
}: {
  label: string
  hint?: string
  children: ReactNode
}) {
  return (
    <label className="model-form__field">
      <span className="model-form__label">{label}</span>
      {children}
      {hint && <Caption>{hint}</Caption>}
    </label>
  )
}

function reloadToast(
  t: (key: string, options?: Record<string, unknown>) => string,
  settings: LlmSettings,
  saved: boolean,
): void {
  const status = settings.agent_reload
  if (status === 'pending') {
    showToast(t('settings.models.savedPending'), 'info')
    return
  }
  if (status === 'failed') {
    showToast(t('settings.models.savedReloadFailed'), 'warning')
    return
  }
  if (status === 'applied' && saved) {
    showToast(t('settings.models.savedApplied'), 'success')
    return
  }
  showToast(saved ? t('settings.models.saved') : t('settings.models.savedApplied'), 'success')
}

export default function ModelsPage() {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const { data, isLoading, error, refetch } = useLlmSettings()

  const [editorOpen, setEditorOpen] = useState(false)
  const [editing, setEditing] = useState<LlmProfile | null>(null)
  const [form, setForm] = useState<FormState>(EMPTY_FORM)
  const [clearKey, setClearKey] = useState(false)
  const [formError, setFormError] = useState('')
  const [testResult, setTestResult] = useState<LlmTestResult | null>(null)
  const [saving, setSaving] = useState(false)
  const [testing, setTesting] = useState(false)
  const [actionId, setActionId] = useState<string | null>(null)
  const [deleteTarget, setDeleteTarget] = useState<LlmProfile | null>(null)
  const [deleting, setDeleting] = useState(false)
  const [catalogProviderId, setCatalogProviderId] = useState('')
  const [catalogModelId, setCatalogModelId] = useState('')
  const [refreshingCatalog, setRefreshingCatalog] = useState(false)
  const { data: providerCatalog, isLoading: modelsLoading, error: providerError } =
    useLlmProviderCatalog(catalogProviderId || null)
  const { data: catalog, isLoading: catalogLoading, error: catalogError } =
    useLlmCatalog(editorOpen)

  const profiles = data?.profiles ?? []
  const catalogProviders = (catalog?.providers ?? []).filter(
    provider =>
      provider.compatible &&
      (provider.api.length > 0 || provider.id === 'openai') &&
      !provider.api.includes('${'),
  )
  const selectedCatalogModel = providerCatalog?.models.find(
    model => model.id === catalogModelId,
  )

  const applyResult = (result: LlmSettings, saved: boolean) => {
    queryClient.setQueryData(queryKeys.settings.llm(), result)
    reloadToast(t, result, saved)
  }

  const setField = (key: keyof FormState, value: string) => {
    setForm(current => ({ ...current, [key]: value }))
    if (key === 'api_key') setClearKey(false)
    setTestResult(null)
  }

  const openCreate = () => {
    setEditing(null)
    setForm(EMPTY_FORM)
    setCatalogProviderId('')
    setCatalogModelId('')
    setClearKey(false)
    setFormError('')
    setTestResult(null)
    setEditorOpen(true)
  }

  const openEdit = (profile: LlmProfile) => {
    setEditing(profile)
    setForm(formFromProfile(profile))
    setCatalogProviderId('')
    setCatalogModelId('')
    setClearKey(false)
    setFormError('')
    setTestResult(null)
    setEditorOpen(true)
  }

  const closeEditor = () => {
    if (saving) return
    setEditorOpen(false)
  }

  const buildInput = (): LlmProfileInput | null => {
    if (!form.model.trim() || !form.base_url.trim()) {
      setFormError(t('settings.models.required'))
      return null
    }
    const input: LlmProfileInput = {
      provider: form.provider,
      name: form.name.trim(),
      model: form.model.trim(),
      base_url: form.base_url.trim(),
      temperature: numeric(form.temperature, 0.7),
      top_p: numeric(form.top_p, 1),
      max_tokens: form.max_tokens.trim() ? numeric(form.max_tokens, 0) || null : null,
      request_timeout: numeric(form.request_timeout, 60),
      context_window: numeric(form.context_window, 128000),
    }
    if (!editing) {
      input.api_key = form.api_key
    } else if (clearKey) {
      input.api_key = ''
    } else if (form.api_key) {
      input.api_key = form.api_key
    }
    return input
  }

  const handleCatalogProvider = (providerId: string) => {
    setCatalogProviderId(providerId)
    setCatalogModelId('')
    setTestResult(null)
    const provider = catalogProviders.find(item => item.id === providerId)
    if (!provider) return
    setForm(current => ({
      ...current,
      provider: provider.id,
      base_url:
        provider.api ||
        (provider.id === 'openai' ? 'https://api.openai.com/v1' : current.base_url),
      name: current.name || provider.name,
    }))
  }

  const handleCatalogModel = (modelId: string) => {
    setCatalogModelId(modelId)
    setTestResult(null)
    const model = providerCatalog?.models.find(item => item.id === modelId)
    if (!model) return
    setForm(current => ({
      ...current,
      model: model.id,
      context_window: model.context_window
        ? String(model.context_window)
        : current.context_window,
      max_tokens: model.max_tokens ? String(model.max_tokens) : current.max_tokens,
    }))
  }

  const handleRefreshCatalog = async () => {
    setRefreshingCatalog(true)
    try {
      const result = await refreshLlmCatalog()
      queryClient.setQueryData(queryKeys.settings.catalog(), result)
    } catch (err) {
      showToast(errorMessage(err, t('settings.models.catalogError')), 'error')
    } finally {
      setRefreshingCatalog(false)
    }
  }

  const handleSave = async () => {
    const input = buildInput()
    if (!input) return
    setSaving(true)
    setFormError('')
    try {
      const result = editing
        ? await updateLlmProfile(editing.id, input)
        : await createLlmProfile(input)
      applyResult(result, true)
      setEditorOpen(false)
    } catch (err) {
      const message = errorMessage(err, t('settings.models.saveFailed'))
      setFormError(message)
      showToast(message, 'error')
    } finally {
      setSaving(false)
    }
  }

  const handleTest = async () => {
    if (!form.model.trim() || !form.base_url.trim()) {
      setFormError(t('settings.models.testRequired'))
      return
    }
    setTesting(true)
    setFormError('')
    try {
      const result = await testLlmProfile({
        profile_id: editing?.id,
        model: form.model.trim(),
        base_url: form.base_url.trim(),
        ...(form.api_key ? { api_key: form.api_key } : {}),
        ...(editing && clearKey ? { api_key: '' } : {}),
        temperature: numeric(form.temperature, 0.7),
        top_p: numeric(form.top_p, 1),
        max_tokens: form.max_tokens.trim() ? numeric(form.max_tokens, 0) || null : null,
        request_timeout: numeric(form.request_timeout, 60),
        context_window: numeric(form.context_window, 128000),
      })
      setTestResult(result)
    } catch (err) {
      setTestResult({
        ok: false,
        latency_ms: 0,
        message: errorMessage(err, t('settings.models.testFailed')),
      })
    } finally {
      setTesting(false)
    }
  }

  const handleActivate = async (profile: LlmProfile) => {
    setActionId(profile.id)
    try {
      const result = await activateLlmProfile(profile.id)
      applyResult(result, false)
    } catch (err) {
      showToast(errorMessage(err, t('settings.models.activateFailed')), 'error')
    } finally {
      setActionId(null)
    }
  }

  const handleDelete = async () => {
    if (!deleteTarget) return
    setDeleting(true)
    try {
      const result = await deleteLlmProfile(deleteTarget.id)
      applyResult(result, false)
      setDeleteTarget(null)
    } catch (err) {
      showToast(errorMessage(err, t('settings.models.deleteFailed')), 'error')
    } finally {
      setDeleting(false)
    }
  }

  return (
    <PageContainer>
      <div className="models-page">
        <header className="models-page__head">
          <div className="models-page__head-copy">
            <PageTitle>{t('settings.models.title')}</PageTitle>
            <Caption>{t('settings.models.description')}</Caption>
          </div>
          <Button
            variant="primary"
            icon={<PlusIcon size={16} />}
            onClick={openCreate}
          >
            {t('settings.models.add')}
          </Button>
        </header>

        {isLoading ? (
          <LoadingState message={t('common.loading')} />
        ) : error ? (
          <ErrorState
            error={error}
            onRetry={() => {
              void refetch()
            }}
          />
        ) : profiles.length === 0 ? (
          <EmptyState
            message={t('settings.models.empty')}
            action={{ label: t('settings.models.add'), onClick: openCreate }}
          />
        ) : (
          <div className="models-page__grid">
            {profiles.map(profile => (
              <Card key={profile.id} className="model-card" padding={0}>
                <div className="model-card__body">
                  <div className="model-card__head">
                    <div>
                      <div className="model-card__name">
                        {profile.name || profile.model}
                      </div>
                      <Caption>{profile.model}</Caption>
                    </div>
                    {profile.active && (
                      <Badge tone="success" dot>
                        {t('settings.models.active')}
                      </Badge>
                    )}
                  </div>
                  <div className="model-card__meta">
                    <Caption>{t('settings.models.baseUrl')}</Caption>
                    <code title={profile.base_url}>{profile.base_url}</code>
                  </div>
                  <div className="model-card__meta">
                    <Caption>{t('settings.models.apiKey')}</Caption>
                    <span>
                      {profile.has_api_key
                        ? t('settings.models.keyStored')
                        : t('settings.models.keyMissing')}
                    </span>
                  </div>
                </div>
                <div className="model-card__actions">
                  {!profile.active && (
                    <Button
                      size="sm"
                      variant="secondary"
                      loading={actionId === profile.id}
                      onClick={() => void handleActivate(profile)}
                    >
                      {t('settings.models.setActive')}
                    </Button>
                  )}
                  <Button
                    size="sm"
                    variant="ghost"
                    icon={<EditIcon size={14} />}
                    onClick={() => openEdit(profile)}
                  >
                    {t('settings.models.edit')}
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    icon={<TrashIcon size={14} />}
                    disabled={profiles.length <= 1}
                    title={
                      profiles.length <= 1
                        ? t('settings.models.deleteLast')
                        : undefined
                    }
                    onClick={() => setDeleteTarget(profile)}
                  >
                    {t('settings.models.delete')}
                  </Button>
                </div>
              </Card>
            ))}
          </div>
        )}
      </div>

      <Modal
        open={editorOpen}
        onClose={closeEditor}
        title={editing ? t('settings.models.editTitle') : t('settings.models.addTitle')}
        width="min(680px, 92vw)"
        maxWidth={680}
        footer={
          <div className="model-form__footer">
            <Button
              variant="ghost"
              loading={testing}
              disabled={saving}
              onClick={() => void handleTest()}
            >
              {testing ? t('settings.models.testing') : t('settings.models.test')}
            </Button>
            <div className="model-form__footer-actions">
              <Button variant="ghost" disabled={saving} onClick={closeEditor}>
                {t('settings.models.cancel')}
              </Button>
              <Button
                variant="primary"
                loading={saving}
                disabled={testing}
                onClick={() => void handleSave()}
              >
                {saving ? t('settings.models.saving') : t('settings.models.save')}
              </Button>
            </div>
          </div>
        }
      >
        <div className="model-form">
          {formError && <InlineAlert tone="danger">{formError}</InlineAlert>}
          <div className="model-form__catalog">
            <div className="model-form__row">
              <Field label={t('settings.models.catalogProvider')}>
                <Select
                  value={catalogProviderId}
                  onChange={handleCatalogProvider}
                  options={catalogProviders.map(provider => ({
                    value: provider.id,
                    label: `${provider.name} (${provider.model_count})`,
                  }))}
                  placeholder={
                    catalogLoading
                      ? t('settings.models.catalogLoading')
                      : t('settings.models.catalogProviderPlaceholder')
                  }
                  disabled={catalogLoading}
                  ariaLabel={t('settings.models.catalogProvider')}
                />
              </Field>
              <Field label={t('settings.models.catalogModel')}>
                <Select
                  value={catalogModelId}
                  onChange={handleCatalogModel}
                  options={(providerCatalog?.models ?? []).map(model => ({
                    value: model.id,
                    label: model.name,
                  }))}
                  placeholder={
                    !catalogProviderId
                      ? t('settings.models.catalogSelectProvider')
                      : modelsLoading
                        ? t('settings.models.catalogLoading')
                        : t('settings.models.catalogModelPlaceholder')
                  }
                  disabled={!catalogProviderId || modelsLoading}
                  ariaLabel={t('settings.models.catalogModel')}
                />
              </Field>
            </div>
            <div className="model-form__catalog-actions">
              <Caption>{t('settings.models.catalogHint')}</Caption>
              <Button
                variant="ghost"
                size="sm"
                icon={<RefreshCwIcon size={14} />}
                loading={refreshingCatalog}
                disabled={catalogLoading}
                onClick={() => void handleRefreshCatalog()}
              >
                {t('settings.models.catalogRefresh')}
              </Button>
            </div>
            {(catalogError || providerError) && (
              <InlineAlert tone="warning">
                {t('settings.models.catalogError')}
              </InlineAlert>
            )}
            {selectedCatalogModel && !selectedCatalogModel.tool_call && (
              <InlineAlert tone="warning">
                {t('settings.models.catalogNoTools')}
              </InlineAlert>
            )}
          </div>
          <div className="model-form__row">
            <Field label={t('settings.models.name')}>
              <Input
                value={form.name}
                placeholder={t('settings.models.namePlaceholder')}
                onChange={event => setField('name', event.target.value)}
              />
            </Field>
            <Field label={t('settings.models.model')}>
              <Input
                value={form.model}
                placeholder={t('settings.models.modelPlaceholder')}
                onChange={event => setField('model', event.target.value)}
              />
            </Field>
          </div>
          <Field
            label={t('settings.models.baseUrl')}
            hint={t('settings.models.baseUrlHint')}
          >
            <Input
              value={form.base_url}
              placeholder="https://api.openai.com/v1"
              onChange={event => setField('base_url', event.target.value)}
            />
          </Field>
          <div className="model-form__field">
            <span className="model-form__label">{t('settings.models.apiKey')}</span>
            <div className="model-form__key">
              <Input
                type="password"
                value={form.api_key}
                ariaLabel={t('settings.models.apiKey')}
                placeholder={
                  editing?.has_api_key
                    ? t('settings.models.keyStored')
                    : t('settings.models.keyPlaceholder')
                }
                onChange={event => setField('api_key', event.target.value)}
              />
              {editing?.has_api_key && (
                <div className="model-form__clear">
                  <Switch
                    checked={clearKey}
                    onChange={checked => {
                      setClearKey(checked)
                      if (checked) setField('api_key', '')
                    }}
                    size="sm"
                    ariaLabel={t('settings.models.keyClear')}
                  />
                  <span>{t('settings.models.keyClear')}</span>
                </div>
              )}
            </div>
          </div>
          <CollapsibleSection title={t('settings.models.advanced')} defaultOpen={false}>
            <div className="model-form__row">
              <Field label={t('settings.models.temperature')}>
                <Input
                  type="number"
                  value={form.temperature}
                  min={0}
                  max={2}
                  step={0.1}
                  onChange={event => setField('temperature', event.target.value)}
                />
              </Field>
              <Field label={t('settings.models.topP')}>
                <Input
                  type="number"
                  value={form.top_p}
                  min={0}
                  max={1}
                  step={0.05}
                  onChange={event => setField('top_p', event.target.value)}
                />
              </Field>
            </div>
            <div className="model-form__row">
              <Field label={t('settings.models.maxTokens')}>
                <Input
                  type="number"
                  value={form.max_tokens}
                  min={1}
                  step={128}
                  placeholder="—"
                  onChange={event => setField('max_tokens', event.target.value)}
                />
              </Field>
              <Field label={t('settings.models.contextWindow')}>
                <Input
                  type="number"
                  value={form.context_window}
                  min={4096}
                  step={1024}
                  onChange={event => setField('context_window', event.target.value)}
                />
              </Field>
            </div>
            <Field label={t('settings.models.requestTimeout')}>
              <Input
                type="number"
                value={form.request_timeout}
                min={1}
                step={1}
                onChange={event => setField('request_timeout', event.target.value)}
              />
            </Field>
          </CollapsibleSection>
          {testResult && (
            <InlineAlert
              tone={testResult.ok ? 'success' : 'danger'}
              title={
                testResult.ok
                  ? t('settings.models.testOk')
                  : t('settings.models.testFailed')
              }
            >
              <div>{testResult.message}</div>
              {testResult.latency_ms > 0 && (
                <Caption>
                  {t('settings.models.testLatency', { ms: testResult.latency_ms })}
                </Caption>
              )}
            </InlineAlert>
          )}
        </div>
      </Modal>

      <Modal
        open={deleteTarget !== null}
        onClose={() => {
          if (!deleting) setDeleteTarget(null)
        }}
        title={t('settings.models.deleteTitle')}
        width="min(440px, 92vw)"
        maxWidth={440}
        height="auto"
        footer={
          <div className="model-form__footer-actions">
            <Button variant="ghost" disabled={deleting} onClick={() => setDeleteTarget(null)}>
              {t('settings.models.cancel')}
            </Button>
            <Button variant="danger" loading={deleting} onClick={() => void handleDelete()}>
              {t('settings.models.delete')}
            </Button>
          </div>
        }
      >
        <p className="model-delete-body">
          {t('settings.models.deleteBody', {
            name: deleteTarget?.name || deleteTarget?.model || '',
          })}
        </p>
      </Modal>
    </PageContainer>
  )
}
