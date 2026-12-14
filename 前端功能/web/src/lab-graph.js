// Group by direct parent directory. Keep the original file edges for the side
// panel even when their endpoints are on different pages of the diagram.
export const GRAPH_PAGE_SIZE = 9
const GRAPH_EDGE_LIMIT = 18

export function architectureGraph(data, query = '', expanded = [], requestedPage = 1) {
  const search = query.trim().toLowerCase()
  const files = (data?.nodes || []).filter(file => !search || (file.path + ' ' + file.group).toLowerCase().includes(search))
  const directories = new Map(), expandedSet = new Set(expanded)
  for (const file of files) {
    if (!directories.has(file.group)) directories.set(file.group, [])
    directories.get(file.group).push(file)
  }
  const nodes = [], owners = new Map()
  for (const [group, members] of directories) {
    const split = search || (directories.size === 1 && members.length <= GRAPH_PAGE_SIZE) || members.length === 1 || expandedSet.has(group)
    for (const parts of split ? members.map(file => [file]) : [members]) {
      const name = split ? parts[0].path : group
      const node = { id: (split ? 'file:' : 'group:') + name, name, group, members: parts, grouped: !split,
        entry: parts.some(file => file.entry), symbols: parts.reduce((sum, file) => sum + file.symbols, 0) }
      nodes.push(node)
      for (const file of parts) owners.set(file.path, node)
    }
  }
  const aggregated = new Map()
  for (const edge of data?.edges || []) {
    const source = owners.get(edge.source), target = owners.get(edge.target)
    if (!source || !target || source === target) continue
    const key = JSON.stringify([source.id, target.id])
    if (!aggregated.has(key)) aggregated.set(key, { source, target, calls: 0, imports: 0 })
    const item = aggregated.get(key)
    item.calls += edge.calls; item.imports += edge.imports
  }
  nodes.sort((a, b) => Number(b.entry) - Number(a.entry) || a.name.localeCompare(b.name))
  const pages = Math.max(1, Math.ceil(nodes.length / GRAPH_PAGE_SIZE))
  const page = Math.max(1, Math.min(requestedPage, pages))
  const visible = nodes.slice((page - 1) * GRAPH_PAGE_SIZE, page * GRAPH_PAGE_SIZE)
  const columns = Math.min(visible.length, 3)
  visible.forEach((node, index) => {
    node.x = (index % columns + 0.5) * 750 / columns
    node.y = Math.floor(index / columns) * 134 + 78
  })
  const displayed = new Set(visible)
  const edges = [...aggregated.values()].filter(edge => displayed.has(edge.source) && displayed.has(edge.target))
    .sort((a, b) => b.calls + b.imports - a.calls - a.imports)
  return { nodes: visible, total: nodes.length, page, pages, height: Math.max(160, Math.ceil(visible.length / 3) * 134 + 24),
    allEdges: aggregated.size, edges: edges.slice(0, GRAPH_EDGE_LIMIT).map(edge => ({ ...edge, d: arrowPath(edge) })) }
}

// Route long connections through the gaps between cards. Opposite directions
// use different lanes, so both arrowheads remain visible.
function arrowPath({ source: a, target: b }) {
  if (a.y === b.y) {
    const dir = Math.sign(b.x - a.x)
    if (Math.abs(a.x - b.x) <= 375) return `M${a.x + dir * 95} ${a.y - dir * 6} H${b.x - dir * 98}`
    return `M${a.x} ${a.y - dir * 33} v${-dir * 18} H${b.x} V${b.y - dir * 36}`
  }
  const dir = Math.sign(b.y - a.y), shift = dir * 12
  if (Math.abs(a.y - b.y) === 134) {
    return `M${a.x + shift} ${a.y + dir * 33} V${a.y + dir * 62} H${b.x + shift} V${b.y - dir * 36}`
  }
  return `M${a.x + dir * 95} ${a.y} h${dir * 18} V${b.y - dir * 61} H${b.x + shift} V${b.y - dir * 36}`
}
