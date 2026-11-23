/** Keep browser folder uploads consistent with the bounded local scanner. */
const excludedDirectories = new Set(['__pycache__', 'venv', 'env', 'node_modules', 'site-packages', 'dist', 'build', 'vendor', 'vendors', 'htmlcov', 'coverage', '$recycle.bin'])
const sensitiveFiles = new Set(['secrets.py', 'credentials.py', 'private_key.py', 'api_keys.py', 'local_settings.py', 'settings_local.py', 'secret.py', 'passwords.py'])

export function selectPythonFiles(files, directory = false) {
  const input = Array.from(files || [])
  const root = directory && input.length ? String(input[0].webkitRelativePath || '').split('/')[0] : ''
  if (directory && (!root || input.some(file => !file.webkitRelativePath?.startsWith(root + '/')))) throw new Error('目录路径不一致，请重新选择一个项目文件夹。')
  const sourcePath = file => directory ? file.webkitRelativePath.slice(root.length + 1) : file.name
  // A direct package marker distinguishes business modules from ordinary build output.
  const buildPackages = new Set(input.map(sourcePath).map(path => path.toLowerCase().split('/'))
    .filter(parts => parts.at(-2) === 'build' && parts.at(-1) === '__init__.py')
    .map(parts => parts.slice(0, -1).join('/')))
  const kept = input.filter(file => {
    const path = sourcePath(file)
    const parts = path.split('/')
    return path.toLowerCase().endsWith('.py') && !sensitiveFiles.has(parts.at(-1).toLowerCase()) && !parts.slice(0, -1).some((part, index) => {
      const name = part.toLowerCase()
      const packageBuild = name === 'build' && buildPackages.has(parts.slice(0, index + 1).join('/').toLowerCase())
      return part.startsWith('.') || (excludedDirectories.has(name) && !packageBuild) || name.endsWith('.egg-info')
    })
  })
  if (!kept.length) throw new Error('没有可导入的 Python 源码。开发环境、构建目录和敏感配置文件会被跳过。')
  if (kept.length > 1500) throw new Error('筛选后仍超过 1500 个 Python 文件，请选择更小的功能目录。')
  const large = kept.find(file => file.size > 256 * 1024)
  if (large) throw new Error(`${large.name} 超过单文件 256 KiB 限制，请拆分后导入。`)
  if (kept.reduce((sum, file) => sum + file.size, 0) > 8 * 1024 * 1024) throw new Error('筛选后源码超过 8 MiB，请缩小导入范围。')
  return { files: kept, root, skipped: input.length - kept.length }
}

/** Send original bytes so directory projects retain each file's encoding and newlines. */
export async function projectFilePayload(selected) {
  const { files, skipped } = selectPythonFiles(selected)
  if (skipped) throw new Error('请选择可导入的 .py 文件。')
  const payload = []
  for (const file of files) {
    const bytes = new Uint8Array(await file.arrayBuffer())
    const chunks = []
    for (let start = 0; start < bytes.length; start += 8192) {
      chunks.push(String.fromCharCode(...bytes.subarray(start, start + 8192)))
    }
    payload.push({ path: file.name, content_base64: btoa(chunks.join('')) })
  }
  return payload
}

/** Python source encoding is declared on its first two lines; never replace bad bytes. */
export function decodePythonBytes(buffer, path = '源码') {
  const bytes = buffer instanceof Uint8Array ? buffer : new Uint8Array(buffer)
  const bom = bytes[0] === 239 && bytes[1] === 187 && bytes[2] === 191
  const payload = bom ? bytes.subarray(3) : bytes
  const head = Array.from(payload.subarray(0, 4096), byte => String.fromCharCode(byte)).join('').split(/\r?\n/).slice(0, 2)
  // A cookie on line two is only valid after a blank or comment-only first line.
  const candidate = /^\s*(?:#.*)?$/.test(head[0] || '') ? head.join('\n') : head[0] || ''
  const cookie = /(?:^|\n)[\t\f ]*#.*?coding[:=][\t ]*([-\w.]+)/.exec(candidate)?.[1]
  let encoding = (cookie || 'utf-8').toLowerCase().replaceAll('_', '-')
  if (['utf8', 'utf-8-sig'].includes(encoding)) encoding = 'utf-8'
  if (bom && encoding !== 'utf-8') throw new Error(`${path} 的 UTF-8 标记与编码声明冲突。请修正文件编码后重试。`)
  try {
    if (['latin-1', 'latin1', 'iso-8859-1'].includes(encoding)) return Array.from(payload, byte => String.fromCharCode(byte)).join('')
    if (['ascii', 'us-ascii'].includes(encoding)) {
      if (payload.some(byte => byte > 127)) throw new Error('non ASCII')
      return Array.from(payload, byte => String.fromCharCode(byte)).join('')
    }
    if (['cp936', 'ms936'].includes(encoding)) encoding = 'gbk'
    if (!['utf-8', 'gbk', 'gb18030', 'big5', 'shift-jis', 'euc-jp'].includes(encoding)) throw new Error('unsupported encoding')
    return new TextDecoder(encoding, { fatal: true }).decode(payload)
  } catch {
    throw new Error(`${path} 无法按 ${cookie || 'UTF-8'} 解码。请另存为 UTF-8，或改用“本机目录路径”导入。`)
  }
}

export function reviewDownloadUrl(id, format, token) {
  if (!id || !['md', 'json'].includes(format)) return ''
  return `/api/reviews/${encodeURIComponent(id)}/download?format=${format}&token=${encodeURIComponent(token)}`
}

export function filterFindings(findings = [], filters = {}) {
  const query = String(filters.query || '').trim().toLowerCase()
  const dimensions = normalizeDimensions(filters.dimensions)
  const matches = findings.map((finding, index) => ({ finding, index })).filter(({ finding }) =>
    (!filters.severity || finding.severity === filters.severity) &&
    (!filters.path || finding.path === filters.path) &&
    (!filters.status || (finding.status || 'new') === filters.status) &&
    (!filters.verification || (finding.verification_status || 'unverified') === filters.verification) &&
    (!filters.unclassified || !normalizeDimensions(finding.review_dimensions).length) &&
    (!dimensions.length || (filters.dimensionMode === 'all'
      ? dimensions.every(value => normalizeDimensions(finding.review_dimensions).includes(value))
      : dimensions.some(value => normalizeDimensions(finding.review_dimensions).includes(value)))) &&
    (!query || `${finding.title} ${finding.path} ${finding.recommendation}`.toLowerCase().includes(query)))
  if (filters.groupByPrimary) matches.sort((a, b) => {
    const order = value => dimensionOrder.indexOf(value) < 0 ? 3 : dimensionOrder.indexOf(value)
    return order(a.finding.primary_dimension) - order(b.finding.primary_dimension) || a.index - b.index
  })
  return matches
}

export const dimensionNames = Object.freeze({ robustness: '健壮性', functionality: '功能性', efficiency: '效率性' })
export const dimensionOrder = Object.keys(dimensionNames)
export const verificationNames = Object.freeze({ unverified: '尚未核查', supported: '已有支持证据', refuted: '已有反驳证据', inconclusive: '证据不足' })

/** Historical reports stay unclassified; old categories never invent new evidence. */
export function normalizeDimensions(values) {
  return dimensionOrder.filter(value => Array.isArray(values) && values.includes(value))
}

export function summarizeDimensions(findings = []) {
  const counts = Object.fromEntries(dimensionOrder.map(value => [value, 0]))
  let unclassified = 0
  findings.forEach(finding => {
    const dimensions = normalizeDimensions(finding.review_dimensions)
    if (!dimensions.length) unclassified++
    for (const dimension of dimensions) counts[dimension]++
  })
  return { total: findings.length, unclassified, counts }
}

/** Keep old/new line numbers independent, including deletes and empty physical lines. */
export function diffRows(diff = '') {
  let oldLine = null, newLine = null
  return String(diff).split('\n').map(text => {
    const hunk = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(text)
    if (hunk) { oldLine = Number(hunk[1]); newLine = Number(hunk[2]); return { text, kind: 'hunk', oldLine: null, newLine: null } }
    if (oldLine === null || /^(---|\+\+\+|diff |index |rename |\\ No newline)/.test(text)) return { text, kind: 'meta', oldLine: null, newLine: null }
    if (text.startsWith('+')) return { text: text.slice(1), kind: 'addition', oldLine: null, newLine: newLine++ }
    if (text.startsWith('-')) return { text: text.slice(1), kind: 'deletion', oldLine: oldLine++, newLine: null }
    if (text.startsWith(' ')) return { text: text.slice(1), kind: 'context', oldLine: oldLine++, newLine: newLine++ }
    return { text, kind: 'meta', oldLine: null, newLine: null }
  })
}

/** Import is bounded and local; parsing never upgrades evidence to a verified result. */
export function parseEvidenceJson(text) {
  if (new TextEncoder().encode(String(text)).length > 1024 * 1024) throw new Error('证据文件超过 1 MiB，请只导出必要的结果摘要。')
  let value
  try { value = JSON.parse(text) } catch { throw new Error('证据文件不是有效的 JSON，请检查格式。') }
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('证据文件应包含一份结果记录。')
  return value
}

export function manualBundleUrl(url, token) {
  if (typeof url !== 'string' || !/^\/api\/manuals\/[^/?#]+\/bundle$/.test(url)) return ''
  return `${url}?token=${encodeURIComponent(token)}`
}

export function manualPartUrl(url, token) {
  if (typeof url !== 'string' || !/^\/api\/manuals\/[^/?#]+\/parts\/[^/?#]+$/.test(url)) return ''
  return `${url}?token=${encodeURIComponent(token)}`
}
