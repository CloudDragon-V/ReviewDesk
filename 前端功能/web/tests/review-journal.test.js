import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc'
import * as Vue from 'vue'
import * as SSR from 'vue/server-renderer'

const { descriptor } = parse(fs.readFileSync(new URL('../src/components/ReviewJournal.vue', import.meta.url), 'utf8'))
const script = compileScript(descriptor, { id: 'journal' })
const asFunction = (source, exported) => new Function('Vue', 'SSR', source
  .replace(/import\s*\{([^}]+)\}\s*from\s*["']([^"']+)["']/g, (_, bindings, module) =>
    `const {${bindings.replace(/\s+as\s+/g, ':')}} = ${module === 'vue' ? 'Vue' : 'SSR'}`)
  .replace(exported, 'return '))(Vue, SSR)
const component = asFunction(script.content, 'export default')
const template = compileTemplate({ source: descriptor.template.content, filename: 'ReviewJournal.vue', id: 'journal', ssr: true, ssrCssVars: [], compilerOptions: { bindingMetadata: script.bindings } })
const ssrRender = asFunction(template.code, 'export ')
function journal(api, projectId = 'example') {
  const props = Vue.reactive({ api, projectId, refreshKey: 0, busy: false })
  const scope = Vue.effectScope()
  const state = scope.run(() => component.setup(props, { expose() {}, emit() {} }))
  const render = () => SSR.renderToString(Vue.createSSRApp({ ...component, setup: () => state, ssrRender }, props))
  return { props, state, render, stop: () => scope.stop() }
}
const settled = async () => { await new Promise(resolve => setImmediate(resolve)); await Vue.nextTick() }
const event = (id, kind, date, extra = {}) => ({ id, kind, title: id, revision_id: 'revision1', created_at: date.toISOString(), ...extra })

test('generation journal shows committed requirements, changed files and both revision entry points as text', async () => {
  const entry = event('应用需求生成', 'generation', new Date(), {
    detail: '增加风险筛选', requirement_count: 1, changed_paths: ['main.py', 'view.py'],
    source_revision_id: 'before-version', mode: 'demo', checked: 'python-compile-only',
    requirements: [{ id: 'r1', path: 'main.py', start_line: 4, text: '<img src=x onerror=alert(1)> 更新调用方' }],
  })
  const panel = journal(async () => ({ events: [entry], next_cursor: null }))
  try {
    await settled()
    const html = await panel.render()
    assert.ok(html.includes('1 个需求 · 2 个改动文件'))
    assert.ok(html.includes('main.py、view.py'))
    assert.ok(html.includes('打开生成前的版本'))
    assert.ok(html.includes('打开应用后的版本'))
    assert.ok(html.includes('未运行项目测试'))
    assert.ok(html.includes('&lt;img'))
    assert.ok(!html.includes('<img src=x'))
  } finally { panel.stop() }
})

test('collapsed events identify the file, model, finding count or first Lab outcome', async () => {
  const now = new Date()
  const outcome = '一周实验完成：3 套成品入库，业务账目核对通过'
  const long = '物料已入库'.repeat(14)
  const rows = [
    event('保存代码文件', 'edit', now, { path: 'src/part/__init__.py' }),
    event('审查报告', 'review', now, { model: 'model-a', finding_count: 0 }),
    event('导入工厂实验', 'evidence', now, { detail: outcome + '。随后核查库存。', lab_events: [{}] }),
    event('长结果', 'evidence', now, { detail: long, lab_events: [{}] }),
  ]
  const panel = journal(async () => ({ events: rows, next_cursor: null }))
  try {
    await settled()
    const html = await panel.render()
    const contexts = [...html.matchAll(/class="journal-context">([^<]+)<\/span>/g)].map(match => match[1])
    assert.deepEqual(contexts, ['__init__.py', 'model-a · 0 条意见', outcome, long.slice(0, 59) + '…'])
    assert.ok(html.includes(outcome + '。随后核查库存。'))
    assert.ok(html.includes(long))
  } finally { panel.stop() }
})

test('groups by local midnight, pages into the same day, and shows actual Lab time separately', async () => {
  const evening = new Date(2026, 10, 20, 23, 59)
  const morning = new Date(2026, 10, 21, 0, 1)
  const calls = []
  const panel = journal(async path => {
    calls.push(path)
    return calls.length === 1
      ? { events: [event('实验结果', 'evidence', morning, { evidence_id: 'e1', lab_events: [{ actor: '仓管员', title: '<收货>', detail: '入库 3 件', sim_minute: 1440, status: 'done' }] })], next_cursor: 'a+b/c' }
      : { events: [event('复查', 'verification', morning, { review_id: 'old', finding_index: 1 }), event('首次导入', 'import', evening)], next_cursor: null }
  })
  try {
    await settled()
    await panel.state.load(true)
    assert.equal(calls[1], '/projects/example/journal?limit=50&cursor=a%2Bb%2Fc')
    assert.equal(panel.state.days.value.length, 2)
    assert.deepEqual(panel.state.days.value[0].counts, { evidence: 1, verification: 1 })
    const html = await panel.render()
    for (const label of ['已显示 3 条记录', '00:01', '23:59', '虚拟员工 · 实验时间', '第 2 天 09:00', '已完成', '&lt;收货&gt;', '打开证据记录', '打开核查意见', '打开代码版本']) assert.ok(html.includes(label), label)
    assert.match(html, /<details open class="journal-day"/)
    assert.match(html, /<details class="journal-day"/)
    assert.ok(!html.includes('加载更早的记录'))
  } finally { panel.stop() }
})

test('drops pending results from a previous project and refreshes only the active project', async () => {
  const requests = []
  const panel = journal(path => new Promise(resolve => requests.push({ path, resolve })))
  try {
    panel.props.projectId = '另一个'
    requests[1].resolve({ events: [], next_cursor: null })
    await settled()
    requests[0].resolve({ events: [event('前项目源文件', 'edit', new Date())], next_cursor: 'stale' })
    await settled()
    assert.equal(panel.state.events.value.length, 0)
    assert.equal(panel.state.cursor.value, null)
    assert.ok((await panel.render()).includes('这个项目还没有审查记录'))
    panel.props.refreshKey++
    assert.equal(requests[2].path, `/projects/${encodeURIComponent('另一个')}/journal?limit=50`)
    requests[2].resolve({ events: [event('新项目报告', 'review', new Date(), { review_id: 'review-2', finding_count: 0 })], next_cursor: null })
    await settled()
    assert.ok((await panel.render()).includes('0 条意见'))
    panel.props.projectId = ''
    assert.ok((await panel.render()).includes('打开项目即可查看'))
  } finally { panel.stop() }
})
