import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { parse, compileScript } from '@vue/compiler-sfc'
import * as Vue from 'vue'
import * as VueSSR from 'vue/server-renderer'
import * as graph from '../src/call-graph.js'

const symbol = (id, name, path, line = 1) => ({ id, name, qualified_name: name, path, start_line: line, end_line: line + 8, kind: 'function' })
function fixture() {
  return { symbols: [symbol('main', 'entry.run', 'main.py'), symbol('first', 'left.parse', 'left.py', 5), symbol('second', 'right.parse', 'right.py', 5), symbol('nested', 'left.outer.parse', 'left.py', 22)],
    calls: [
      { id: 'in', source: 'second', target: 'main', callee: 'run', resolved: true, path: 'right.py', line: 8, expression: 'run(value)' },
      { id: 'out-2', source: 'main', target: 'first', callee: 'parse', resolved: true, path: 'main.py', line: 7, expression: 'parse(other)', condition: 'flag 为真' },
      { id: 'out-1', source: 'main', target: 'first', callee: 'parse', resolved: true, path: 'main.py', line: 4, expression: 'parse(value)' },
      { id: 'mutual', source: 'main', target: 'second', callee: 'second.parse', resolved: true, path: 'main.py', line: 9 },
      { id: 'nested', source: 'main', target: 'nested', callee: 'outer.parse', resolved: true, path: 'main.py', line: 10 },
      { id: 'self', source: 'main', target: 'main', callee: 'run', resolved: true, path: 'main.py', line: 11, condition: 'depth > 0' },
      { id: 'unknown', source: 'main', target: 'first', callee: 'parse', resolved: false, path: 'main.py', line: 12, description: '参数遮蔽了同名函数。' },
    ] }
}

test('same names and shadowed callees keep exact analyzer identity without invented links', () => {
  const program = fixture(), original = JSON.stringify(program)
  const index = graph.indexCalls(program), neighbors = graph.graphNeighborhood(index, 'main')
  assert.deepEqual(new Set(neighbors.outgoing.filter(item => item.confirmed).map(item => item.symbol.id)), new Set(['first', 'second', 'nested']))
  const unknown = neighbors.outgoing.find(item => !item.confirmed)
  assert.equal(unknown.symbol, null)
  assert.equal(unknown.name, 'parse')
  assert.match(unknown.calls[0].resolution, /参数遮蔽/)
  assert.equal(JSON.stringify(program), original, 'display must not mutate analyzer facts')
})

test('bidirectional calls remain two directions, repeated calls retain every site and recursion has its own loop', () => {
  const neighbors = graph.graphNeighborhood(graph.indexCalls(fixture()), 'main')
  assert.deepEqual(neighbors.incoming.map(item => item.symbol.id), ['second'])
  assert.ok(neighbors.outgoing.some(item => item.symbol?.id === 'second'))
  assert.deepEqual(neighbors.outgoing.find(item => item.symbol?.id === 'first').calls.map(call => call.line), [4, 7])
  assert.equal(neighbors.self.calls[0].line, 11)
  assert.equal(neighbors.outgoing.some(item => item.symbol?.id === 'main'), false)
  const layout = graph.focusedGraph(neighbors)
  assert.ok(layout.self.d.includes('C'))
  for (const edge of layout.edges) {
    const coordinates = edge.d.match(/-?\d+(?:\.\d+)?/g).map(Number)
    assert.ok(coordinates[0] < coordinates.at(-2), 'both directions read from caller on the left to callee on the right')
  }
})

test('missing definitions and nonboolean resolved flags cannot become definite internal edges', () => {
  const program = fixture()
  program.calls.push({ id: 'missing', source: 'main', target: 'absent', callee: 'parse', resolved: true, path: 'main.py', line: 13 })
  program.calls.push({ id: 'truthy', source: 'main', target: 'first', callee: 'parse', resolved: 'true', path: 'main.py', line: 14 })
  program.calls.push({ id: 'orphan', source: 'absent', target: 'main', callee: 'run', resolved: true, path: 'missing.py', line: 1 })
  const index = graph.indexCalls(program), neighbors = graph.graphNeighborhood(index, 'main')
  assert.equal(neighbors.unresolvedCount, 3)
  assert.equal(neighbors.incoming.length, 1)
  assert.equal(index.calls.find(call => call.id === 'orphan').confirmed, false)
  assert.match(neighbors.outgoing.flatMap(item => item.calls).find(call => call.id === 'missing').resolution, /不在当前快照/)
})

test('large neighborhoods paginate every relation and every site without silently dropping facts', () => {
  const program = { symbols: [symbol('hub', 'hub', 'hub.py')], calls: [] }
  for (let i = 0; i < 23; i++) { program.symbols.push(symbol(`s${i}`, `task${i}`, `f${i}.py`)); program.calls.push({ id: `c${i}`, source: 'hub', target: `s${i}`, resolved: true, path: 'hub.py', line: i + 2 }) }
  const neighbors = graph.graphNeighborhood(graph.indexCalls(program), 'hub'), visited = new Set()
  for (let page = 0; page < 6; page++) {
    const layout = graph.focusedGraph(neighbors, 0, page)
    assert.ok(layout.right.items.length <= 4)
    layout.right.items.forEach(item => visited.add(item.symbol.id))
    assert.ok(layout.nodes.every(node => node.y + node.height <= layout.height))
  }
  assert.equal(visited.size, 23)
  assert.equal(graph.graphPage(neighbors.outgoing, 999).page, 5)
  assert.equal(graph.graphPage([], -10).page, 0)
})

test('file and name filters select a focus without losing its cross-file direct relations', () => {
  const index = graph.indexCalls(fixture())
  assert.deepEqual(graph.matchGraphSymbols(index, 'parse', 'left.py').map(item => item.id), ['first', 'nested'])
  assert.equal(graph.defaultGraphFocus(index, {}, 'main').id, 'main')
  assert.equal(graph.graphNeighborhood(index, 'main').incoming[0].symbol.path, 'right.py')
  assert.equal(graph.defaultGraphFocus(index, { entry_points: [{ symbol_id: 'nested' }] }).id, 'nested')
  assert.equal(graph.defaultGraphFocus(graph.indexCalls({}), {}), null)
})

test('source locations use the call site, and missing locations stay unavailable', () => {
  assert.deepEqual(graph.callLocation({ path: 'caller.py', line: 37, caller: symbol('x', 'f', 'caller.py', 4) }), { path: 'caller.py', line: 37 })
  for (const line of [undefined, 0, -1, '37', 2.5]) assert.equal(graph.callLocation({ path: 'caller.py', line }), null)
  assert.equal(graph.relationLines({ calls: [{ line: 4 }, { line: 4 }, { line: 7 }, { line: 9 }] }), 'L4, L7 +1')
  assert.equal(graph.clipLabel('中文函数名称'.repeat(6), 31).replace('…', '').length <= 15, true)
  assert.equal(graph.clipLabel('short.py', 31), 'short.py')
})

function loadComponent(ssr = false) {
  const { descriptor } = parse(fs.readFileSync(new URL('../src/components/CallGraph.vue', import.meta.url), 'utf8'))
  let source = compileScript(descriptor, { id: 'call-graph-test', inlineTemplate: ssr, templateOptions: { ssr } }).content
  const modules = { vue: ssr ? Vue : { ...Vue, useId: () => 'graph-test' }, 'vue/server-renderer': VueSSR, '../call-graph.js': graph }
  source = source.replace(/import\s*\{([^}]+)\}\s*from\s*['"]([^'"]+)['"]/g, (_, names, name) => `const {${names.replace(/\s+as\s+/g, ':')}} = modules[${JSON.stringify(name)}]`).replace('export default', 'return')
  return new Function('modules', source)(modules)
}

test('clicking a relation locates its first call without changing the focused function; each other site is separately navigable', async () => {
  const props = Vue.reactive({ program: fixture(), selected: 'main' }), events = []
  const scope = Vue.effectScope()
  try {
    const component = loadComponent(), state = scope.run(() => component.setup(props, { expose() {}, emit: (...args) => events.push(args) }))
    const relation = state.neighborhood.value.outgoing.find(item => item.symbol?.id === 'first')
    state.activateRelation(relation)
    assert.equal(state.focused.value.id, 'main')
    assert.deepEqual(events.at(-1), ['locate', 'main.py', 4, 4])
    state.locateCall(relation.calls[1])
    assert.deepEqual(events.at(-1), ['locate', 'main.py', 7, 7])
    const count = events.length, unknown = state.neighborhood.value.outgoing.find(item => !item.confirmed)
    state.visitNode({ relation: unknown })
    assert.equal(events.length, count, 'an unresolved node opens details without opening source or inventing a focus')
    assert.equal(state.activeRelation.value.key, unknown.key)
    state.focusSymbol(relation.symbol)
    await Vue.nextTick()
    assert.equal(state.focused.value.id, 'first')
    assert.equal(events.at(-1)[0], 'select')
    assert.equal(state.activeRelation.value, undefined)
    props.selected = 'nested'; await Vue.nextTick()
    assert.equal(state.focused.value.id, 'nested')
    state.locateDefinition()
    assert.deepEqual(events.at(-1), ['locate', 'left.py', 22, 30])
  } finally { scope.stop() }
})

test('actual Vue graph keeps untrusted labels inert and preserves a graphical accessible relationship view', async () => {
  const program = fixture(); program.symbols[0].qualified_name = '<img src=x onerror=alert(1)>'
  const component = loadComponent(true)
  const html = await VueSSR.renderToString(Vue.createSSRApp(component, { program, selected: 'main' }))
  assert.ok(!html.includes('<img'))
  assert.ok(html.includes('&lt;img'))
  assert.match(html, /<svg/)
  assert.match(html, /谁调用它/); assert.match(html, /它调用谁/)
  assert.match(html, /目标未确认/); assert.match(html, /不表示运行时顺序/)
  assert.match(html, /right\.py/); assert.match(html, /left\.py/)
})
