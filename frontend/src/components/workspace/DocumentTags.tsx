/** Descriptive facts of a document as tags: language, text layer, family. */

import { useTranslation } from 'react-i18next'
import Badge from '@/components/ui/Badge'
import type { DocumentInfo } from '@/api/http/library'

export default function DocumentTags({ doc }: { doc: DocumentInfo }) {
  const { t } = useTranslation()
  const family = doc.family_of.trim()
  return (
    <span className="doc-tags">
      {doc.language && (
        <Badge tone="neutral" size="sm">
          {t(`doc.lang.${doc.language}`, { defaultValue: doc.language })}
        </Badge>
      )}
      {typeof doc.has_text_layer === 'boolean' && (
        <Badge tone={doc.has_text_layer ? 'info' : 'warning'} size="sm">
          {t(doc.has_text_layer ? 'doc.textLayer' : 'doc.scan')}
        </Badge>
      )}
      {family && (
        <Badge tone="neutral" size="sm" title={family} className="doc-tags__family">
          <span className="doc-tags__family-text">{t('doc.family', { id: family })}</span>
        </Badge>
      )}
    </span>
  )
}