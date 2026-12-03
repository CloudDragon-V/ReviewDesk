import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { parse, compileScript } from '@vue/compiler-sfc'
import * as Vue from 'vue'
import * as VueSSR from 'vue/server-renderer'
import * as utils from '../src/utils.js'
import * as intent from '../src/intent-workflow.js'

const requirement = '## 根据风险等级筛选结果，未指定时显示全部。 ##\n'
const context = () => ({ revision_id: 'revision-1', active_path: 'a.py', drafts: [
  { path: 'b.py', content: requirement + 'value = 2\n', expected_sha256: 'b-before', disk_sha256: 'b-disk' },
  { path: 'a.py', content: '##\n# 增加风险筛选参数。\n# 更新调用方。\n##\n', expected_sha256: 'a-before', disk_sha256: null },
] })

function loadPanel(modules, hooks, ssr = false) {
  const file = new URL('../src/components/GenerationPanel.vue', import.meta.url)
  const { descriptor } = parse(fs.readFileSync(file, 'utf8'))
  let source = compileScript(descriptor, { id: 'generation-test', inlineTemplate: ssr, templateOptions: { ssr } }).content
  source = source.replace(/import\s*\{([^}]+)\}\s*from\s*['"]([^'"]+)['"]/g, (_, bindings, module) => {
    assert.ok(module in modules, module)
    return `const {${bindings.replace(/\s+as\s+/g, ':')}} = modules[${JSON.stringify(module)}]`
  }).replace('export default', 'return')
  return new Function('modules', 'document', source)(modules, { activeElement: { focus() {} } })
}

async function panel({ failGeneration = false, failApply = false, failedJobMessage = '', delayedPreview = null, previewHandler = null, notebookHandler = null, beforeApply = null, beforeGenerate = null } = {}) {
  const mounted = [], unmounted = [], calls = [], events = []
  const modules = { vue: { ...Vue, onMounted: callback => mounted.push(callback), onBeforeUnmount: callback => unmounted.push(callback) },
    '../utils.js': utils, '../intent-workflow.js': intent, 'vue/server-renderer': VueSSR }
  const component = loadPanel(modules)
  const props = Vue.reactive({ context: context(), model: 'deepseek-flash', models: [{ id: 'deepseek-flash', name: 'DeepSeek' }],
    maxCostUsd: '10', initialMode: 'ai', busy: false, jobError: '', configuredKey: () => true })
  props.api = async (path, options) => {
    const body = options?.body ? JSON.parse(options.body) : null
    calls.push({ path, body })
    if (path === '/generation/preview') {
      if (delayedPreview) await delayedPreview
      const result = { preview_id: 'preview-1', model: body.model, mode: body.mode, generation_allowed: true,
        requirements: [{ id: 'req-1', path: 'a.py', start_line: 1, end_line: 4, text: '增加风险筛选参数。' }],
        files: [{ path: 'a.py', chars: 60 }, { path: 'b.py', chars: 80 }], memory: '记事本', context_stats: { context_chars: 150, estimated_tokens: 45 } }
      return previewHandler ? previewHandler(body, result, calls.filter(call => call.path === '/generation/preview').length) : result
    }
    if (path === '/generation/generate') { if (failGeneration) throw new Error('模型响应不完整'); return { job_id: 'generate' } }
    if (path === '/generation/apply') { if (failApply) throw new Error('磁盘内容已变化'); return { job_id: 'apply' } }
    if (path === '/generation/demo') return { job_id: 'demo' }
    if (path.startsWith('/generation/notebook/')) return notebookHandler ? notebookHandler(path) : { memory: '已保存的项目记事本', requirements: [] }
    throw new Error(path)
  }
  props.runJob = async (request, after) => {
    if (beforeApply && calls.some(call => call.path === '/generation/generate')) beforeApply(props)
    if (beforeGenerate && !calls.some(call => call.path === '/generation/generate')) beforeGenerate(props)
    const started = await request()
    if (failedJobMessage && started.job_id === 'generate') { props.jobError = failedJobMessage; return }
    const result = started.job_id === 'generate'
      ? { proposal_id: 'proposal-1', revision_id: 'revision-1', requirements: [{ id: 'req-1', path: 'a.py', text: '筛选' }],
        edits: [{ path: 'a.py', diff: '@@ -1 +1 @@\n-value = 1\n+value = 2\n', reason: '<img src=x onerror=alert(1)>' }],
        symbol_changes: [], program_before: { symbols: [], calls: [] }, program_after: { symbols: [], calls: [] }, usage: null }
      : { project_id: 'project-1', revision_id: 'revision-2', changed_paths: ['a.py', 'b.py'] }
    await after(result)
  }
  const scope = Vue.effectScope()
  const state = scope.run(() => component.setup(props, { expose() {}, emit: (name, value) => events.push({ name, value }) }))
  for (const callback of mounted) await callback()
  if (!delayedPreview) await new Promise(resolve => setImmediate(resolve))
  return { props, state, calls, events, stop() { for (const callback of unmounted) callback(); scope.stop() } }
}

test('captures all project drafts independently and fingerprints content, hash, revision and active file', () => {
  const source = context(), capture = intent.captureIntentContext(source)
  assert.deepEqual(capture.drafts.map(draft => draft.path), ['a.py', 'b.py'])
  const fingerprint = intent.intentFingerprint(source)
  source.drafts[0].content = 'changed after capture'
  assert.notEqual(intent.intentFingerprint(source), fingerprint)
  assert.equal(capture.drafts[1].content, requirement + 'value = 2\n')
  assert.notEqual(intent.intentFingerprint({ ...capture, revision_id: 'r2' }), fingerprint)
  assert.notEqual(intent.intentFingerprint({ ...capture, active_path: 'b.py' }), fingerprint)
  assert.notEqual(intent.intentFingerprint({ ...capture, drafts: capture.drafts.map(d => ({ ...d, disk_sha256: 'changed' })) }), fingerprint)
})

const settle = () => new Promise(resolve => setImmediate(resolve))
const deferred = () => { let resolve, reject; const promise = new Promise((yes, no) => { resolve = yes; reject = no }); return { promise, resolve, reject } }

test('switching model retains recognized requirements and drafts while recalculating a local preview', async () => {
  const next = deferred()
  const fixture = await panel({ previewHandler: (body, result, count) => count === 1 ? result : next.promise.then(() => ({ ...result, preview_id: 'gpt-preview' })) })
  try {
    const source = JSON.stringify(fixture.props.context)
    fixture.state.selectedModel.value = 'gpt-5.4'
    await Vue.nextTick()
    assert.equal(fixture.state.requirements.value.length, 1, 'switching model must not erase detected requirements')
    await settle()
    assert.equal(fixture.calls.at(-1).body.model, 'gpt-5.4')
    assert.equal(fixture.calls.filter(call => call.path === '/generation/preview').length, 2)
    await fixture.state.generate()
    assert.ok(fixture.calls.every(call => call.path === '/generation/preview'), 'pending recalculation cannot submit the old preview')
    next.resolve(); await settle()
    assert.equal(fixture.state.prepared.value.preview_id, 'gpt-preview')
    assert.equal(fixture.state.requirements.value.length, 1)
    assert.equal(JSON.stringify(fixture.props.context), source)
    await fixture.state.generate()
    assert.deepEqual(fixture.calls.at(-1), { path: '/generation/generate', body: { preview_id: 'gpt-preview' } })
  } finally { next.resolve(); fixture.stop() }
})

test('model switches during scanning discard obsolete responses and only the latest preview can generate', async () => {
  const waits = [deferred(), deferred(), deferred()]
  const fixture = await panel({ previewHandler: (body, result, count) => waits[count - 1].promise.then(() => ({ ...result, preview_id: `preview-${body.model}` })) })
  try {
    fixture.state.selectedModel.value = 'gpt-5.4'
    await settle()
    fixture.state.selectedModel.value = 'gpt-5.4-mini'
    await settle()
    assert.equal(fixture.calls.length, 3, 'model selection remains available during the initial scan')
    waits[2].resolve(); await settle()
    assert.equal(fixture.state.prepared.value.preview_id, 'preview-gpt-5.4-mini')
    waits[0].resolve(); waits[1].resolve(); await settle()
    assert.equal(fixture.state.prepared.value.preview_id, 'preview-gpt-5.4-mini')
    assert.equal(fixture.state.requirements.value.length, 1)
    await fixture.state.generate()
    assert.equal(fixture.calls.at(-1).body.preview_id, 'preview-gpt-5.4-mini')
  } finally { waits.forEach(wait => wait.resolve()); fixture.stop() }
})

test('invalid and insufficient cost caps preserve requirements and block generation until a valid local estimate returns', async () => {
  const fixture = await panel({ previewHandler: (body, result) => ({ ...result,
    generation_allowed: Number(body.max_cost_usd) >= 0.20 && Number(body.max_cost_usd) <= 10,
    budget_error: Number(body.max_cost_usd) >= 0.20 && Number(body.max_cost_usd) <= 10 ? null : '费用上限不足或无效，请调整后重试。', estimated_cost_usd: '0.18' }) })
  try {
    const source = JSON.stringify(fixture.props.context)
    for (const cap of ['', '-1', '0.01', '10.01']) {
      fixture.state.maxCostUsd.value = cap
      await Vue.nextTick()
      assert.equal(fixture.state.requirements.value.length, 1)
      await new Promise(resolve => setTimeout(resolve, 280))
      await fixture.state.generate()
      assert.ok(fixture.calls.every(call => call.path === '/generation/preview'))
      assert.match(fixture.state.generationBlockReason.value, /费用/)
      assert.equal(fixture.state.canGenerate.value, false)
    }
    fixture.state.maxCostUsd.value = '1.00'
    await new Promise(resolve => setTimeout(resolve, 280))
    assert.equal(fixture.state.requirements.value.length, 1)
    assert.equal(fixture.state.canGenerate.value, true)
    assert.equal(fixture.state.generationBlockReason.value, '')
    assert.equal(JSON.stringify(fixture.props.context), source)
  } finally { fixture.stop() }
})

test('cost edits debounce local scanning, invalidate sending immediately, and cancel queued scans on unmount', async () => {
  const fixture = await panel()
  try {
    for (const cap of ['1', '2', '3']) fixture.state.maxCostUsd.value = cap
    assert.equal(fixture.state.canGenerate.value, false)
    await fixture.state.generate()
    assert.equal(fixture.calls.length, 1)
    assert.equal(fixture.state.requirements.value.length, 1)
    await new Promise(resolve => setTimeout(resolve, 280))
    assert.equal(fixture.calls.length, 2)
    assert.equal(fixture.calls.at(-1).body.max_cost_usd, '3')
    assert.equal(fixture.state.canGenerate.value, true)
    fixture.state.maxCostUsd.value = '4'
  } finally { fixture.stop() }
  await new Promise(resolve => setTimeout(resolve, 280))
  assert.equal(fixture.calls.length, 2)
})

test('an obsolete scan error cannot replace the newest model preview, including an AI to demo switch', async () => {
  const old = deferred()
  const fixture = await panel({ previewHandler: (body, result, count) => count === 2 ? old.promise : { ...result, preview_id: `preview-${body.mode}-${count}` } })
  try {
    fixture.state.selectedModel.value = 'gpt-5.4'
    await settle()
    fixture.state.mode.value = 'demo'
    await settle()
    old.reject(new Error('旧请求超时')); await settle()
    assert.equal(fixture.state.localError.value, '')
    assert.equal(fixture.state.requirements.value.length, 1)
    assert.equal(fixture.state.prepared.value.preview_id, 'preview-demo-3')
    assert.equal(fixture.state.canGenerate.value, true)
    assert.ok(fixture.calls.every(call => call.path === '/generation/preview'))
  } finally { old.resolve(); fixture.stop() }
})

test('failed source rescans label retained requirements obsolete, block generation, and load a versioned saved notebook', async () => {
  const fixture = await panel({ previewHandler: (body, result, count) => {
    if (count > 1) throw new Error('需求块未闭合，请检查源码标记。')
    return result
  } })
  try {
    fixture.props.context.drafts[1].content = '##\n# unfinished'
    assert.equal(fixture.state.canGenerate.value, false)
    await fixture.state.prepare(); await settle()
    assert.equal(fixture.state.requirements.value.length, 1)
    assert.equal(fixture.state.previewFresh.value, false)
    assert.match(fixture.state.localError.value, /未闭合/)
    assert.deepEqual(fixture.state.savedNotebook.value, { revision_id: 'revision-1', memory: '已保存的项目记事本' })
    await fixture.state.generate()
    assert.equal(fixture.calls.some(call => call.path === '/generation/generate'), false)
    assert.match(fixture.props.context.drafts[1].content, /unfinished/)
  } finally { fixture.stop() }
})

test('a project without requirement blocks can still display its saved notebook without a generation request', async () => {
  const fixture = await panel({ previewHandler: () => { throw new Error('没有找到需求块。') } })
  try {
    await settle()
    assert.equal(fixture.state.requirements.value.length, 0)
    assert.equal(fixture.state.savedNotebook.value.revision_id, 'revision-1')
    assert.match(fixture.state.savedNotebook.value.memory, /已保存/)
    assert.equal(fixture.state.canGenerate.value, false)
    assert.deepEqual(fixture.calls.map(call => call.path), ['/generation/preview', '/generation/notebook/revision-1'])
  } finally { fixture.stop() }
})

test('a notebook response for a previous revision is discarded after changing project version', async () => {
  const old = deferred()
  const fixture = await panel({ previewHandler: () => { throw new Error('没有找到需求块。') }, notebookHandler: () => old.promise })
  try {
    fixture.props.context.revision_id = 'revision-new'
    old.resolve({ memory: 'wrong version notebook' }); await settle()
    assert.equal(fixture.state.savedNotebook.value, null)
    assert.equal(fixture.state.notebookLoading.value, false)
    assert.equal(fixture.state.canGenerate.value, false)
  } finally { old.resolve({ memory: '' }); fixture.stop() }
})

test('a last-moment draft change prevents submitting even a previously confirmed preview', async () => {
  const fixture = await panel({ beforeGenerate: props => { props.context.drafts[0].content += '# raced' } })
  try {
    await fixture.state.generate()
    assert.equal(fixture.calls.some(call => call.path === '/generation/generate'), false)
    assert.match(fixture.state.localError.value, /变化|重新扫描/)
    assert.match(fixture.props.context.drafts[0].content, /raced/)
  } finally { fixture.stop() }
})

test('opening the panel scans without saving drafts, paying, or invoking generation', async () => {
  const fixture = await panel()
  try {
    assert.deepEqual(fixture.calls.map(call => call.path), ['/generation/preview'])
    const body = fixture.calls[0].body
    assert.equal(body.revision_id, 'revision-1')
    assert.equal(body.mode, 'ai')
    assert.equal(body.max_cost_usd, '10')
    assert.equal('max_cost_cny' in body, false)
    assert.equal(body.budget, 24000)
    assert.equal(body.drafts.length, 2)
    assert.match(body.drafts[0].content, /##\n# 增加风险筛选参数/)
    assert.equal(fixture.state.requirements.value.length, 1)
    assert.equal(fixture.state.proposal.value, null)
  } finally { fixture.stop() }
})

test('a draft changed during scan invalidates its result and never submits generation', async () => {
  let release
  const pending = new Promise(resolve => { release = resolve })
  const fixture = await panel({ delayedPreview: pending })
  try {
    fixture.props.context.drafts[1].content += '# newer unsaved content\n'
    release()
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(fixture.state.stale.value, true)
    await fixture.state.generate()
    assert.deepEqual(fixture.calls.map(call => call.path), ['/generation/preview'])
    assert.match(fixture.state.localError.value, /重新扫描/)
    assert.match(fixture.props.context.drafts[1].content, /newer unsaved/)
  } finally { fixture.stop() }
})

test('generation only submits the confirmed preview ID and apply only submits server proposal IDs', async () => {
  const fixture = await panel()
  try {
    await fixture.state.generate()
    assert.equal(fixture.state.stage.value, 'proposal')
    assert.deepEqual(fixture.calls[1], { path: '/generation/generate', body: { preview_id: 'preview-1' } })
    assert.equal(fixture.events.some(event => event.name === 'applied'), false)
    await fixture.state.apply()
    assert.deepEqual(fixture.calls[2], { path: '/generation/apply', body: { proposal_id: 'proposal-1', revision_id: 'revision-1' } })
    const applied = fixture.events.find(event => event.name === 'applied')
    assert.equal(applied.value.result.revision_id, 'revision-2')
    assert.equal(applied.value.snapshot.drafts.length, 2)
    assert.equal(fixture.props.context.drafts[0].content, requirement + 'value = 2\n')
  } finally { fixture.stop() }
})

test('stale proposal and a last-moment draft race both block apply without losing buffers', async () => {
  for (const race of [false, true]) {
    const fixture = await panel({ beforeApply: race ? props => { props.context.drafts[0].content += '# last moment' } : null })
    try {
      await fixture.state.generate()
      if (!race) fixture.props.context.revision_id = 'revision-new'
      await fixture.state.apply()
      assert.equal(fixture.calls.some(call => call.path === '/generation/apply'), false)
      assert.equal(fixture.events.some(event => event.name === 'applied'), false)
      assert.match(fixture.state.localError.value, /变化|重新生成/)
    } finally { fixture.stop() }
  }
})

test('generation and apply failures retain drafts and show an actionable error', async () => {
  for (const failure of ['generation', 'apply']) {
    const fixture = await panel({ failGeneration: failure === 'generation', failApply: failure === 'apply' })
    const before = JSON.stringify(fixture.props.context)
    try {
      await fixture.state.generate()
      if (failure === 'apply') await fixture.state.apply()
      assert.match(fixture.state.localError.value, /模型响应不完整|磁盘内容已变化/)
      assert.equal(JSON.stringify(fixture.props.context), before)
      assert.equal(fixture.events.some(event => event.name === 'applied'), false)
      assert.equal(fixture.state.working.value, false)
    } finally { fixture.stop() }
  }
})

test('a failed OpenAI generation job shows a generation error without claiming a proposal ended, and rescans locally', async () => {
  for (const message of ['OpenAI 服务请求失败（HTTP 400）。', 'OpenAI 的 JSON 输出模式要求输入消息明确包含 JSON（HTTP 400）。']) {
  const f = await panel({ failedJobMessage: message })
  try {
    f.state.selectedModel.value = 'gpt-6-astra'
    await settle()
    const before = JSON.stringify(f.props.context)
    await f.state.generate()
    assert.equal(f.state.stage.value, 'requirements')
    assert.equal(f.state.proposal.value, null)
    assert.equal(f.state.requirements.value.length, 1)
    assert.equal(f.state.failureStage.value, 'generate')
    assert.equal(f.state.invalidNotice.value, '', 'generation failure must not also claim a proposal ended or failed to apply')
    assert.equal(f.state.retryLabel.value, '重新预览')
    assert.equal(f.state.localError.value, message)
    assert.equal(f.state.canGenerate.value, false)
    assert.equal(f.state.selectedModel.value, 'gpt-6-astra')
    assert.equal(f.state.maxCostUsd.value, '10')
    const sent = f.calls.filter(call => call.path === '/generation/generate').length
    await f.state.generate()
    assert.equal(f.calls.filter(call => call.path === '/generation/generate').length, sent)
    await f.state.prepare()
    assert.equal(f.calls.at(-1).path, '/generation/preview')
    assert.equal(f.calls.at(-1).body.model, 'gpt-6-astra')
    assert.equal(f.calls.at(-1).body.max_cost_usd, '10')
    assert.equal(f.calls.filter(call => call.path === '/generation/generate').length, sent, 'a local re-preview must never automatically repeat a paid request')
    assert.equal(f.state.requirements.value.length, 1)
    assert.equal(f.state.failureStage.value, '')
    assert.equal(f.state.localError.value, '')
    assert.equal(f.state.canGenerate.value, true)
    assert.equal(JSON.stringify(f.props.context), before)
  } finally { f.stop() }
  }
})

test('an apply failure retains the actual proposal but uses a distinct error phase', async () => {
  const f = await panel({ failApply: true })
  try {
    await f.state.generate(); await f.state.apply()
    assert.equal(f.state.failureStage.value, 'apply')
    assert.equal(f.state.stage.value, 'proposal')
    assert.equal(f.state.proposal.value.proposal_id, 'proposal-1')
    assert.equal(f.state.invalidNotice.value, '')
    assert.equal(f.state.retryLabel.value, '重新预览')
    assert.match(f.state.localError.value, /磁盘内容已变化/)
    assert.equal(f.events.some(event => event.name === 'applied'), false)
  } finally { f.stop() }
})

test('diff text stays literal, unknown usage stays unknown, and calls compare source-target rather than line IDs', () => {
  const rows = intent.intentDiffLines('--- a.py\n+++ a.py\n@@ -1 +1 @@\n-previous\n+<script>alert(1)</script>')
  assert.deepEqual(rows.map(row => row.kind), ['file', 'file', 'range', 'removed', 'added'])
  assert.equal(rows[4].text, '+<script>alert(1)</script>')
  assert.match(intent.intentUsageText(null), /未知/)
  assert.match(intent.intentUsageText({ total_tokens: 0, actual: false }), /未知/)
  assert.match(intent.intentUsageText({ total_tokens: 12, actual: true }), /12 token/)
  const a = { id: 'old', source: 'a::run', target: 'b::filter', resolved: true, line: 4 }
  const b = { ...a, id: 'new', line: 8 }
  assert.equal(intent.intentCallKey(a), intent.intentCallKey(b))
  assert.equal(intent.intentCallKeys({ calls: [a, { source: 'a', target: 'x', resolved: false }] }).size, 1)
  const before = { symbols: [{ id: 'a:4', path: 'a.py', qualified_name: 'run', kind: 'function' }, { id: 'b:8', path: 'b.py', qualified_name: 'filter', kind: 'function' }], calls: [{ source: 'a:4', target: 'b:8', resolved: true }] }
  const after = { symbols: [{ id: 'a:7', path: 'a.py', qualified_name: 'run', kind: 'function' }, { id: 'b:12', path: 'b.py', qualified_name: 'filter', kind: 'function' }], calls: [{ source: 'a:7', target: 'b:12', resolved: true }] }
  assert.deepEqual(intent.intentCallKeys(before), intent.intentCallKeys(after), 'line shifts do not turn retained calls into additions and removals')
})

test('local preview payload preserves invalid caps for scanning while the generation gate validates cost', () => {
  assert.throws(() => intent.intentPreviewPayload({}, { mode: 'ai', maxCostUsd: 1 }), /打开/)
  assert.throws(() => intent.intentPreviewPayload(context(), { mode: 'x', maxCostUsd: 1 }), /方式/)
  for (const maxCostUsd of ['', 0, -1, 'no', Infinity, 11]) {
    assert.equal(intent.intentPreviewPayload(context(), { mode: 'ai', maxCostUsd }).max_cost_usd, String(maxCostUsd))
    assert.match(intent.intentCostError(maxCostUsd), /费用/)
  }
  assert.equal(intent.intentCostError('0.20'), '')
  assert.equal(intent.intentCostError('10'), '')
  assert.equal(intent.intentCostError('', 'demo'), '')
})

test('actual Vue template explains the final comment protocol and escapes untrusted model names', async () => {
  const modules = { vue: Vue, 'vue/server-renderer': VueSSR, '../utils.js': utils, '../intent-workflow.js': intent }
  const component = loadPanel(modules, null, true)
  const html = await VueSSR.renderToString(Vue.createSSRApp(component, { context: {}, models: [{ id: 'unsafe', name: '<img src=x onerror=alert(1)>' }], api: async () => ({}), runJob: async () => {} }))
  assert.match(html, /无需选中文字/)
  assert.match(html, /## 根据风险等级筛选结果/)
  assert.match(html, /# 增加风险筛选参数/)
  assert.match(html, /单次费用上限（美元）/)
  assert.match(html, /默认上限 \$10/)
  assert.match(html, /&lt;img/)
  assert.doesNotMatch(html, /<img src=x/)
  assert.doesNotMatch(html, /\[\[1\]\]/)
})
