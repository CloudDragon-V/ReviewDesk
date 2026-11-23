import test from 'node:test'
import assert from 'node:assert/strict'
import * as Vue from 'vue'
import * as VueSSR from 'vue/server-renderer'
import { component } from './load-component.js'

const reviewPanel = (ssr = true) => component('ReviewPanel', ssr, 'review-panel')

const findings = [
  { title: 'Unused import', path: 'a.py', start_line: 1, end_line: 1, severity: 'low', evidence: 'import os', recommendation: 'Remove unused import', status: 'new' },
  { title: 'Stock allocation', path: 'b.py', start_line: 4, end_line: 5, severity: 'high', evidence: 'stock -= quantity', recommendation: 'Check available stock', status: 'accepted' },
  { title: 'Duplicate receipt', path: 'c.py', start_line: 7, end_line: 8, severity: 'high', evidence: 'stock += quantity', recommendation: 'Reuse receipt result', status: 'new' },
]

test('GPT action is visible while saved DeepSeek reports retain their provider identity', async () => {
  const html = await VueSSR.renderToString(Vue.createSSRApp(reviewPanel(), {
    token: 'local', compact: true, provider: 'openai', review: { id: 'ds-report', report: { findings, mode: 'hybrid', usage: { model: 'deepseek-flash' } } },
  }))
  assert.match(html, /aria-label="AI 审查服务"/)
  assert.match(html, /aria-label="GPT 审查 · 先预览"/)
  assert.ok(html.includes('DeepSeek 审查报告'))
  assert.ok(html.indexOf('AI 审查服务') < html.indexOf('<details class="review-tools"'))
  const gpt = await VueSSR.renderToString(Vue.createSSRApp(reviewPanel(), {
    token: 'local', compact: true, provider: 'deepseek', review: { id: 'gpt-report', report: { findings, mode: 'hybrid', usage: { model: 'gpt-6.1-sol', provider: 'openai' } } },
  }))
  assert.match(gpt, /aria-label="DeepSeek 审查 · 先预览"/)
  assert.ok(gpt.includes('GPT 审查报告'))
})

test('specific model choice stays visible above collapsed tools and dirty action says save first', async () => {
  const html = await VueSSR.renderToString(Vue.createSSRApp(reviewPanel(), {
    token: 'local', compact: true, provider: 'openai', model: 'gpt-6-astra', dirty: true,
    models: [{ id: 'gpt-6.1-sol', name: 'GPT-6.1 Sol' }, { id: 'gpt-6-astra', name: 'GPT-6 Astra' }],
  }))
  assert.ok(html.indexOf('aria-label="审查模型"') < html.indexOf('<details class="review-tools"'))
  assert.match(html, /class="review-model" value="gpt-6-astra"/)
  assert.match(html, /保存并审查/)
})

test('compact review renders one selected detail while retaining report actions and saved disposition', async () => {
  const html = await VueSSR.renderToString(Vue.createSSRApp(reviewPanel(), {
    token: 'local', compact: true, selectedIndex: 1, review: { id: 'saved', report: { findings } },
  }))
  assert.equal((html.match(/class="card review-finding"/g) || []).length, 1)
  assert.ok(html.includes('Check available stock'))
  assert.ok(!html.includes('Remove unused import'))
  assert.ok(!html.includes('Reuse receipt result'))
  assert.ok(html.includes('b.py:4'))
  assert.ok(html.includes('已确认'))
  assert.ok(html.includes('/api/reviews/saved/download?format=json&amp;token=local'))
  assert.match(html, /<details class="review-report-details"[^>]*><summary[^>]*>/)
  assert.match(html, /<details class="review-filter-details"[^>]*><summary[^>]*>/)
  assert.ok(!html.includes('class="review-report-details" open'))
  assert.ok(!html.includes('class="review-filter-details" open'))
  assert.ok(html.indexOf('Check available stock') < html.indexOf('stock -= quantity'))
  for (const name of ['review-tools', 'finding-details']) {
    const section = html.match(new RegExp(`<details class="${name}"[^>]*>`))?.[0]
    assert.ok(section, name)
    assert.ok(!section.includes(' open'), name)
  }
  const toolsStart = html.indexOf('<details class="review-tools"')
  const detailsStart = html.indexOf('<details class="finding-details"')
  assert.ok(html.indexOf('aria-label="DeepSeek 审查 · 先预览"') < toolsStart)
  assert.ok(html.indexOf('本地复查并保存') > toolsStart)
  assert.ok(html.indexOf('Check available stock') < detailsStart)
  assert.ok(html.indexOf('class="button-row finding-disposition"') < detailsStart)
  assert.ok(html.indexOf('stock -= quantity') > detailsStart)
  assert.ok(html.indexOf('人工判断依据（选填）') > detailsStart)
})

test('a file without a selected issue never displays another file recommendation', async () => {
  const html = await VueSSR.renderToString(Vue.createSSRApp(reviewPanel(), { token: 'local', compact: true, selectedIndex: -1, findings }))
  assert.ok(html.includes('当前文件没有选中的审查问题'))
  assert.ok(!html.includes('class="card review-finding"'))
  assert.ok(!html.includes('Remove unused import'))
  assert.ok(html.includes('选择审查问题'))
  assert.ok(html.includes('本地复查并保存'))
})

test('out of range selections use the first available detail while regular mode retains the list', async () => {
  const compact = await VueSSR.renderToString(Vue.createSSRApp(reviewPanel(), { token: 'local', compact: true, selectedIndex: 99, findings }))
  assert.ok(compact.includes('Remove unused import'))
  assert.ok(!compact.includes('Check available stock'))
  const regular = await VueSSR.renderToString(Vue.createSSRApp(reviewPanel(), { token: 'local', findings }))
  assert.equal((regular.match(/class="card review-finding"/g) || []).length, 3)
})

test('filtered issue navigation emits original saved indices and matching source locations', async () => {
  const scope = Vue.effectScope(), events = []
  const props = Vue.reactive({ token: 'local', compact: true, selectedIndex: 0, review: null, findings, reviews: [], evidence: [] })
  try {
    const state = scope.run(() => reviewPanel(false).setup(props, { expose() {}, emit: (...args) => {
      events.push(args)
      if (args[0] === 'select') props.selectedIndex = args[1]
    } }))
    state.severity.value = 'high'
    await Vue.nextTick()
    assert.deepEqual(events, [['select', 1], ['locate', 'b.py', 4, 5]])
    assert.equal(state.visible.value[0].index, 1)
    state.moveSelection(1)
    await Vue.nextTick()
    assert.deepEqual(events.slice(-2), [['select', 2], ['locate', 'c.py', 7, 8]])
    assert.equal(state.visible.value[0].index, 2)
    props.selectedIndex = 0
    await Vue.nextTick()
    assert.equal(state.severity.value, '')
    assert.equal(state.visible.value[0].index, 0)
    props.selectedIndex = -1
    await Vue.nextTick()
    assert.deepEqual(state.visible.value, [])
    state.moveSelection(1)
    assert.deepEqual(events.slice(-2), [['select', 0], ['locate', 'a.py', 1, 1]])
  } finally { scope.stop() }
})

test('collapse signal closes auxiliary details without clearing selection, filters or unsaved judgments', async () => {
  const scope = Vue.effectScope()
  const props = Vue.reactive({ token: 'local', compact: true, selectedIndex: 1, collapseSignal: 0,
    review: { id: 'saved', report: { findings } }, findings: [], reviews: [], evidence: [] })
  try {
    const state = scope.run(() => reviewPanel(false).setup(props, { expose() {}, emit() {} }))
    const sections = [{ open: true }, { open: false }, { open: true }]
    state.panelRoot.value = { querySelectorAll: selector => {
      assert.equal(selector, 'details')
      return sections
    } }
    assert.equal(state.hasActiveFilters.value, false)
    state.query.value = 'Stock'
    state.noteDrafts.value[1] = '核对过库存分支，尚未保存'
    state.setVerification(1, findings[1], 'note', '保留核查草稿')
    await Vue.nextTick()
    props.collapseSignal++
    await Vue.nextTick()
    assert.deepEqual(sections.map(section => section.open), [false, false, false])
    assert.equal(state.query.value, 'Stock')
    assert.equal(state.hasActiveFilters.value, true)
    assert.equal(state.visible.value[0].index, 1)
    assert.equal(state.noteDrafts.value[1], '核对过库存分支，尚未保存')
    assert.equal(state.verificationDraft(1, findings[1]).note, '保留核查草稿')
    sections[0].open = true
    props.collapseSignal++
    await Vue.nextTick()
    assert.equal(sections[0].open, false)
    state.clearFilters()
    assert.equal(state.hasActiveFilters.value, false)
  } finally { scope.stop() }
})

test('parent review settings remain inside the collapsed tools section', async () => {
  const panel = reviewPanel()
  const html = await VueSSR.renderToString(Vue.createSSRApp({ render: () => Vue.h(panel,
    { token: 'local', compact: true, selectedIndex: 0, findings },
    { settings: () => Vue.h('div', { 'data-parent-settings': '' }, '审查方向与参数') }) }))
  const toolsStart = html.indexOf('<details class="review-tools"')
  const settingsStart = html.indexOf('审查方向与参数')
  const navigationStart = html.indexOf('class="review-selection"')
  assert.ok(toolsStart < settingsStart && settingsStart < navigationStart)
  assert.match(html.slice(settingsStart, navigationStart), /<\/details>/)
})
