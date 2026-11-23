import test from 'node:test'
import assert from 'node:assert/strict'
import * as Vue from 'vue'
import * as VueSSR from 'vue/server-renderer'
import * as v3 from '../src/v3-utils.js'
import { component } from './load-component.js'

const file = (path, size = 20) => ({ name: path.split('/').at(-1), webkitRelativePath: path, size })
test('directory upload removes environment noise before limits and explicitly preserves its root for backend normalization', () => {
  const sources = [file('demo/main.py'), file('demo/pkg/__init__.py'), file('demo/pkg/logic.py'), file('demo/.venv/lib.py'), file('demo/node_modules/n.py'), file('demo/build/a.py'), file('demo/.cache/b.py'), file('demo/secrets.py'), file('demo/README.md')]
  const selected = v3.selectPythonFiles(sources, true)
  assert.equal(selected.root, 'demo')
  assert.deepEqual(selected.files.map(f => f.webkitRelativePath), ['demo/main.py', 'demo/pkg/__init__.py', 'demo/pkg/logic.py'])
  assert.equal(selected.skipped, 6)
  assert.throws(() => v3.selectPythonFiles([file('a/x.py'), file('b/y.py')], true), /目录路径不一致/)
  assert.equal(v3.selectPythonFiles([{ name: 'main.py', size: 10 }]).root, '')
})

test('file counts and size failures are checked before decoding without silently truncating a project', () => {
  assert.equal(v3.selectPythonFiles(Array.from({ length: 1500 }, (_, i) => file(`demo/${i}.py`)), true).files.length, 1500)
  assert.throws(() => v3.selectPythonFiles(Array.from({ length: 1501 }, (_, i) => file(`demo/${i}.py`)), true), /1500/)
  assert.equal(v3.selectPythonFiles([...Array.from({ length: 1500 }, (_, i) => file(`demo/${i}.py`)), file('demo/build/generated.py'), file('demo/README.md')], true).files.length, 1500)
  assert.throws(() => v3.selectPythonFiles([file('big.py', 262145)]), /256 KiB/)
  assert.throws(() => v3.selectPythonFiles(Array.from({ length: 33 }, (_, i) => file(`${i}.py`, 262144))), /8 MiB/)
})

test('Python uploads decode UTF-8 and declared GBK without replacing invalid bytes', () => {
  assert.equal(v3.decodePythonBytes(new TextEncoder().encode('名称 = "中文"\n')), '名称 = "中文"\n')
  const gbk = Uint8Array.from([...Buffer.from('# coding: gbk\nname = "'), 0xd6, 0xd0, 0xce, 0xc4, ...Buffer.from('"\n')])
  assert.equal(v3.decodePythonBytes(gbk), '# coding: gbk\nname = "中文"\n')
  assert.throws(() => v3.decodePythonBytes(Uint8Array.of(0xff), 'bad.py'), /bad.py.*解码/)
  assert.throws(() => v3.decodePythonBytes(Uint8Array.from([239, 187, 191, ...Buffer.from('# coding: gbk\n')])), /冲突/)
  assert.equal(v3.decodePythonBytes(Uint8Array.from([...Buffer.from('# coding: latin-1\n#'), 0x81])).endsWith('\x81'), true)
})

test('finding filters retain original report indices so edits target the correct persisted finding', () => {
  const findings = [{ title: 'A', severity: 'low', path: 'a.py', status: 'ignored' }, { title: 'B', severity: 'high', path: 'b.py', status: 'new' }, { title: 'C', severity: 'high', path: 'b.py', status: 'accepted' }]
  assert.deepEqual(v3.filterFindings(findings, { severity: 'high', status: 'accepted', path: 'b.py' }).map(item => item.index), [2])
  assert.deepEqual(v3.filterFindings(findings, { query: 'b.py', status: 'new' }).map(item => item.index), [1])
})

test('review UI safely renders real evidence, disposition and authenticated local report downloads', async () => {
  const review = { id: 'saved', report: { mode: 'local', findings: [{ title: '默认值风险 <script>', path: 'main.py', start_line: 2, end_line: 3, severity: 'high', status: 'accepted', source: 'static', evidence: 'def x(items=[]):', recommendation: '使用 None 并在函数内初始化。' }] } }
  const html = await VueSSR.renderToString(Vue.createSSRApp(component('ReviewPanel'), { review, token: 'session', reviews: [] }))
  assert.ok(html.includes('默认值风险 &lt;script&gt;'))
  assert.ok(html.includes('使用 None 并在函数内初始化。'))
  assert.ok(html.includes('已确认'))
  assert.ok(html.includes('/api/reviews/saved/download?format=json&amp;token=session'))
  assert.ok(html.includes('main.py:2'))
  assert.ok(!html.includes('<script>'))
})

test('unsaved local findings do not offer disposition or downloads before a review is persisted', async () => {
  const html = await VueSSR.renderToString(Vue.createSSRApp(component('ReviewPanel'), { token: 'session', findings: [] }))
  assert.ok(html.includes('本地复查并保存'))
  assert.ok(!html.includes('下载审查 JSON'))
  assert.ok(html.includes('本次检查未发现问题。'))
})

test('a saved cross-file finding shows the second location, trigger and human note', async () => {
  const finding = { title: '未处理空值', path: 'entry.py', start_line: 2, end_line: 2,
    condition: '库存不足时', judgment_note: '核对了返回分支', related_evidence: {
      path: 'stock.py', start_line: 8, end_line: 8, evidence: 'return None'
    } }
  const review = { id: 'saved', report: { findings: [finding] } }
  const html = await VueSSR.renderToString(Vue.createSSRApp(component('ReviewPanel'), { review, token: 'session' }))
  for (const text of ['entry.py:2', 'stock.py:8', 'return None', '库存不足时', '核对了返回分支']) assert.ok(html.includes(text))
})

test('Ruff findings are labeled as local rules instead of model output', async () => {
  const findings = [{ source: 'ruff', title: 'Unused import', severity: 'low', path: 'main.py', start_line: 1, end_line: 1, recommendation: 'Remove unused import' }]
  const html = await VueSSR.renderToString(Vue.createSSRApp(component('ReviewPanel'), { token: 'session', findings }))
  assert.ok(html.includes('Ruff 本地规则'))
  assert.ok(!html.includes('>模型建议<'))
  const ai = await VueSSR.renderToString(Vue.createSSRApp(component('ReviewPanel'), { token: 'session', findings: [{ ...findings[0], source: 'llm' }] }))
  assert.ok(ai.includes('>模型建议<'))
})

test('history exposes saved result and queued cancellation but never promises cancellation of a running request', async () => {
  const jobs = [{ id: 'done', kind: 'review', status: 'succeeded', result: { review_id: 'report' } }, { id: 'waiting', status: 'queued' }, { id: 'paid', status: 'running', request_status: 'submitted' }]
  const html = await VueSSR.renderToString(Vue.createSSRApp(component('JobHistory'), { jobs }))
  assert.equal((html.match(/取消排队/g) || []).length, 1)
  assert.ok(html.includes('打开任务结果'))
  assert.equal((html.match(/跟踪进度/g) || []).length, 2)
})

test('bundled manual download tokens never attach to external or unrelated URLs', () => {
  assert.equal(v3.manualBundleUrl('/api/manuals/id/bundle', 'a&b'), '/api/manuals/id/bundle?token=a%26b')
  assert.equal(v3.manualBundleUrl('https://example.com/api/manuals/id/bundle', 'secret'), '')
  assert.equal(v3.manualBundleUrl('/api/manuals/id/bundle?next=https://example.com', 'secret'), '')
  assert.equal(v3.manualPartUrl('/api/manuals/id/parts/part-id', 'a&b'), '/api/manuals/id/parts/part-id?token=a%26b')
  assert.equal(v3.manualPartUrl('//example.com/api/manuals/id/parts/part-id', 'secret'), '')
  assert.equal(v3.reviewDownloadUrl('a/b', 'json', 'x y'), '/api/reviews/a%2Fb/download?format=json&token=x%20y')
})
