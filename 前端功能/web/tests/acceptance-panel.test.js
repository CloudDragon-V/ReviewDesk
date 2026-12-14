import test from 'node:test'
import assert from 'node:assert/strict'
import { createRenderer, h, nextTick, reactive } from 'vue'
import { component } from './load-component.js'

const tick = () => new Promise(resolve => setImmediate(resolve))
const sample = { mode: 'function', path: 'main.py', function: 'double', input: '[2]', expected: '4' }
const history = { revision_id: 'r2', suggestions: [sample], suites: [], runs: [] }
const old = { revision_id: 'r1', suite_id: 's1', total: 1, passed: 1, results: [{ passed: true, actual: '4', error: '' }] }

async function mount(data = history) {
  const events = [], calls = []
  const context = reactive({ revision_id: 'r2', latest_revision_id: 'r2', files: ['main.py'], drafts: [] })
  const api = async (url, options) => {
    const payload = options && JSON.parse(options.body)
    calls.push({ url, payload })
    if (!options) return data
    if (url === '/acceptance/confirm') return { id: 's1', ...payload }
    if (url === '/acceptance/run') return { job_id: 'run1' }
    throw new Error('unexpected request')
  }
  const runJob = async (request, done) => {
    assert.equal((await request()).job_id, 'run1')
    done({ ...old, revision_id: 'r2', passed: 0, results: [{ passed: false, actual: '3', error: '' }], previous: old })
  }
  const panel = component('AcceptancePanel', false)
  const original = panel.setup
  let state
  panel.setup = (p, ctx) => { state = original(p, ctx); return () => null }
  const renderer = createRenderer({ createComment: () => ({}), insert() {}, remove() {}, parentNode() {}, nextSibling() {} })
  const app = renderer.createApp({ render: () => h(panel, { context, api, runJob, onRepair: item => events.push(item) }) })
  app.mount({})
  await tick()
  return { state, calls, events, context, stop: () => app.unmount() }
}

test('editing suggestions and confirming a frozen suite never executes code, explicit approval runs exactly once', async () => {
  const f = await mount()
  try {
    const s = f.state
    assert.equal(s.cases.value[0].function, 'double')
    s.cases.value[0].input = '[3]'
    assert.equal(sample.input, '[2]')
    await s.confirmCases()
    assert.deepEqual(f.calls[1], { url: '/acceptance/confirm', payload: { revision_id: 'r2', cases: [{ ...sample, input: '[3]' }] } })
    await s.execute()
    assert.equal(f.calls.length, 2)
    s.requestRun()
    assert.equal(s.confirmation.value, 'run')
    assert.equal(f.calls.length, 2)
    await s.execute(); await s.execute()
    assert.equal(f.calls.length, 3)
    assert.deepEqual(f.calls[2], { url: '/acceptance/run', payload: { revision_id: 'r2', suite_id: 's1', confirmed: true } })
    assert.equal(s.latest.value.passed, 0)
    assert.equal(s.previous.value.revision_id, 'r1')
    assert.equal(s.previous.value.passed, 1)
    s.repair(0)
    assert.equal(f.events[0].kind, 'acceptance')
    assert.match(f.events[0].description, /输入 "\[3\]"\n预期 "4"\n实际 "3"/)
    assert.match(f.events[0].description, /边界值/)
    assert.equal(f.calls.length, 3)
    s.edit(s.suite.value.cases)
    s.cases.value[0].expected = '99'
    assert.equal(s.suites.value[0].cases[0].expected, '4')
  } finally { f.stop() }
})

test('invalid functions, unsaved drafts, historical revisions and unconfirmed actions cannot run a suite', async () => {
  const f = await mount()
  try {
    const s = f.state
    s.cases.value[0].function = '__unsafe'
    await s.confirmCases()
    assert.match(s.validation.value, /顶层函数/)
    s.cases.value[0].mode = 'stdio'
    s.cases.value[0].expected = 'A'.repeat(2001)
    await s.confirmCases()
    assert.match(s.validation.value, /2000/)
    s.cases.value[0].expected = ''
    assert.equal(f.calls.length, 1)
    await s.confirmCases()
    assert.equal(f.calls[1].payload.cases[0].function, '')
    s.requestRun()
    f.context.drafts = [{ path: 'main.py', content: 'new' }]
    await s.execute()
    assert.match(s.blocked.value, /草稿/)
    f.context.drafts = []
    f.context.latest_revision_id = 'r3'
    await s.execute()
    assert.match(s.blocked.value, /历史版本/)
    assert.equal(f.calls.length, 2)
  } finally { f.stop() }
})

test('switching versions ignores late acceptance data and keeps the run unconfirmed', async () => {
  let finish
  const f = await mount(new Promise(resolve => { finish = resolve }))
  try {
    f.context.revision_id = 'r3'
    await nextTick()
    finish(history)
    await tick()
    assert.equal(f.state.ready.value, false)
    assert.equal(f.state.suite.value, undefined)
    assert.equal(f.state.confirmation.value, '')
    assert.match(f.state.error.value, /不匹配/)
  } finally { f.stop() }
})
