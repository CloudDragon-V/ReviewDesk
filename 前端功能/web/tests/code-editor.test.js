import test from 'node:test'
import assert from 'node:assert/strict'
import { CompletionContext } from '@codemirror/autocomplete'
import { localCompletionSource } from '@codemirror/lang-python'
import { indentLess, indentMore, insertNewlineAndIndent, redo, undo, undoDepth } from '@codemirror/commands'
import { ensureSyntaxTree, syntaxTree, syntaxTreeAvailable } from '@codemirror/language'
import { EditorView } from '@codemirror/view'
import { SearchQuery, replaceAll, setSearchQuery } from '@codemirror/search'
import { EditorState } from '@codemirror/state'
import { createEditorState, editorDocumentUpdate, EditorDocuments, editorRuntime, editorText, externalDocumentChange, pythonKeywordCompletion, insertIntentTransaction, intentRanges } from '../src/code-editor.js'
import { formatIntentBlock } from '../src/natural-intent.js'
import { diagnosticUpdate } from '../src/code-editor.js'
import { diagnosticCount, forEachDiagnostic } from '@codemirror/lint'

test('saved Python diagnostics convert code points to editor spans, clear stale marks and preserve undo history', () => {
  const target = editor('title = "😀" + 1\nfoo()\n')
  const records = [
    { tool: 'ty', code: 'unsupported-operator', severity: 'error', line: 1, column: 13, end_line: 1, end_column: 14, message: '类型冲突' },
    { tool: 'API', severity: 'warning', line: 2, column: 1, end_line: 2, end_column: 1, message: '检查接口' },
    { tool: 'Ruff', line: 500, column: 1, message: 'invalid row' },
  ]
  const update = diagnosticUpdate(target.state, records)
  target.dispatch(update)
  const marks = []
  forEachDiagnostic(target.state, (item, from, to) => marks.push([item.source, target.state.sliceDoc(from, to)]))
  assert.deepEqual(marks, [['ty unsupported-operator', '+'], ['API', 'f']])
  target.dispatch(diagnosticUpdate(target.state, []))
  assert.equal(diagnosticCount(target.state), 0)
  assert.equal(undoDepth(target.state), 0)
  assert.equal(diagnosticUpdate(target.state, undefined), null)
})

test('Chinese descriptions produce complete Python comments, including blank lines and pasted code', () => {
  assert.equal(formatIntentBlock('  输出平均数  '), '## 输出平均数 ##')
  assert.equal(formatIntentBlock('处理输入\r\n\r\nprint(1)\r\n##'), '##\n# 处理输入\n#\n# print(1)\n# ##\n##')
  assert.equal(formatIntentBlock('  '), '')
  assert.throws(() => formatIntentBlock('a\u2028print(1)'), /特殊换行/)
  assert.throws(() => formatIntentBlock('字'.repeat(8001)), /8000/)
})

test('only complete whole-line Python comment requirements are highlighted', () => {
  const source = ['a = "## ignored ##"', 'b = f"""', '## ignored ##', '"""', 'c = r"""', '##', '# ignored', '##', '"""',
    'x = 2  ## ignored ##', '## 标题', '## 单行 ##', 'if x:', '    ##', '    # 多行内容', '    # 更新调用方', '    ##',
    '    pass', '##', '# 未闭合'].join('\n')
  const state = fullyParsed(createEditorState(source))
  assert.deepEqual(intentRanges(state).map(({ from, to }) => source.slice(from, to)), [
    '## 单行 ##', '##\n    # 多行内容\n    # 更新调用方\n    ##',
  ])
})

test('request insertion preserves selected code, indentation, headers and one-step undo', () => {
  const source = 'def demo():\n    return 42\n'
  const target = editor(source, { anchor: source.indexOf('return'), head: source.length - 1 })
  target.dispatch(insertIntentTransaction(target.state, formatIntentBlock('验证输入\n返回结果')))
  assert.equal(editorText(target.state.doc), 'def demo():\n    ##\n    # 验证输入\n    # 返回结果\n    ##\n    return 42\n')
  assert.equal(undo(target), true)
  assert.equal(editorText(target.state.doc), source)
  const header = '#!/usr/bin/python\n# coding: utf-8\n'
  const first = editor(header, { anchor: 0 })
  first.dispatch(insertIntentTransaction(first.state, '## 输出成绩 ##'))
  assert.equal(editorText(first.state.doc), header + '## 输出成绩 ##')
  const append = editor('print(42)', { anchor: 0 })
  append.dispatch(insertIntentTransaction(append.state, '## 修复 ##', true))
  assert.equal(editorText(append.state.doc), 'print(42)\n## 修复 ##\n')
})

test('insertion refuses to silently bury a requirement in a multiline string or another block', () => {
  for (const source of ['x = """\ninside\n"""', '##\n# inside\n##']) {
    const state = editor(source, { anchor: source.indexOf('inside') }).state
    assert.throws(() => insertIntentTransaction(state, '## 新需求 ##'), /独立需求块/)
    assert.equal(editorText(state.doc), source)
  }
})

test('typing and its v-model echo flatten each immutable document only once', () => {
  let calls = 0
  const doc = { toString() { calls++; return '金额 = 10' } }
  assert.equal(editorDocumentUpdate({ doc }, editorText(doc)), null)
  assert.equal(calls, 1)
  const state = createEditorState('a = 1')
  const next = editorDocumentUpdate(state, 'a = 2').state
  assert.equal(editorText(next.doc), 'a = 2')
  assert.equal(editorText(state.doc), 'a = 1')
})

function fullyParsed(state) {
  // State-only fixtures have no EditorView worker to finish a time-sliced parse.
  assert.ok(ensureSyntaxTree(state, state.doc.length, 1000), 'Python fixture must finish parsing before syntax-aware commands')
  // Publish the completed parse context as the state's current syntax tree.
  return state.update({}).state
}

function editorTarget(state) {
  const target = { state }
  target.dispatch = transaction => { target.state = transaction.state || target.state.update(transaction).state }
  return target
}

function editor(content, selection = { anchor: content.length }) {
  return editorTarget(fullyParsed(createEditorState(content)).update({ selection }).state)
}

test('state-only fixture completes a parser slice that expired before the Python block was available', () => {
  const originalNow = Date.now
  let clock = originalNow(), partial
  try {
    // Reproduce a scheduler pause exceeding CodeMirror's 20ms initial budget.
    Date.now = () => (clock += 21)
    partial = createEditorState('if ready:')
  } finally { Date.now = originalNow }
  assert.equal(syntaxTreeAvailable(partial), false, 'the regression must start with an unfinished parse')
  const target = editorTarget(fullyParsed(partial).update({ selection: { anchor: partial.doc.length } }).state)
  assert.equal(syntaxTreeAvailable(target.state), true)
  assert.equal(insertNewlineAndIndent(target), true)
  assert.equal(target.state.doc.toString(), 'if ready:\n    ')
})

test('Python indentation, newline indentation, undo and redo run through real editor commands', () => {
  const target = editor('if ready:')
  assert.equal(insertNewlineAndIndent(target), true)
  assert.equal(target.state.doc.toString(), 'if ready:\n    ')
  assert.equal(undo(target), true)
  assert.equal(target.state.doc.toString(), 'if ready:')
  assert.equal(redo(target), true)
  assert.equal(target.state.doc.toString(), 'if ready:\n    ')
  const lines = editor('a = 1\nb = 2', { anchor: 0, head: 11 })
  indentMore(lines)
  assert.equal(lines.state.doc.toString(), '    a = 1\n    b = 2')
  indentLess(lines)
  assert.equal(lines.state.doc.toString(), 'a = 1\nb = 2')
})

test('Python parser and completion provide keywords and names from the current file', () => {
  const state = fullyParsed(createEditorState('drone_stock = 12\n\ndef reserve_drone(count):\n    return drone_stock - count\n\ndro'))
  assert.match(syntaxTree(state).toString(), /FunctionDefinition/)
  const local = localCompletionSource(new CompletionContext(state, state.doc.length, true))
  assert.ok(local.options.some(option => option.label === 'drone_stock'))
  const keywordState = fullyParsed(createEditorState('ret'))
  const global = pythonKeywordCompletion(new CompletionContext(keywordState, keywordState.doc.length, true))
  assert.ok(global.options.some(option => option.label === 'return'))
})

test('parent echoes preserve history; formatting updates are marked external and undoable', () => {
  const target = editor('stock=1')
  target.dispatch(target.state.update({ changes: { from: 7, insert: '0' } }))
  const depth = undoDepth(target.state)
  assert.equal(editorDocumentUpdate(target.state, 'stock=10'), null)
  assert.equal(undoDepth(target.state), depth)
  const formatted = editorDocumentUpdate(target.state, 'stock = 10')
  assert.equal(formatted.annotation(externalDocumentChange), true)
  target.dispatch(formatted)
  undo(target)
  assert.equal(target.state.doc.toString(), 'stock=10')
  undo(target)
  assert.equal(target.state.doc.toString(), 'stock=1')
})

test('switching files restores independent selection and undo history under a stable key', () => {
  const files = new EditorDocuments()
  const target = editor('stock = 1')
  target.dispatch(target.state.update({ changes: { from: 9, insert: '0' }, selection: { anchor: 5 } }))
  files.remember('project/stock.py', target.state)
  const other = files.open('project/build.py', 'builds = 0')
  assert.equal(undoDepth(other.state), 0)
  files.remember('project/build.py', other.state)
  target.state = files.open('project/stock.py', 'stock = 10').state
  assert.equal(target.state.selection.main.head, 5)
  assert.equal(undo(target), true)
  assert.equal(target.state.doc.toString(), 'stock = 1')
  assert.equal(files.open('project/build.py', 'builds = 0').state.doc.toString(), 'builds = 0')
})

test('remount replaces old component callbacks while retaining file history and cursor', () => {
  const previousListener = () => {}, nextListener = () => {}
  const target = editor('stock = 1')
  target.dispatch(target.state.update({ effects: editorRuntime.reconfigure(EditorView.updateListener.of(previousListener)) }))
  target.dispatch(target.state.update({ changes: { from: 9, insert: '0' }, selection: { anchor: 4 } }))
  const files = new EditorDocuments()
  files.remember('stock.py', target.state)
  target.state = files.open('stock.py', 'stock = 10').state
    .update({ effects: editorRuntime.reconfigure(EditorView.updateListener.of(nextListener)) }).state
  assert.deepEqual(target.state.facet(EditorView.updateListener), [nextListener])
  assert.equal(target.state.selection.main.head, 4)
  assert.equal(undo(target), true)
  assert.equal(target.state.doc.toString(), 'stock = 1')
})

test('replace-all updates matching names, supports undo, and respects read-only state', () => {
  const target = editor('drone = 1\nprint(drone)')
  target.dispatch({ effects: setSearchQuery.of(new SearchQuery({ search: 'drone', replace: 'battery' })) })
  assert.equal(replaceAll(target), true)
  assert.equal(target.state.doc.toString(), 'battery = 1\nprint(battery)')
  undo(target)
  assert.equal(target.state.doc.toString(), 'drone = 1\nprint(drone)')
  target.dispatch({ effects: editorRuntime.reconfigure(EditorState.readOnly.of(true)) })
  assert.equal(replaceAll(target), false)
  assert.equal(target.state.doc.toString(), 'drone = 1\nprint(drone)')
})
