import test from 'node:test'
import assert from 'node:assert/strict'
import * as Vue from 'vue'
import * as VueSSR from 'vue/server-renderer'
import * as explorer from '../src/explorer-utils.js'
import { component } from './load-component.js'

test('explorer sorts folders before files, matches full paths and preserves original API paths', () => {
  const sources = ['main10.py', 'build/models.py', 'main2.py', 'stock\\nested\\receipt.py', 'build/admin.py'].map(path => ({ path }))
  const tree = explorer.buildExplorerTree(sources)
  assert.deepEqual(explorer.explorerRows(tree).map(row => row.path), ['build', 'stock', 'main2.py', 'main10.py'])
  assert.deepEqual(explorer.explorerRows(tree, new Set(), 'RECEIPT').map(row => [row.path, row.depth]), [
    ['stock', 0], ['stock/nested', 1], ['stock\\nested\\receipt.py', 2],
  ])
  assert.deepEqual(explorer.sourceAncestors('stock\\nested\\receipt.py'), ['stock', 'stock/nested'])
  assert.deepEqual(explorer.explorerRows(tree, new Set(['build'])).filter(row => !row.directory).map(row => row.path),
    ['build/admin.py', 'build/models.py', 'main2.py', 'main10.py'])
  assert.deepEqual(explorer.explorerRows(tree, new Set(), 'not-here'), [])
})

test('1500 source files render only expanded branches and searches reveal matching files', () => {
  const sources = Array.from({ length: 1500 }, (_, index) => ({ path: `module_${index % 30}/file_${index}.py` }))
  const tree = explorer.buildExplorerTree(sources)
  assert.equal(explorer.explorerRows(tree).length, 30)
  assert.equal(explorer.explorerRows(tree, new Set(['module_0'])).length, 80)
  assert.equal(tree.reduce((sum, node) => sum + node.count, 0), 1500)
  assert.deepEqual(explorer.explorerRows(tree, new Set(), 'file_1499.py').map(row => row.path), ['module_29', 'module_29/file_1499.py'])
})

test('large flat folders render the viewport with stable top and bottom spacers', () => {
  const rows = Array.from({ length: 1500 }, (_, index) => ({ path: `file_${index}.py` }))
  const step = explorer.fileRowHeight
  for (const top of [-5, 0, 124 * step + 1, 1480 * step, 1900 * step]) {
    const window = explorer.fileWindow(rows, top, 20 * step)
    assert.ok(window.rows.length <= 37)
    assert.equal(window.before + window.rows.length * step + window.after, rows.length * step)
    const first = Math.max(0, Math.min(1480, Math.floor(top / step)))
    assert.ok(window.rows.includes(rows[first]))
    assert.ok(window.rows.includes(rows[first + 19]))
    assert.equal(rows[window.start], window.rows[0])
  }
  const filtered = rows.slice(-2)
  assert.deepEqual(explorer.fileWindow(filtered, 50000, 700), { rows: filtered, start: 0, before: 0, after: 0 })
  assert.equal(explorer.fileWindow(rows, 0, 100000).rows.length, rows.length)
})

test('filtered problems retain report indices for status and source selection', () => {
  const findings = [{ title: '重复请求', path: 'orders.py' }, { title: '库存不足', path: 'stock.py' }, { title: '库存统计', path: 'report.py' }]
  assert.deepEqual(explorer.explorerFindings(findings, '库存').map(row => row.index), [1, 2])
  assert.equal(explorer.explorerFindings(findings, 'orders.py')[0].finding, findings[0])
})

test('file activation opens the original path and folder activation only changes expansion', () => {
  const emitted = [], scope = Vue.effectScope()
  try {
    const workspace = scope.run(() => component('WorkspaceExplorer', false).setup(
      { sources: [{ path: 'stock\\receipt.py' }], findings: [], currentPath: '', selectedIndex: 0, mode: 'files' },
      { emit: (...args) => emitted.push(args), expose() {} }))
    assert.equal(workspace.rows.value.length, 1)
    workspace.activate(workspace.rows.value[0])
    assert.equal(workspace.rows.value.length, 2)
    workspace.activate(workspace.rows.value[1])
    assert.deepEqual(emitted, [['open', 'stock\\receipt.py']])
    workspace.activate(workspace.rows.value[0])
    assert.equal(workspace.rows.value.length, 1)
  } finally { scope.stop() }
})

test('source viewer renders physical line buttons and escapes source text', async () => {
  const source = { path: 'build/models.py', content: 'name = "<script>"\r\nprint(name)\r\n' }
  const html = await VueSSR.renderToString(Vue.createSSRApp(component('SourceView'), { source, line: 2, endLine: 2 }))
  assert.ok(html.includes('build/models.py'))
  assert.ok(html.includes('2 行 · Python'))
  assert.ok(html.includes('aria-label="定位第 2 行" aria-pressed="true"'))
  assert.ok(!html.includes('定位第 3 行'))
  assert.ok(html.includes('&lt;script&gt;'))
  assert.ok(!html.includes('<script>'))
  assert.equal(source.content, 'name = "<script>"\r\nprint(name)\r\n')
})
