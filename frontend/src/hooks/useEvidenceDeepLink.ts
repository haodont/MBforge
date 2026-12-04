import { useEffect } from 'react'
import { useTranslation } from 'react-i18next'
import { useLocation, useNavigate } from 'react-router-dom'
import { useAppContext } from '@/context/AppContext'
import { getEvidenceLocation } from '@/api/http/library'
import { documentEntry } from '@/utils/documentEntry'
import { parseEvidenceDeepLink } from '@/utils/evidenceDeepLink'
import { toast } from '@/components/ui'

/** Prefix of the agent's short citation link: `/e/<evidence_id>`. */
const SHORT_LINK_PREFIX = '/e/'

/**
 * Open a document tab at a cited evidence location when the agent hands off
 * a link. Two shapes are accepted:
 *
 * - `/open?doc=&page=&bbox=&evidence=` — the legacy long form;
 * - `/e/<evidence_id>` — the short form, where the id is resolved through the
 *   API, so no document id, page or bbox has to travel in the URL.
 *
 * Mounted once in the app shell so it fires whether or not a tab is active.
 */
export function useEvidenceDeepLink(): void {
  const { libraryRoot, openTab } = useAppContext()
  const location = useLocation()
  const navigate = useNavigate()
  const { t } = useTranslation()

  useEffect(() => {
    if (location.pathname !== '/open') return
    const target = parseEvidenceDeepLink(location.search)
    if (!target || !libraryRoot) return
    openTab({
      type: 'document',
      title: target.docId,
      doc: documentEntry(target.docId),
      libraryRoot,
      initialPage: target.page,
      initialBbox: target.bbox,
      initialEvidenceId: target.evidenceId,
    })
    void navigate('/workspace', { replace: true })
  }, [location.pathname, location.search, libraryRoot, openTab, navigate])

  const shortPath = location.pathname.startsWith(SHORT_LINK_PREFIX)
    ? location.pathname
    : ''
  useEffect(() => {
    if (!shortPath) return
    if (!libraryRoot) return
    let evidenceId: string
    try {
      evidenceId = decodeURIComponent(shortPath.slice(SHORT_LINK_PREFIX.length))
    } catch {
      toast.error(t('agent.evidence.unresolved'))
      void navigate('/workspace', { replace: true })
      return
    }
    // A plain object carries the cancel flag: the cleanup below can flip it in
    // place, so a resolved request that outlives the route cannot reopen a tab.
    const guard = { cancelled: false }
    void (async () => {
      try {
        const resolved = await getEvidenceLocation(evidenceId, libraryRoot)
        if (guard.cancelled) return
        openTab({
          type: 'document',
          title: resolved.doc_id,
          doc: documentEntry(resolved.doc_id),
          libraryRoot,
          initialPage: resolved.page,
          initialBbox: resolved.bbox,
          initialEvidenceId: resolved.evidence_id,
        })
        void navigate('/workspace', { replace: true })
      } catch {
        // Keep the reader out of an empty resolver route and say which id failed
        // instead of silently leaving the loading placeholder on screen.
        toast.error(`${t('agent.evidence.unresolved')}: ${evidenceId}`)
        void navigate('/workspace', { replace: true })
      }
    })()
    return () => {
      guard.cancelled = true
    }
  }, [shortPath, libraryRoot, openTab, navigate, t])
}
