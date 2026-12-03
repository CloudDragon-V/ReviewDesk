import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { parse, compileScript } from '@vue/compiler-sfc'
import * as Vue from 'vue'
import * as VueSSR from 'vue/server-renderer'
import * as utils from '../src/utils.js'
import * as v3 from '../src/v3-utils.js'
import { component } from './load-component.js'

function appState() {
  const { descriptor } = parse(fs.readFileSync(new URL('../src/App.vue', import.meta.url), 'utf8'))
  let source = compileScript(descriptor, { id: 'app-contract' }).content
  source = source.replace(/import\s+(\w+)\s+from\s+['"]\.\/components\/[^'"]+['"]/g, (_, name) => `const ${name} = {}`)
  source = source.replace(/import\s*\{([^}]+)\}\s*from\s*['"]([^'"]+)['"]/g, (_, bindings, module) => {
    const target = ({ vue: 'Vue', './utils.js': 'utils', './v3-utils.js': 'v3' })[module]
    assert.ok(target, module)
    return `const {${bindings.replace(/\s+as\s+/g, ':')}} = ${target}`
  }).replace('export default', 'return')
  // Lifecycle bootstrap is irrelevant to isolated state transitions and must not use a live server.
  const definition = new Function('Vue', 'utils', 'v3', source)({ ...Vue, onMounted() {}, onUnmounted() {} }, utils, v3)
  return definition.setup({}, { expose() {} })
}

test('journal links restore the exact historical report, finding, file and evidence record', async () => {
  const originalFetch = globalThis.fetch, scope = Vue.effectScope()
  const old = { project_id: 'project', revision_id: 'old', sources: [{ path: 'first.py' }, { path: 'saved.py' }], program: {} }
  const reports = {
    latest: { id: 'latest', revision_id: 'old', report: { findings: [] } },
    earlier: { id: 'earlier', revision_id: 'old', report: { findings: [{ path: 'first.py', start_line: 1 }, { path: 'saved.py', start_line: 7 }] } },
  }
  const routes = {
    '/api/revisions/old': old,
    '/api/projects/project/revisions': { revisions: [{ id: 'new' }, { id: 'old' }] },
    '/api/manuals?revision_id=old': { manuals: [] },
    '/api/reviews?revision_id=old': { reviews: [reports.latest, reports.earlier] },
    '/api/reviews/latest': reports.latest, '/api/reviews/earlier': reports.earlier,
  }
  const requests = []
  globalThis.fetch = async path => {
    requests.push(path)
    assert.ok(Object.hasOwn(routes, path), path)
    return { ok: true, json: async () => routes[path] }
  }
  try {
    const state = scope.run(appState)
    state.revision.value = { project_id: 'project', revision_id: 'new' }
    const event = { revision_id: 'old', review_id: 'earlier', finding_index: 1 }
    await state.openJournalEvent(event, 'previous-project')
    assert.deepEqual(requests, [])
    await state.openJournalEvent(event, 'project')
    assert.equal(state.tab.value, 'code')
    assert.equal(state.editorSide.value, 'review')
    assert.equal(state.revision.value.revision_id, 'old')
    assert.equal(state.review.value.id, 'earlier')
    assert.equal(state.selectedFindingIndex.value, 1)
    assert.equal(state.sourceLine.value, 7)
    await state.openJournalEvent({ revision_id: 'old', path: 'saved.py' }, 'project')
    assert.equal(state.tab.value, 'code')
    assert.equal(state.sourcePath.value, 'saved.py')
    const opened = []
    state.productionPanel.value = { openEvidence: (...args) => opened.push(args) }
    await state.openJournalEvent({ revision_id: 'old', evidence_id: 'record-3' }, 'project')
    assert.equal(state.tab.value, 'production')
    assert.deepEqual(opened, [['old', 'record-3']])
  } finally { globalThis.fetch = originalFetch; scope.stop() }
})

test('overlapping directions count unique findings and combine with verification without changing saved indices', () => {
  const findings = [
    { title: 'old', category: 'optimization' },
    { title: 'one', review_dimensions: ['efficiency', 'robustness', 'robustness'], primary_dimension: 'efficiency', verification_status: 'supported', severity: 'high' },
    { title: 'two', review_dimensions: ['robustness'], primary_dimension: 'robustness', verification_status: 'inconclusive', severity: 'high' },
  ]
  assert.deepEqual(v3.summarizeDimensions(findings), { total: 3, unclassified: 1, counts: { robustness: 2, functionality: 0, efficiency: 1 } })
  assert.deepEqual(v3.filterFindings(findings, { dimensions: ['robustness', 'efficiency'], dimensionMode: 'all' }).map(item => item.index), [1])
  assert.deepEqual(v3.filterFindings(findings, { dimensions: ['robustness', 'efficiency'], groupByPrimary: true }).map(item => item.index), [2, 1])
  assert.deepEqual(v3.filterFindings(findings, { dimensions: ['robustness'], verification: 'supported', severity: 'high' }).map(item => item.index), [1])
  assert.deepEqual(v3.filterFindings(findings, { unclassified: true }).map(item => item.index), [0])
  assert.deepEqual(v3.normalizeDimensions(['unknown', 'efficiency', 'efficiency']), ['efficiency'])
})

test('historical accepted findings remain unverified and unclassified; escaped evidence is never trusted HTML', async () => {
  const html = await VueSSR.renderToString(Vue.createSSRApp(component('ReviewPanel'), {
    token: 'session', review: { id: 'old', report: { findings: [{ title: '旧意见', status: 'accepted', category: 'optimization', path: 'a.py', start_line: 1, end_line: 1, evidence: '<img src=x>', recommendation: '待核对' }] } },
  }))
  assert.ok(html.includes('已确认'))
  assert.ok(html.includes('未归类'))
  assert.ok(html.includes('尚未核查'))
  assert.ok(html.includes('&lt;img src=x&gt;'))
  assert.ok(!html.includes('<img src=x>'))
  assert.ok(html.includes('记录核查结论，可关联测试结果和修复提交。'))
})

test('finding details retain requirement snapshot, assumptions and separate verification state', async () => {
  const html = await VueSSR.renderToString(Vue.createSSRApp(component('ReviewPanel'), {
    token: 'session', review: { id: 'new', report: { specification: { id: 'spec-a', title: '订单契约', text: '缺货必须返回明确失败', source: 'user_requirement' }, findings: [{ title: '返回值风险', path: 'a.py', start_line: 1, end_line: 1, review_dimensions: ['robustness', 'functionality'], primary_dimension: 'functionality', verification_status: 'inconclusive', assumptions: ['上游允许空库存'], spec_refs: ['spec-a'] }] } },
  }))
  for (const text of ['功能性 · 主方向', '健壮性', '证据不足', '上游允许空库存', '订单契约', '缺货必须返回明确失败', '共 1 条独立建议']) assert.ok(html.includes(text), text)
})

test('review lists executed checks and keeps local processing failures in a collapsed record', async () => {
  const html = await VueSSR.renderToString(Vue.createSSRApp(component('ReviewPanel'), {
    token: 'session', review: { id: 'local', report: { mode: 'local', findings: [], limitations: ['Ruff 执行失败：启动超时'], coverage: { tasks: [
      { id: 'local', dimension: 'robustness', status: 'static_partial', instruction: '检查异常处理' },
      { id: 'model', dimension: 'functionality', status: 'not_covered', instruction: '检查业务逻辑' },
      { id: 'skipped', dimension: 'efficiency', status: 'not_selected', instruction: '检查重复查询' },
    ] } } },
  }))
  assert.match(html, /本次检查项目 · 1 项/)
  assert.ok(html.includes('检查异常处理'))
  assert.ok(!html.includes('检查业务逻辑'))
  assert.ok(!html.includes('检查重复查询'))
  const record = html.match(/<details[^>]*><summary[^>]*>处理记录<\/summary>/)?.[0]
  assert.ok(record)
  assert.ok(!record.includes(' open'))
  assert.ok(html.includes('Ruff 执行失败：启动超时'))
})

test('external import accepts only a bounded result object without inventing pass or source matching', () => {
  assert.throws(() => v3.parseEvidenceJson('{'), /有效的 JSON/)
  for (const value of ['[]', 'null', '"passed"']) assert.throws(() => v3.parseEvidenceJson(value), /一份结果记录/)
  assert.throws(() => v3.parseEvidenceJson(' '.repeat(1024 * 1024 + 1)), /1 MiB/)
  const value = v3.parseEvidenceJson('{"status":"not_run","environment":{}}')
  assert.equal(value.status, 'not_run')
  assert.equal(value.match_status, undefined)
  assert.equal(value.verification_status, undefined)
})

test('dual-side diff rows keep removed lines off the target side and added lines off the base side', () => {
  const rows = v3.diffRows('--- a/a.py\n+++ b/a.py\n@@ -2,2 +2,3 @@\n old\n-remove\n+add\n+more\n')
  assert.deepEqual(rows.slice(3, 7).map(({ kind, oldLine, newLine }) => [kind, oldLine, newLine]), [
    ['context', 2, 2], ['deletion', 3, null], ['addition', null, 3], ['addition', null, 4],
  ])
})

test('saved result recovery offers only save_review, never generic retry for unknown paid requests', async () => {
  const html = await VueSSR.renderToString(Vue.createSSRApp(component('JobHistory'), {
    jobs: [{ id: 'save', status: 'failed', recovery_action: 'save_review', events: [{ stage: 'saving', message: '写入报告失败', created_at: '2026-11-06T00:00:00Z' }] }, { id: 'unknown', status: 'interrupted', request_status: 'submitted', recovery_action: '' }],
  }))
  assert.equal((html.match(/仅恢复保存报告/g) || []).length, 1)
  assert.ok(html.includes('不重新发送模型请求'))
  assert.ok(html.includes('写入报告失败'))
  assert.ok(!html.includes('取消排队'))
})

test('production requirement and evidence mutations use immutable project and revision routes', async () => {
  const calls = [], events = []
  const props = Vue.reactive({ revision: { project_id: 'project-a', revision_id: 'revision-a', project_name: '订单', sources: [{ path: 'a.py', sha256: 'source-hash' }] }, revisions: [{ id: 'revision-a' }], review: null, reviews: [], busy: false, specificationId: '', gitScopeId: '', api: async (path, options) => {
    calls.push({ path, options })
    if (options?.method === 'POST' && path.endsWith('/specifications')) return { id: 'spec-1', ...JSON.parse(options.body) }
    if (options?.method === 'POST' && path.endsWith('/evidence')) return { id: 'evidence-1', match_status: 'mismatched', ...JSON.parse(options.body) }
    return { specifications: [], scopes: [], evidence: [], reviews: [] }
  } })
  const scope = Vue.effectScope()
  const state = scope.run(() => component('ProductionPanel', false).setup(props, { expose() {}, emit: (...args) => events.push(args) }))
  await new Promise(resolve => setTimeout(resolve, 0))
  state.spec.value = { title: '订单约定', text: '金额非负', source: 'user_requirement', version: '1', confirmed_by: '开发者' }
  await state.saveSpecification()
  assert.ok(calls.find(item => item.path === '/projects/project-a/specifications' && item.options?.method === 'POST'))
  assert.ok(events.find(item => item[0] === 'update:specificationId' && item[1] === 'spec-1'))
  await state.evidenceTemplate()
  const template = JSON.parse(state.evidenceText.value)
  assert.equal(template.status, 'not_run')
  assert.deepEqual(template.source_hashes, { 'a.py': 'source-hash' })
  await state.saveEvidence()
  assert.ok(calls.find(item => item.path === '/revisions/revision-a/evidence' && item.options?.method === 'POST'))
  assert.ok(events.find(item => item[0] === 'notice' && item[1].includes('不匹配')))
  scope.stop()
})

test('review direction, requirement, Git scope and budget changes invalidate a previously confirmed preview', () => {
  const scope = Vue.effectScope()
  try {
    const state = scope.run(appState)
    state.revision.value = { revision_id: 'revision-a', project_id: 'project-a' }
    assert.deepEqual(state.reviewPayload(false).review_dimensions, ['robustness', 'functionality', 'efficiency'])
    for (const change of [() => { state.reviewDimensions.value = ['functionality'] }, () => { state.specificationId.value = 'spec-a' }, () => { state.gitScopeId.value = 'git-a' }, () => { state.reviewBudget.value = 7000 }, () => { state.revision.value = { revision_id: 'revision-b' } }]) {
      state.previewKind.value = 'review'; state.preview.value = { preview_id: 'old' }; state.previewPayload.value = { revision_id: 'old' }
      change()
      assert.equal(state.preview.value, null)
      assert.equal(state.previewPayload.value, null)
    }
    const payload = state.reviewPayload(false)
    assert.equal(payload.specification_id, 'spec-a')
    assert.equal(payload.git_scope_id, 'git-a')
    state.reviewDimensions.value = []
    assert.throws(() => state.reviewPayload(false), /至少选择一个/)
  } finally { scope.stop() }
})

test('reopening a saved revision retains its concrete processing records', async () => {
  const originalFetch = globalThis.fetch, scope = Vue.effectScope()
  const snapshot = { revision_id: 'revision-a', project_id: 'project-a', sources: [], program: { limitations: ['module.py：语法解析失败'] } }
  globalThis.fetch = async path => ({ ok: true, json: async () => path === '/api/revisions/revision-a' ? snapshot : {} })
  try {
    const state = scope.run(appState)
    await state.openRevision('revision-a')
    assert.deepEqual(state.importLimitations.value, snapshot.program.limitations)
  } finally { globalThis.fetch = originalFetch; scope.stop() }
})

test('targeted knowledge review uses the same direction and production evidence selection as normal review', async () => {
  const originalFetch = globalThis.fetch, requests = [], scope = Vue.effectScope()
  globalThis.fetch = async (path, options) => { requests.push({ path, body: JSON.parse(options.body) }); return { ok: true, json: async () => ({ preview_id: 'preview-a', context: 'exact selected code' }) } }
  try {
    const state = scope.run(appState)
    state.revision.value = { revision_id: 'revision-a', project_id: 'project-a' }
    state.bootstrap.value = { has_key: true }
    state.reviewDimensions.value = ['robustness']; state.specificationId.value = 'spec-a'; state.gitScopeId.value = 'git-a'
    state.query.value = '库存失败'; state.searchResults.value = [{ id: 'unit-a' }]; state.selectedUnits.value = ['unit-a']
    await state.useEvidence('review')
    assert.equal(requests[0].path, '/api/review/preview')
    assert.deepEqual(requests[0].body.review_dimensions, ['robustness'])
    assert.equal(requests[0].body.specification_id, 'spec-a')
    assert.equal(requests[0].body.git_scope_id, 'git-a')
    assert.deepEqual(requests[0].body.evidence_selection.unit_ids, ['unit-a'])
    assert.equal(state.preview.value.preview_id, 'preview-a')
  } finally { globalThis.fetch = originalFetch; scope.stop() }
})

test('performance comparison preserves mismatched conditions and sends optional supporting records', async () => {
  const requests = [], scope = Vue.effectScope()
  let response = { comparable: false, reasons: ['两份记录的运行环境不同'], changes: null, outcome: 'unknown' }
  const props = Vue.reactive({ revision: { project_id: 'p', revision_id: 'r2', sources: [] }, revisions: [], review: null, reviews: [], busy: false, specificationId: '', gitScopeId: '', api: async (path, options) => {
    if (options?.method === 'POST') { requests.push({ path, body: JSON.parse(options.body) }); return response }
    return { specifications: [], scopes: [], evidence: [] }
  } })
  try {
    const state = scope.run(() => component('ProductionPanel', false).setup(props, { expose() {}, emit() {} }))
    await new Promise(resolve => setTimeout(resolve, 0))
    state.benchmarkBase.value = 'b1'; state.benchmarkTarget.value = 'b2'
    await state.compareBenchmarks()
    assert.equal(state.benchmarkComparison.value.comparable, false)
    assert.equal(state.benchmarkComparison.value.changes, null)
    assert.deepEqual(state.benchmarkComparison.value.reasons, response.reasons)
    assert.deepEqual(requests.at(-1).body.correctness_evidence_ids, [])
    response = { comparable: true, outcome: 'improved', base: { summary: { n: 1, median: 20, stdev: null } }, target: { summary: { n: 1, median: 10, stdev: null } }, changes: { median: { delta: -10, percent_change: -50, outcome: 'improved' } } }
    await state.compareBenchmarks()
    assert.equal(state.benchmarkComparison.value.comparable, true)
    assert.deepEqual(requests.at(-1).body.correctness_evidence_ids, [])
    assert.equal(state.measurement(state.benchmarkComparison.value.base.summary.stdev), '—')
    state.correctnessEvidence.value = ['base-test', 'target-test']
    await state.compareBenchmarks()
    assert.deepEqual(requests.at(-1), { path: '/benchmark-comparison', body: { base_evidence_id: 'b1', target_evidence_id: 'b2', correctness_evidence_ids: ['base-test', 'target-test'], goal: 'lower' } })
    assert.equal(state.benchmarkComparison.value.changes.median.percent_change, -50)
    state.benchmarkGoal.value = 'higher'
    await Vue.nextTick()
    assert.equal(state.benchmarkComparison.value, null)
  } finally { scope.stop() }
})

test('verification drafts keep the event seen when editing began instead of adopting a later refresh', () => {
  const props = Vue.reactive({ review: { id: 'report', report: { findings: [{ verification_status: 'supported', verification_record: { id: 'event-old' } }] } }, reviews: [], findings: [], token: '', busy: false, evidence: [] })
  const scope = Vue.effectScope()
  try {
    const state = scope.run(() => component('ReviewPanel', false).setup(props, { expose() {}, emit() {} }))
    state.setVerification(0, props.review.report.findings[0], 'note', 'draft from an older event')
    props.review.report.findings[0].verification_record = { id: 'event-new', note: 'another tab saved' }
    assert.equal(state.verificationDraft(0, props.review.report.findings[0]).expected_event_id, 'event-old')
    assert.equal(state.hasVerificationConflict(0, props.review.report.findings[0]), true)
    delete state.verificationDrafts.value[0]
    assert.equal(state.verificationDraft(0, props.review.report.findings[0]).expected_event_id, 'event-new')
    assert.equal(state.verificationDraft(0, props.review.report.findings[0]).note, '')
  } finally { scope.stop() }
})

test('a rejected stale verification refreshes the report without automatically resubmitting the draft', async () => {
  const originalFetch = globalThis.fetch, requests = [], scope = Vue.effectScope()
  globalThis.fetch = async (path, options) => {
    requests.push({ path, method: options.method || 'GET', body: options.body && JSON.parse(options.body) })
    return options.method === 'POST' ? { ok: false, status: 400, json: async () => ({ detail: '核查记录已更新，请重新核对' }) } : { ok: true, json: async () => ({ id: 'report', report: { findings: [{ verification_record: { id: 'event-new' } }] } }) }
  }
  try {
    const state = scope.run(appState)
    state.review.value = { id: 'report', report: { findings: [{ verification_record: { id: 'event-old' } }] } }
    await state.verifyFinding(0, { expected_event_id: 'event-old', verification_status: 'supported', method: 'human_review', note: 'old draft', evidence_ids: [], fix_commit: '' })
    assert.equal(requests.filter(item => item.method === 'POST').length, 1)
    assert.equal(requests[0].body.expected_event_id, 'event-old')
    assert.equal(state.review.value.report.findings[0].verification_record.id, 'event-new')
    assert.ok(state.error.value.includes('已读取最新报告'))
  } finally { globalThis.fetch = originalFetch; scope.stop() }
})
