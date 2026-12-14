const pathOrder = new Intl.Collator('zh-CN', { numeric: true, sensitivity: 'base' })

// Includes the two-pixel gap between file rows. Problem cards have variable height.
export const fileRowHeight = 35

/** Keep a few rows on either side of the viewport and preserve the full scroll range. */
export function fileWindow(rows, scrollTop, height) {
  const length = rows.length
  if (length <= 80) return { rows, start: 0, before: 0, after: 0 }
  const visible = Math.ceil(height / fileRowHeight)
  const first = Math.max(0, Math.min(Math.floor(scrollTop / fileRowHeight), length - visible))
  const start = Math.max(0, first - 8)
  const end = Math.min(length, first + visible + 9)
  return { rows: rows.slice(start, end), start, before: start * fileRowHeight, after: (length - end) * fileRowHeight }
}

/** Build a sorted folder tree while retaining each source's original API path. */
export function buildExplorerTree(sources = []) {
  const root = { children: new Map() }
  for (const source of sources) {
    const parts = source.path.replaceAll('\\', '/').split('/').filter(Boolean)
    let parent = root
    for (let index = 0; index < parts.length; index++) {
      const directory = index < parts.length - 1
      const key = `${directory ? 'directory' : 'file'}:${parts[index]}`
      if (!parent.children.has(key)) {
        parent.children.set(key, {
          name: parts[index], directory,
          path: directory ? parts.slice(0, index + 1).join('/') : source.path,
          children: new Map(),
        })
      }
      parent = parent.children.get(key)
    }
  }
  function finish(node) {
    const children = [...node.children.values()].sort((left, right) =>
      Number(right.directory) - Number(left.directory) || pathOrder.compare(left.name, right.name))
      .map(finish)
    return { ...node, children, count: node.directory ? children.reduce((sum, child) => sum + child.count, 0) : 1 }
  }
  return finish({ ...root, directory: true }).children
}

/** Return ancestor directories so selecting a source reveals it in the tree. */
export function sourceAncestors(path = '') {
  const parts = path.replaceAll('\\', '/').split('/').filter(Boolean)
  return parts.slice(0, -1).map((_, index) => parts.slice(0, index + 1).join('/'))
}

/** Flatten only expanded folders; a search expands matching branches temporarily. */
export function explorerRows(tree, expanded = new Set(), query = '') {
  const search = query.trim().toLocaleLowerCase()
  function matched(nodes) {
    return nodes.flatMap(node => {
      const children = node.directory ? matched(node.children) : []
      const ownMatch = node.path.replaceAll('\\', '/').toLocaleLowerCase().includes(search)
      return ownMatch || children.length ? [{ ...node, children }] : []
    })
  }
  const rows = []
  function visit(nodes, depth) {
    for (const node of nodes) {
      const open = node.directory && (Boolean(search) || expanded.has(node.path))
      rows.push({ ...node, depth, open })
      if (open) visit(node.children, depth + 1)
    }
  }
  visit(search ? matched(tree) : tree, 0)
  return rows
}

/** Keep report indices intact so filtered selections update the correct finding. */
export function explorerFindings(findings = [], query = '') {
  const search = query.trim().toLocaleLowerCase()
  return findings.map((finding, index) => ({ finding, index })).filter(({ finding }) =>
    !search || `${finding.title} ${finding.path} ${finding.recommendation || ''}`.toLocaleLowerCase().includes(search))
}
