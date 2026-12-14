import { computed, ref, watch } from 'vue'

/** Only the current project head can own editable buffers, including rebased tabs. */
export function isLatestRevision(revision, project) {
  return Boolean(revision?.revision_id && revision.project_id === project?.id &&
    revision.revision_id === project?.latest_revision_id)
}

/** Prepare the entire selection before publishing anything to the visible workspace. */
export async function readRevisionWorkspace(api, id, isCurrent) {
  const key = encodeURIComponent(id)
  // Both lists depend on the revision ID only. Load them alongside the source.
  const [revision, saved, reports] = await Promise.all([
    api(`/revisions/${key}`),
    api(`/manuals?revision_id=${key}`),
    api(`/reviews?revision_id=${key}`),
  ])
  if (!isCurrent()) return null
  if (revision.revision_id !== id) throw new Error('返回的源码版本与所选版本不同，请重新打开项目。')
  const manuals = saved.manuals || [], reviews = reports.reviews || []
  const [history, manual, review] = await Promise.all([
    api(`/projects/${encodeURIComponent(revision.project_id)}/revisions`),
    manuals.length ? api(`/manuals/${encodeURIComponent(manuals[0].id)}`) : null,
    reviews.length ? api(`/reviews/${encodeURIComponent(reviews[0].id)}`) : null,
  ])
  if (!isCurrent()) return null
  if (review && review.revision_id !== id) throw new Error('审查报告版本与当前代码不同，请从任务记录打开该报告。')
  const revisions = history.revisions || []
  const base = revisions.find(item => (item.id || item.revision_id) !== id)
  return { revision, revisions, manuals, reviews, manual, review, baseRevision: base?.id || base?.revision_id || '' }
}

/** Shared search terms for the symbol browser and call graph. */
export function symbolSearchText(symbol) {
  return [symbol.name, symbol.qualified_name, symbol.path, symbol.purpose, symbol.signature].join(' ').toLowerCase()
}

function groupCalls(calls, field) {
  const groups = new Map()
  for (const call of calls) {
    const id = call[field]
    if (!id) continue
    if (!groups.has(id)) groups.set(id, [])
    groups.get(id).push(call)
  }
  return groups
}

function pageOf(items, size, resetOn) {
  const page = ref(1)
  watch(resetOn, () => { page.value = 1 }, { flush: 'sync' })
  const pages = computed(() => Math.ceil(items.value.length / size))
  const visible = computed(() => items.value.slice((page.value - 1) * size, page.value * size))
  return { page, pages, visible }
}

/** Build each index lazily once per immutable source snapshot. Only render a page of matches. */
export function useRevisionLists({ program, tab, selectedId, symbolQuery, symbolFile, variableQuery, variableScope }) {
  const symbols = computed(() => program.value.symbols || [])
  const byId = computed(() => new Map(symbols.value.map(s => [s.id, s])))
  const selectedSymbol = computed(() => byId.value.get(selectedId.value))
  const outgoing = computed(() => groupCalls(program.value.calls || [], 'source'))
  const incoming = computed(() => groupCalls(program.value.calls || [], 'target'))
  const selectedCalls = computed(() => outgoing.value.get(selectedId.value) || [])
  const callers = computed(() => incoming.value.get(selectedId.value) || [])

  const searchTerms = computed(() => symbols.value.map(symbolSearchText))
  const filteredSymbols = computed(() => {
    const needle = symbolQuery.value.trim().toLowerCase(), file = symbolFile.value
    if (!needle && !file) return symbols.value
    const terms = needle && searchTerms.value
    return symbols.value.filter((s, index) => (!file || s.path === file) && (!needle || terms[index].includes(needle)))
  })
  const symbolPageSize = 100
  const symbolRows = pageOf(filteredSymbols, symbolPageSize, [program, symbolQuery, symbolFile])
  watch([tab, selectedId], ([view, id]) => {
    if (view !== 'symbols' || !id) return
    const position = filteredSymbols.value.indexOf(selectedSymbol.value)
    if (position >= 0) symbolRows.page.value = Math.floor(position / symbolPageSize) + 1
  })

  const variableSymbols = computed(() => symbols.value.filter(s => s.variables?.length))
  const allVariables = computed(() => variableSymbols.value.flatMap(symbol =>
    symbol.variables.map(variable => ({ ...variable, symbol, searchText: `${variable.name} ${symbol.name}`.toLowerCase() }))))
  const variables = computed(() => {
    const scope = variableScope.value, needle = variableQuery.value.toLowerCase()
    if (!scope && !needle) return allVariables.value
    return allVariables.value.filter(v => (!scope || v.symbol.id === scope) && (!needle || v.searchText.includes(needle)))
  })
  const variableRows = pageOf(variables, 20, [program, variableQuery, variableScope])
  return {
    symbols, byId, selectedSymbol, selectedCalls, callers, filteredSymbols, variableSymbols, variables,
    symbolPage: symbolRows.page, symbolPages: symbolRows.pages, visibleSymbols: symbolRows.visible,
    variablePage: variableRows.page, variablePages: variableRows.pages, visibleVariables: variableRows.visible,
  }
}
