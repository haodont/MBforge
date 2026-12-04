/** Query key factory — centralised, typed, and collocation-friendly.
 *
 *  Usage:
 *    queryClient.invalidateQueries({ queryKey: queryKeys.documents.all })
 *    const { data } = useQuery({ queryKey: queryKeys.documents.list(), … })
 */

export const queryKeys = {
  library: {
    all: ['library'] as const,
    status: () => [...queryKeys.library.all, 'status'] as const,
    /** A bare evidence id resolved to its document, page and bbox. */
    evidence: (libraryRoot: string, evidenceId: string) =>
      [...queryKeys.library.all, 'evidence', libraryRoot, evidenceId] as const,
  },

  documents: {
    all: ['documents'] as const,
    list: () => [...queryKeys.documents.all, 'list'] as const,
    markdown: (docId: string, libraryRoot: string) =>
      [...queryKeys.documents.all, 'markdown', docId, libraryRoot] as const,
    patentFacts: (docId: string, libraryRoot: string) =>
      [...queryKeys.documents.all, 'patent-facts', docId, libraryRoot] as const,
    evidence: (docId: string, page: number, libraryRoot: string) =>
      [...queryKeys.documents.all, 'evidence', docId, page, libraryRoot] as const,
  },

  ingest: {
    all: ['ingest'] as const,
    queue: (libraryRoot: string) =>
      [...queryKeys.ingest.all, 'queue', libraryRoot] as const,
    logs: (libraryRoot: string, docId: string) =>
      [...queryKeys.ingest.all, 'logs', libraryRoot, docId] as const,
    workerStatus: () =>
      [...queryKeys.ingest.all, 'worker-status'] as const,
  },

  pdf: {
    all: ['pdf'] as const,
    overlay: (libraryRoot: string, docId: string, path: string) =>
      [...queryKeys.pdf.all, 'overlay', libraryRoot, docId, path] as const,
  },

  molecules: {
    all: ['molecules'] as const,
    list: (libraryRoot: string) =>
      [...queryKeys.molecules.all, 'list', libraryRoot] as const,
    page: (libraryRoot: string, params: unknown) =>
      [...queryKeys.molecules.all, 'page', libraryRoot, params] as const,
    detail: (libraryRoot: string, molId: string) =>
      [...queryKeys.molecules.all, 'detail', libraryRoot, molId] as const,
    stats: (libraryRoot: string) =>
      [...queryKeys.molecules.all, 'stats', libraryRoot] as const,
    corrections: (libraryRoot: string, molId: string) =>
      [...queryKeys.molecules.all, 'corrections', libraryRoot, molId] as const,
    byLocation: (
      libraryRoot: string,
      docId: string,
      page: number,
      bbox: [number, number, number, number] | null,
    ) =>
      [...queryKeys.molecules.all, 'by-location', libraryRoot, docId, page, bbox] as const,
    descriptors: (smiles: string) =>
      [...queryKeys.molecules.all, 'descriptors', smiles] as const,
    svg: (smiles: string, width: number, height: number) =>
      [...queryKeys.molecules.all, 'svg', smiles, width, height] as const,
  },

  docs: {
    all: ['docs'] as const,
    index: () => [...queryKeys.docs.all, 'index'] as const,
    page: (slug: string) => [...queryKeys.docs.all, 'page', slug] as const,
  },

  settings: {
    all: ['settings'] as const,
    llm: () => [...queryKeys.settings.all, 'llm'] as const,
    catalog: () => [...queryKeys.settings.all, 'catalog'] as const,
    provider: (providerId: string) =>
      [...queryKeys.settings.all, 'catalog', 'provider', providerId] as const,
  },

  review: {
    all: ['review'] as const,
    queue: (
      libraryRoot: string,
      filters: { kind?: string; status?: string; docId?: string; page?: number; pageSize?: number },
    ) => [...queryKeys.review.all, 'queue', libraryRoot, filters] as const,
    stats: (libraryRoot: string) =>
      [...queryKeys.review.all, 'stats', libraryRoot] as const,
    history: (libraryRoot: string, entityId: string) =>
      [...queryKeys.review.all, 'history', libraryRoot, entityId] as const,
  },

} as const
