import { Annotation, Compartment, EditorState } from '@codemirror/state'
import { basicSetup } from 'codemirror'
import { python, pythonLanguage } from '@codemirror/lang-python'
import { completeFromList, ifNotIn } from '@codemirror/autocomplete'
import { ensureSyntaxTree, indentUnit, syntaxTree } from '@codemirror/language'
import { Decoration, ViewPlugin } from '@codemirror/view'
import { diagnosticCount, lintGutter, setDiagnostics } from '@codemirror/lint'
import { isolateHistory } from '@codemirror/commands'
import { search } from '@codemirror/search'

export const externalDocumentChange = Annotation.define()
export const editorRuntime = new Compartment()

export const pythonKeywordCompletion = ifNotIn(['String', 'FormatString', 'Comment', 'PropertyName'], completeFromList(
  'False None True and as assert async await break case class continue def del elif else except finally for from global if import in is lambda match nonlocal not or pass raise return try type while with yield'
    .split(' ').map(label => ({ label, type: 'keyword' })),
))

const editorPhrases = {
  Find: '查找', Replace: '替换', next: '下一个', previous: '上一个', all: '全选',
  'match case': '区分大小写', regexp: '正则', 'by word': '全词',
  replace: '替换', 'replace all': '全部替换', close: '关闭',
  'Go to line': '跳转到行', go: '跳转', 'Fold line': '折叠代码', 'Unfold line': '展开代码',
  'current match': '当前匹配', 'on line': '所在行',
  'replaced $ matches': '已替换 $ 处匹配', 'replaced match on line $': '已替换第 $ 行的匹配',
}

/** Shared Python editor setup, also usable by state-only tests. */
export function createEditorState(content = '', extensions = []) {
  return EditorState.create({
    doc: content,
    extensions: [basicSetup, python(), intentHighlights, pythonLanguage.data.of({ autocomplete: pythonKeywordCompletion }), indentUnit.of('    '), EditorState.tabSize.of(4),
      EditorState.phrases.of(editorPhrases), search({ top: true }), lintGutter(), editorRuntime.of(extensions)],
  })
}

// Python tools use one-based character columns. CodeMirror offsets count UTF-16
// units, so a supplementary character before an error occupies two offsets.
function diagnosticColumn(line, column) {
  let offset = 0
  for (let index = 1; index < column && offset < line.length; index++) {
    offset += line.text.codePointAt(offset) > 0xffff ? 2 : 1
  }
  return line.from + offset
}

export function diagnosticUpdate(state, items) {
  if (!items?.length && !diagnosticCount(state)) return null
  const diagnostics = []
  for (const item of items || []) {
    if (!Number.isInteger(item.line) || item.line < 1 || item.line > state.doc.lines) continue
    const first = state.doc.line(item.line)
    const last = Number.isInteger(item.end_line) && item.end_line >= item.line && item.end_line <= state.doc.lines
      ? state.doc.line(item.end_line) : first
    const from = diagnosticColumn(first, item.column || 1)
    let to = item.end_column > 0 ? diagnosticColumn(last, item.end_column) : last.to
    if (to <= from) to = from === first.to ? from : diagnosticColumn(first, (item.column || 1) + 1)
    diagnostics.push({ from, to: Math.max(from, to), source: [item.tool, item.code].filter(Boolean).join(' '),
      message: item.message, severity: ['warning', 'error'].includes(item.severity) ? item.severity : 'info',
      markClass: 'cm-generation-diagnostic' })
  }
  return state.update(setDiagnostics(state, diagnostics))
}

// CodeMirror creates a new immutable Text on edit. Reuse its string for the
// v-model echo and tab restore, without keeping evicted documents alive.
const documentText = new WeakMap()
export function editorText(doc) {
  if (!documentText.has(doc)) documentText.set(doc, doc.toString())
  return documentText.get(doc)
}

// Only inspect marker candidates. The incremental Python parser distinguishes
// actual comments from identical lines in triple-quoted strings and f-strings.
export function intentRanges(state, tree = syntaxTree(state)) {
  const text = editorText(state.doc), ranges = []
  for (let pos = text.indexOf('##'); pos >= 0 && pos < tree.length; pos = text.indexOf('##', pos)) {
    const start = pos, line = state.doc.lineAt(pos)
    pos = line.to + 1
    if (text.slice(line.from, start).trim()) continue
    const node = tree.resolveInner(start + 1)
    if (node.name !== 'Comment' || node.from !== start) continue
    let parent = node.parent
    while (parent && !['FormatString', 'String'].includes(parent.name)) parent = parent.parent
    if (parent) continue
    const marker = line.text.trim()
    if (marker !== '##') {
      if (marker.endsWith('##') && marker.slice(2, -2).trim()) ranges.push({ from: start, to: line.to })
      continue
    }
    let body = false
    for (let row = line.number + 1; row <= state.doc.lines; row++) {
      const next = state.doc.line(row), value = next.text.trim()
      if (value && !value.startsWith('#')) break
      pos = next.to + 1
      if (value === '##') {
        if (body) ranges.push({ from: start, to: next.to })
        break
      }
      if (value.slice(1).trim()) body = true
    }
  }
  return ranges
}

const intentMark = Decoration.mark({ class: 'cm-intent' })
const intentHighlights = ViewPlugin.fromClass(class {
  constructor(view) { this.render(view.state) }
  update(update) {
    if (update.docChanged || syntaxTree(update.state) !== syntaxTree(update.startState)) this.render(update.state)
  }
  render(state) {
    this.decorations = Decoration.set(intentRanges(state).map(({ from, to }) => intentMark.range(from, to)))
  }
}, { decorations: plugin => plugin.decorations })

/** Insert a complete comment without replacing code or the user's selection. */
export function insertIntentTransaction(state, block, append = false) {
  if (state.readOnly || !block) throw new Error('当前文件不可编辑。')
  const { doc } = state
  let line = doc.lineAt(state.selection.main.from)
  // Keep shebangs and Python source encoding declarations in their original positions.
  for (let row = 1; row <= Math.min(doc.lines, 2); row++) {
    const header = doc.line(row)
    if (row >= line.number && /^\s*#(?:!|.*?coding[=:])/.test(header.text)) {
      if (row === doc.lines) append = true
      else line = doc.line(row + 1)
    }
  }
  const indent = append ? '' : line.text.match(/^[ \t]*/)[0]
  const comment = block.split('\n').map(part => indent + part).join('\n')
  const prefix = append && doc.line(doc.lines).length ? '\n' : ''
  const from = append ? doc.length : line.from
  const blank = !append && !line.text.trim()
  const insert = prefix + comment + (blank ? '' : '\n')
  const transaction = state.update({
    changes: { from, to: blank ? line.to : from, insert },
    selection: { anchor: from + prefix.length + comment.length },
    annotations: isolateHistory.of('full'), scrollIntoView: true,
  })
  const start = from + prefix.length + indent.length
  const tree = ensureSyntaxTree(transaction.state, start + 2, 100)
  if (!tree || !intentRanges(transaction.state, tree).some(range => range.from === start)) {
    throw new Error('这里无法插入独立需求块。请将光标移到字符串和其他需求块之外的空行。')
  }
  return transaction
}

/** Apply parent updates as one undoable edit; an echoed v-model value is a no-op. */
export function editorDocumentUpdate(state, content) {
  const previous = editorText(state.doc)
  if (previous === content) return null
  let start = 0, oldEnd = previous.length, newEnd = content.length
  while (start < oldEnd && start < newEnd && previous[start] === content[start]) start++
  while (oldEnd > start && newEnd > start && previous[oldEnd - 1] === content[newEnd - 1]) {
    oldEnd--
    newEnd--
  }
  return state.update({
    changes: { from: start, to: oldEnd, insert: content.slice(start, newEnd) },
    annotations: [externalDocumentChange.of(true), isolateHistory.of('full')],
  })
}

/** Keep the complete editor state, including each file's history and selection. */
export class EditorDocuments {
  constructor(createState = createEditorState, limit = 64) {
    this.createState = createState
    this.limit = limit
    this.documents = new Map()
  }

  remember(key, state, scroll = null) {
    this.documents.delete(key)
    this.documents.set(key, { state, scroll })
    if (this.documents.size > this.limit) this.documents.delete(this.documents.keys().next().value)
  }

  open(key, content) {
    const previous = this.documents.get(key)
    if (!previous) return { state: this.createState(content), scroll: null }
    const update = editorDocumentUpdate(previous.state, content)
    return update ? { state: update.state, scroll: previous.scroll?.map(update.changes) } : previous
  }
}

// Survives switching workspace pages. Source text is kept only in this app session.
export const editorDocuments = new EditorDocuments()
