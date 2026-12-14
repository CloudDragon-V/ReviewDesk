import test from 'node:test'
import assert from 'node:assert/strict'
import { createRenderer, h, nextTick, reactive } from 'vue'
import { component } from './load-component.js'
import { formatIntentBlock } from '../src/natural-intent.js'

const tick = () => new Promise(resolve => setImmediate(resolve))
const blank = revision_id => ({ revision_id, version: 0, requirements: '', conventions: '', enabled: false, history: [] })

// Exercise the real setup and lifecycle against a comment-only renderer.
async function mount(api, readOnly = false) {
  const events = [], props = reactive({ revisionId: 'r1', readOnly })
  const panel = component('ProjectMemory', false)
  const original = panel.setup
  let state
  panel.setup = (p, context) => { state = original(p, context); return () => null }
  const renderer = createRenderer({ createComment: () => ({}), insert() {}, remove() {}, parentNode() {}, nextSibling() {} })
  const app = renderer.createApp({ render: () => h(panel, { ...props, api,
    onSaved: value => events.push(value), onContinue: value => events.push(value), onClose: () => events.push('close') }) })
  app.mount({})
  await tick()
  return { state, props, events, stop: () => app.unmount() }
}

test('only the independent writable memory panel can quote history and it requires a new instruction', async () => {
  const item = { text: '旧需求\n' + '条'.repeat(180), revision_id: 'r0', paths: ['old.py'] }
  const calls = []
  const f = await mount(async path => { calls.push(path); return { ...blank('r1'), history: [item] } })
  try {
    f.state.continueRequirement(item)
    f.props.targetPath = 'main.py'
    await nextTick()
    f.state.requirements.value = '尚未保存'
    f.state.continueRequirement(item)
    f.state.requirements.value = ''
    f.props.readOnly = true
    await nextTick()
    f.state.continueRequirement(item)
    assert.deepEqual(f.events, [])
    f.props.readOnly = false
    await nextTick()
    f.state.continueRequirement(item)
    const reference = '旧需求 ' + '条'.repeat(136) + '…'
    assert.deepEqual(f.events, [{ path: 'main.py', revisionId: 'r1', reference }])
    assert.equal(formatIntentBlock('  ', reference), '')
    assert.equal(formatIntentBlock('加入阈值', reference), '##\n# 继续修改已应用需求「' + reference + '」。\n# 加入阈值\n##')
    assert.deepEqual(calls, ['/generation/memory/r1'])
  } finally { f.stop() }
})

test('project memory saves a versioned opt-in without submitting history or requesting a model', async () => {
  const calls = []
  const f = await mount(async (path, options) => {
    calls.push({ path, body: options && JSON.parse(options.body) })
    if (!options) return { ...blank('r1'), version: 4, history: [{ text: 'history stays local' }] }
    return { ...blank('r1'), ...calls.at(-1).body, version: 5 }
  })
  try {
    const s = f.state
    assert.equal(s.enabled.value, false)
    assert.equal(calls[0].path, '/generation/memory/r1')
    s.requirements.value = '保留两位小数'
    s.conventions.value = '使用标准库'
    s.enabled.value = true
    await s.save()
    assert.deepEqual(calls[1], { path: '/generation/memory', body: {
      revision_id: 'r1', version: 4, requirements: '保留两位小数', conventions: '使用标准库', enabled: true,
    } })
    assert.equal(calls.length, 2)
    assert.equal(f.events[0].version, 5)
    assert.equal(f.events[1], 'close')
  } finally { f.stop() }
})

test('memory conflicts retain edits and clearing requires a separate confirmation', async () => {
  const writes = []
  const f = await mount(async (_, options) => {
    if (!options) return { ...blank('r1'), enabled: true, requirements: '旧版', version: writes.length + 1 }
    writes.push(JSON.parse(options.body))
    if (writes.length === 1) throw new Error('项目记忆已变化，请重新读取后再保存。')
    return { ...blank('r1'), version: 3 }
  })
  try {
    const s = f.state
    s.requirements.value = '保留修改'
    await s.save()
    assert.match(s.error.value, /已变化/)
    assert.equal(s.requirements.value, '保留修改')
    s.close()
    assert.equal(s.confirmation.value, 'discard')
    assert.deepEqual(f.events, [])
    await s.load()
    await s.save(true)
    assert.equal(writes.length, 1)
    s.confirmation.value = 'clear'
    await s.save(true)
    assert.deepEqual(writes[1], { revision_id: 'r1', version: 2, requirements: '', conventions: '', enabled: false })
  } finally { f.stop() }
})

test('memory from an old response cannot replace a new revision, historical and oversized edits cannot save', async () => {
  let finish
  const calls = []
  const f = await mount(async path => {
    calls.push(path)
    if (path.endsWith('/r1')) return new Promise(resolve => { finish = resolve })
    return blank('r2')
  }, true)
  try {
    f.props.revisionId = 'r2'
    await tick()
    finish({ ...blank('r1'), enabled: true, conventions: 'old' })
    await tick()
    assert.equal(f.state.saved.value.revision_id, 'r2')
    assert.equal(f.state.enabled.value, false)
    f.state.conventions.value = '新约定'
    await f.state.save()
    f.props.readOnly = false
    await nextTick()
    f.state.conventions.value = '中'.repeat(2001)
    await f.state.save()
    assert.deepEqual(calls, ['/generation/memory/r1', '/generation/memory/r2'])
  } finally { f.stop() }
})
