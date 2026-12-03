/** Derive display relations from analyzer IDs only; never resolve a callee by its name. */
export function indexCalls(program = {}) {
  const symbols = (program.symbols || []).filter(symbol => symbol?.id)
  const byId = new Map(symbols.map(symbol => [symbol.id, symbol]))
  const calls = (program.calls || []).map((call, index) => {
    const caller = byId.get(call.source) || null
    const candidate = byId.get(call.target) || null
    const confirmed = call.resolved === true && Boolean(caller && candidate)
    return { ...call, key: call.id || `call-${index}`, caller, destination: confirmed ? candidate : null, confirmed,
      resolution: confirmed ? call.description || '静态分析已关联项目内定义。'
        : call.resolved === true ? '调用方或目标定义不在当前快照中，不能建立确定连线。'
          : call.description || '静态分析未确认目标，可能来自内置函数、外部依赖或运行时对象。' }
  })
  return { symbols, byId, calls }
}
export function symbolName(symbol) { return symbol?.qualified_name || symbol?.name || '未确认的代码单元' }
export function symbolKind(symbol) { return ({ module: '文件顶层', class: '类', method: '方法', async_function: '异步函数', function: '函数' })[symbol?.kind] || '代码单元' }
export function symbolLocation(symbol) { return `${symbol?.path || '未知文件'} · L${symbol?.start_line || '?'}` }
export function clipLabel(text = '', length = 32) {
  const chars = [...String(text)]
  const width = char => char.codePointAt(0) > 255 ? 2 : 1
  if (chars.reduce((sum, char) => sum + width(char), 0) <= length) return String(text)
  let prefix = '', suffix = '', used = 0
  for (const char of chars) { if (used + width(char) > Math.ceil((length - 1) / 2)) break; prefix += char; used += width(char) }
  used = 0
  for (const char of [...chars].reverse()) { if (used + width(char) > Math.floor((length - 1) / 2)) break; suffix = char + suffix; used += width(char) }
  return prefix + '…' + suffix
}
export function matchGraphSymbols(index, query = '', path = '') {
  const needle = query.trim().toLocaleLowerCase()
  return index.symbols.filter(symbol => (!path || symbol.path === path) && (!needle || [symbolName(symbol), symbol.path, symbol.signature].join(' ').toLocaleLowerCase().includes(needle)))
    .sort((a, b) => String(a.path).localeCompare(String(b.path)) || (a.start_line || 0) - (b.start_line || 0) || String(a.id).localeCompare(String(b.id)))
}
export function defaultGraphFocus(index, program = {}, preferred = '') {
  if (index.byId.has(preferred)) return index.byId.get(preferred)
  const entry = (program.entry_points || []).find(item => index.byId.has(item.symbol_id))
  if (entry) return index.byId.get(entry.symbol_id)
  return index.calls.find(call => call.confirmed)?.caller || index.calls.find(call => call.caller)?.caller || index.symbols[0] || null
}
function groupRelations(calls, direction) {
  const groups = new Map()
  for (const call of calls) {
    const peer = direction === 'incoming' ? call.caller : call.destination
    const identity = call.confirmed ? peer.id : JSON.stringify([call.callee, call.resolution])
    const key = JSON.stringify([direction, call.source, call.confirmed ? call.target : null, identity])
    if (!groups.has(key)) groups.set(key, { key, direction, confirmed: call.confirmed, symbol: peer,
      name: peer ? symbolName(peer) : call.callee || '目标未确认', calls: [] })
    groups.get(key).calls.push(call)
  }
  return [...groups.values()].map(group => ({ ...group, calls: group.calls.sort((a, b) => String(a.path).localeCompare(String(b.path)) || (a.line || 0) - (b.line || 0) || a.key.localeCompare(b.key)) }))
    .sort((a, b) => Number(b.confirmed) - Number(a.confirmed) || String(a.symbol?.path || '').localeCompare(String(b.symbol?.path || '')) || (a.symbol?.start_line || 0) - (b.symbol?.start_line || 0) || a.name.localeCompare(b.name))
}
/** Incoming/outgoing are direct static relationships, not a runtime execution trace. */
export function graphNeighborhood(index, focusId) {
  const own = index.calls.filter(call => call.source === focusId)
  const recursive = own.filter(call => call.confirmed && call.target === focusId)
  const incoming = groupRelations(index.calls.filter(call => call.confirmed && call.target === focusId && call.source !== focusId), 'incoming')
  const outgoing = groupRelations(own.filter(call => !(call.confirmed && call.target === focusId)), 'outgoing')
  const self = recursive.length ? { key: JSON.stringify(['self', focusId]), direction: 'self', confirmed: true, symbol: index.byId.get(focusId), name: symbolName(index.byId.get(focusId)), calls: recursive } : null
  return { incoming, outgoing, self, callCount: own.length, unresolvedCount: own.filter(call => !call.confirmed).length }
}
export function graphPage(items, requestedPage = 0, size = 4) {
  const pages = Math.max(1, Math.ceil(items.length / size))
  const page = Math.min(Math.max(0, Math.floor(requestedPage) || 0), pages - 1)
  return { items: items.slice(page * size, (page + 1) * size), page, pages, total: items.length }
}
export function callLocation(call) {
  return call?.path && Number.isInteger(call.line) && call.line > 0 ? { path: call.path, line: call.line } : null
}
export function relationLines(relation) {
  const lines = [...new Set(relation.calls.map(call => call.line).filter(line => Number.isInteger(line) && line > 0))]
  if (!lines.length) return '查看调用点'
  const label = lines.slice(0, 2).map(line => `L${line}`).join(', ') + (lines.length > 2 ? ` +${lines.length - 2}` : '')
  return label.length > 12 ? `L${lines[0]} +${lines.length - 1}` : label
}
/** Fixed one-hop lanes keep arrowheads outside cards, including bidirectional edges. */
export function focusedGraph(neighborhood, incomingPage = 0, outgoingPage = 0) {
  const left = graphPage(neighborhood.incoming, incomingPage), right = graphPage(neighborhood.outgoing, outgoingPage)
  const height = Math.max(330, Math.max(left.items.length, right.items.length) * 102 + 82)
  const center = { x: 370, y: Math.round((height - 84) / 2) - 18, width: 260, height: 84 }
  const nodes = [...left.items.map((relation, i) => ({ relation, x: 18, y: 63 + i * 102, width: 260, height: 84 })),
    ...right.items.map((relation, i) => ({ relation, x: 722, y: 63 + i * 102, width: 260, height: 84 }))]
  const edges = nodes.map(node => {
    const incoming = node.relation.direction === 'incoming'
    const siblings = incoming ? left.items : right.items, slot = siblings.indexOf(node.relation)
    const centralY = center.y + 24 + slot * 12
    const x1 = incoming ? node.x + node.width : center.x + center.width
    const x2 = incoming ? center.x - 7 : node.x - 7
    const y1 = incoming ? node.y + 42 : centralY, y2 = incoming ? centralY : node.y + 42
    return { relation: node.relation, d: `M ${x1} ${y1} C ${x1 + 37} ${y1}, ${x2 - 37} ${y2}, ${x2} ${y2}`,
      labelX: (x1 + x2) / 2, labelY: (y1 + y2) / 2 }
  })
  const self = neighborhood.self ? { relation: neighborhood.self,
    d: `M ${center.x + 190} ${center.y + 84} C ${center.x + 245} ${center.y + 154}, ${center.x + 15} ${center.y + 154}, ${center.x + 70} ${center.y + 91}`,
    labelX: center.x + 130, labelY: center.y + 139 } : null
  return { width: 1000, height, center, nodes, edges, self, left, right }
}
