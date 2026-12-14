import test from 'node:test'
import assert from 'node:assert/strict'
import { createRenderer, h, reactive } from 'vue'
import { architectureGraph, GRAPH_PAGE_SIZE } from '../src/lab-graph.js'
import { component } from './load-component.js'

const tick = () => new Promise(resolve => setImmediate(resolve))
const files = ['main.py', 'pkg/a.py', 'pkg/b.py']
const architecture = {
  nodes: files.map((path, i) => ({ path, group: i ? 'pkg' : '根目录', symbols: i + 1, entry: !i })),
  edges: [
    { source: files[0], target: files[1], imports: 1, calls: 0 },
    { source: files[0], target: files[2], imports: 1, calls: 3 },
    { source: files[1], target: files[2], imports: 0, calls: 2 },
  ], warnings: [],
}

async function mount(overrides = {}) {
  const events = [], calls = []
  const context = reactive({ revision_id: 'r1', latest_revision_id: 'r1', files, active_path: files[2], drafts: [] })
  const api = async (url, options) => {
    const body = options && JSON.parse(options.body)
    calls.push({ url, body })
    if (overrides[url]) return overrides[url](body)
    if (url.startsWith('/lab/architecture/')) return architecture
    if (url === '/ollama/models') return { models: ['local:latest'] }
    if (url === '/lab/search') return { revision_id: body.revision_id, results: [], warnings: [], mode: body.model ? 'embedding' : 'local' }
    if (url === '/lab/profile') return { revision_id: body.revision_id, entry_path: body.entry_path, hotspots: [], warnings: [] }
    throw new Error('unexpected request')
  }
  const runJob = async (request, done) => done(await request())
  const panel = component('LabPanel', false)
  const original = panel.setup
  let state
  panel.setup = (p, ctx) => { state = original(p, ctx); return () => null }
  const renderer = createRenderer({ createComment: () => ({}), insert() {}, remove() {}, parentNode() {}, nextSibling() {} })
  const app = renderer.createApp({ render: () => h(panel, { context, api, runJob, onLocate: item => events.push(item) }) })
  app.mount({})
  await tick()
  return { state, calls, events, context, stop: () => app.unmount() }
}

test('architecture groups files, aggregates directed edges and keeps intra-directory links available on expansion', async () => {
  const f = await mount()
  try {
    assert.deepEqual(f.calls.map(item => item.url), ['/lab/architecture/r1'])
    assert.equal(f.state.focus.value.name, 'main.py')
    assert.equal(f.state.graph.value.nodes.length, 2)
    const [link] = f.state.graph.value.edges
    assert.equal(link.source.name, files[0])
    assert.equal(link.target.name, 'pkg')
    assert.equal(link.imports, 2)
    assert.equal(link.calls, 3)
    assert.match(link.d, /^M/)
    f.state.toggleGroup('pkg')
    assert.equal(f.state.graph.value.nodes.length, 3)
    assert.equal(f.state.graph.value.edges.length, 3)
    f.state.filter.value = 'B.PY'
    assert.equal(f.state.graph.value.nodes[0].name, files[2])
    f.state.locate('other.py', 8)
    f.state.locate(files[2], 6)
    assert.deepEqual(f.events, [{ path: files[2], line: 6 }])
  } finally { f.stop() }
})

test('architecture bounds diagram size, handles opposite edges and exposes files beyond page one', () => {
  const nodes = Array.from({ length: 80 }, (_, i) => ({ path: 'm' + i + '.py', group: 'root', symbols: 0 }))
  const edges = nodes.slice(0, 20).flatMap(a => nodes.slice(0, 20).map(b => ({ source: a.path, target: b.path, imports: 1, calls: 0 })))
  const result = architectureGraph({ nodes, edges }, '', ['root'])
  assert.equal(result.nodes.length, GRAPH_PAGE_SIZE)
  assert.equal(result.edges.length, 18)
  assert.ok(result.edges.every(link => !/undefined|NaN/.test(link.d)))
  const tail = architectureGraph({ nodes, edges }, '', ['root'], 9)
  assert.equal(tail.nodes.length, 8)
  assert.equal(tail.pages, 9)
})

test('semantic retrieval stays local until the user lists and selects a model', async () => {
  const f = await mount()
  try {
    const s = f.state
    s.showTab(1)
    s.query.value = '用户验证'
    await s.submitSearch()
    assert.deepEqual(f.calls[1], { url: '/lab/search', body: { revision_id: 'r1', query: '用户验证', model: '' } })
    assert.equal(s.search.value.mode, 'local')
    await s.listModels()
    assert.equal(s.model.value, '')
    assert.equal(f.calls[2].url, '/ollama/models')
    s.model.value = 'local:latest'
    assert.equal(s.search.value, null)
    await s.submitSearch()
    assert.equal(f.calls[3].body.model, 'local:latest')
    assert.equal(s.search.value.mode, 'embedding')
    s.query.value = '字'.repeat(501)
    await s.submitSearch()
    assert.equal(f.calls.length, 4)
  } finally { f.stop() }
})

test('performance execution requires current saved sources and explicit confirmation of the current settings', async () => {
  const f = await mount()
  try {
    const s = f.state
    s.showTab(2)
    assert.equal(s.entry.value, 'main.py')
    await s.executeProfile()
    assert.equal(f.calls.length, 1)
    s.requestProfile()
    s.stdin.value = '12\n'
    await s.executeProfile()
    assert.equal(f.calls.length, 1)
    f.context.drafts = [{ path: 'main.py' }]
    s.requestProfile()
    assert.equal(s.confirm.value, false)
    f.context.drafts = []
    f.context.latest_revision_id = 'r2'
    s.requestProfile()
    assert.equal(s.confirm.value, false)
    f.context.latest_revision_id = 'r1'
    s.stdin.value = '一'.repeat(23000)
    assert.match(s.profileBlock.value, /64 KiB/)
    s.stdin.value = '19\n'
    s.requestProfile()
    await s.executeProfile(); await s.executeProfile()
    assert.equal(f.calls.length, 2)
    assert.deepEqual(f.calls[1], { url: '/lab/profile', body: { revision_id: 'r1', entry_path: 'main.py', stdin: '19\n', confirmed: true } })
    assert.equal(s.profile.value.revision_id, 'r1')
  } finally { f.stop() }
})

test('revision changes reset local inputs, choices, consent and stale results', async () => {
  let finish
  const f = await mount({ '/lab/search': () => new Promise(resolve => { finish = resolve }) })
  try {
    const s = f.state
    s.query.value = 'project A'
    s.stdin.value = 'private input'
    s.requestProfile()
    const pending = s.submitSearch()
    f.context.revision_id = 'r2'
    finish({ revision_id: 'r1', results: [{ path: files[0] }] })
    await pending; await tick()
    assert.equal(s.confirm.value, false)
    assert.equal(s.query.value, '')
    assert.equal(s.stdin.value, '')
    assert.equal(s.search.value, null)
    assert.equal(f.calls.at(-1).url, '/lab/architecture/r2')
  } finally { f.stop() }
})
