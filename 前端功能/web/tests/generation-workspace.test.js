import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { parse, compileScript } from '@vue/compiler-sfc'
import * as Vue from 'vue'
import * as utils from '../src/utils.js'
import * as v3 from '../src/v3-utils.js'

async function workspace() {
  const { descriptor } = parse(fs.readFileSync(new URL('../src/App.vue', import.meta.url), 'utf8'))
  let source = compileScript(descriptor, { id: 'generation-workspace' }).content
  source = source.replace(/import\s*\{([^}]+)\}\s*from\s*['"]([^'"]+)['"]/g, (_, bindings, module) => {
    const target = { vue: 'Vue', './utils.js': 'utils', './v3-utils.js': 'v3' }[module]
    assert.ok(target, module)
    return `const {${bindings.replace(/\s+as\s+/g, ':')}} = ${target}`
  }).replace(/import (\w+) from ['"]\.\/components\/[^'"]+['"]/g, 'const $1 = {}').replace('export default', 'return')
  const files = { 'a.py': 'value = 1\n', 'b.py': 'other = 1\n', 'c.py': 'third = 1\n' }, calls = []
  let version = 'r1'
  const project = () => ({ id: 'p1', latest_revision_id: version, name: 'Fixture' })
  const revision = () => ({ project_id: 'p1', revision_id: version, sources: Object.entries(files).map(([path, content]) => ({ path, content })), findings: [], program: {} })
  const fetch = async (url, options) => {
    const body = options?.body ? JSON.parse(options.body) : null
    calls.push({ url, body })
    let data = {}
    if (url === '/api/projects') data = { projects: [project()] }
    else if (url.startsWith('/api/revisions/')) data = revision()
    else if (url.startsWith('/api/projects/')) data = { revisions: [] }
    else if (url.startsWith('/api/manuals')) data = { manuals: [] }
    else if (url.startsWith('/api/reviews')) data = { reviews: [] }
    else if (url === '/api/editor/open') data = { revision_id: version, path: body.path, content: files[body.path], expected_sha256: `${body.path}-${version}`, disk_sha256: null, save_target: 'workspace' }
    return { ok: true, json: async () => data }
  }
  const component = new Function('Vue', 'utils', 'v3', 'fetch', source)({ ...Vue, onMounted() {}, onUnmounted() {} }, utils, v3, fetch)
  const scope = Vue.effectScope(), state = scope.run(() => component.setup({}, { expose() {} }))
  state.projects.value = [project()]; state.revision.value = revision(); state.sourcePath.value = 'a.py'
  await Vue.nextTick(); await new Promise(resolve => setImmediate(resolve))
  return { state, files, calls, committed() { version = 'r2' }, stop: () => scope.stop() }
}

test('workspace generation includes every dirty file in the current project and never saves before opening', async () => {
  const f = await workspace()
  try {
    await f.state.ensureEditorDraft('p1', 'r1', 'b.py')
    f.state.editorDrafts.value['p1:a.py'].content += '## 增加筛选 ##\n'
    f.state.editorDrafts.value['p1:b.py'].content += '##\n# 更新调用方\n##\n'
    f.state.editorDrafts.value['p2:x.py'] = { project_id: 'p2', path: 'x.py', original: 'old', content: 'other project draft' }
    f.state.openGeneration()
    assert.equal(f.state.generationOpen.value, true)
    const context = f.state.generationContext.value
    assert.equal(context.revision_id, 'r1')
    assert.equal(context.active_path, 'a.py')
    assert.deepEqual(context.drafts.map(draft => draft.path).sort(), ['a.py', 'b.py'])
    assert.equal(f.calls.some(call => call.url === '/api/editor/save'), false)
  } finally { f.stop() }
})

test('execution entry captures all current-project drafts and latest revision without saving or starting code', async () => {
  const f = await workspace()
  try {
    await f.state.ensureEditorDraft('p1', 'r1', 'b.py')
    f.state.editorDrafts.value['p1:a.py'].content += '# dirty a\n'
    f.state.editorDrafts.value['p1:b.py'].content += '# dirty b\n'
    f.state.editorDrafts.value['p2:x.py'] = { project_id: 'p2', path: 'x.py', original: 'old', content: 'other project' }
    const count = f.calls.length
    f.state.openExecution()
    assert.equal(f.state.runOpen.value, true)
    assert.deepEqual(f.state.executionContext.value.files, ['a.py', 'b.py', 'c.py'])
    assert.equal(f.state.executionContext.value.project_id, 'p1')
    assert.equal(f.state.executionContext.value.revision_id, 'r1')
    assert.equal(f.state.executionContext.value.latest_revision_id, 'r1')
    assert.deepEqual(f.state.executionContext.value.drafts.map(draft => draft.path).sort(), ['a.py', 'b.py'])
    assert.equal(f.calls.length, count)
    f.state.projects.value[0].latest_revision_id = 'r2'
    assert.equal(f.state.executionContext.value.latest_revision_id, 'r2')
    assert.equal(f.state.executionContext.value.revision_id, 'r1')
  } finally { f.stop() }
})

test('guided generation restores run settings only after a successful revision switch and never executes', async () => {
  const f = await workspace()
  try {
    const settings = { entryPath: 'b.py', argsText: '--filter', stdinText: 'local only' }
    f.state.openExecution()
    f.state.openGeneration(true, settings)
    assert.equal(f.state.runOpen.value, false)
    assert.equal(f.state.continueToRun.value, true)
    const snapshot = JSON.parse(JSON.stringify(f.state.generationContext.value))
    assert.doesNotMatch(JSON.stringify(snapshot), /local only|--filter/)
    f.committed()
    await f.state.generationApplied({ result: { project_id: 'p1', revision_id: 'r2', changed_paths: ['a.py'] }, snapshot })
    assert.equal(f.state.revision.value.revision_id, 'r2')
    assert.deepEqual(f.state.executionContext.value.runSettings, settings)
    assert.equal(f.state.runOpen.value, true)
    assert.equal(f.state.continueToRun.value, false)
    assert.equal(f.calls.some(call => call.url === '/api/execution/start'), false)
    f.state.openGeneration(true, settings)
    f.state.closeGeneration()
    f.state.openGeneration()
    assert.equal(f.state.continueToRun.value, false)
    assert.equal(f.state.runSettings.value, null)
  } finally { f.stop() }
})

test('continuation targets the current draft only after confirmation, without opening a model or saving', async () => {
  const f = await workspace()
  try {
    const s = f.state, edits = []
    s.editorRef.value = { insertIntent: (...args) => edits.push(args), focus() {} }
    s.currentDraft.value.content = 'manual = True'
    s.memoryOpen.value = true
    const count = f.calls.length
    s.continueRequirement({ path: 'a.py', revisionId: 'old', reference: '原文' })
    s.continueRequirement({ path: 'b.py', revisionId: 'r1', reference: '原文' })
    assert.equal(s.intentTarget.value, null)
    s.continueRequirement({ path: 'a.py', revisionId: 'r1', reference: '原文' })
    assert.equal(s.memoryOpen.value, false)
    assert.equal(s.intentTarget.value.path, 'a.py')
    assert.equal(s.intentTarget.value.reference, '原文')
    assert.equal(s.currentDraft.value.content, 'manual = True')
    assert.deepEqual(edits, [])
    await s.submitIntent('## 继续修改 ##')
    assert.deepEqual(edits, [['## 继续修改 ##', true]])
    assert.equal(f.calls.length, count)
  } finally { f.stop() }
})

test('an old applied event cannot send another revision to the run panel', async () => {
  const f = await workspace()
  try {
    f.state.openGeneration(true)
    const count = f.calls.length
    await f.state.generationApplied({ result: { project_id: 'other', revision_id: 'r2' }, snapshot: { revision_id: 'old' } })
    assert.equal(f.state.runOpen.value, false)
    assert.equal(f.state.revision.value.revision_id, 'r1')
    assert.equal(f.calls.length, count)
  } finally { f.stop() }
})

test('saved diagnostics follow the selected file, hide on edits, and offer a local repair only after confirmation', async () => {
  const f = await workspace()
  try {
    const s = f.state
    const a = { tool: 'ty', code: 'T1', message: '类型错误', path: 'a.py', line: 1 }
    const b = { tool: 'Ruff', code: 'F1', message: '变量未定义', path: 'b.py', line: 1, suggestion: '请补充定义' }
    s.revision.value = { ...s.revision.value, program: { generation: { checks: { new: [a], existing: [b], resolved: [a] } } } }
    await Vue.nextTick()
    assert.deepEqual(s.fileDiagnostics.value, [a])
    assert.equal(s.generationDiagnostics.value.length, 2)
    s.locateDiagnostic(b)
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(s.sourcePath.value, 'b.py')
    assert.equal(s.activeDiagnostic.value, b)
    assert.deepEqual(s.fileDiagnostics.value, [b])
    assert.equal(s.sourceLine.value, 1)
    s.draftDiagnosticRepair()
    assert.equal(s.intentTarget.value.kind, 'diagnostic')
    assert.match(s.intentTarget.value.description, /Ruff F1.*\n变量未定义\n请补充定义/)
    assert.equal(s.currentDirty.value, false)
    s.intentTarget.value = null
    s.editorDrafts.value['p1:a.py'].content += '# edited'
    assert.equal(s.fileDiagnostics.value, undefined)
    assert.equal(s.activeDiagnostic.value, undefined)
    s.draftDiagnosticRepair()
    assert.equal(s.intentTarget.value, null)
    s.editorDrafts.value['p1:a.py'].content = f.files['a.py']
    s.revision.value = { ...s.revision.value, revision_id: 'r0' }
    assert.equal(s.activeDiagnostic.value, undefined)
    assert.equal(f.calls.some(call => /\/api\/(?:editor\/save|generation|execution)/.test(call.url)), false)
  } finally { f.stop() }
})

test('repair handoff waits for review and inserts only into its original entry file', async () => {
  const f = await workspace()
  try {
    const inserted = []
    f.state.editorRef.value = { insertIntent: (...args) => inserted.push(args), focus() {}, goToLine() {} }
    f.state.openExecution()
    await f.state.writeRepair({ path: 'b.py', description: '运行失败，请修复。' })
    assert.equal(f.state.runOpen.value, false)
    assert.equal(f.state.intentTarget.value.path, 'b.py')
    assert.equal(f.state.intentTarget.value.kind, 'repair')
    assert.deepEqual(inserted, [])
    await f.state.submitIntent('## 修复输入 ##')
    assert.deepEqual(inserted, [['## 修复输入 ##', true]])
    assert.equal(f.calls.some(call => /\/api\/(?:editor\/save|generation|execution)/.test(call.url)), false)
  } finally { f.stop() }
})

test('successful apply clears only matching committed drafts and preserves later edits and other projects', async () => {
  const f = await workspace()
  try {
    for (const path of ['b.py', 'c.py']) await f.state.ensureEditorDraft('p1', 'r1', path)
    for (const path of ['a.py', 'b.py', 'c.py']) f.state.editorDrafts.value[`p1:${path}`].content += '## 生成该函数 ##\n'
    f.state.editorDrafts.value['p2:x.py'] = { project_id: 'p2', path: 'x.py', original: 'old', content: 'other project draft' }
    const captured = JSON.parse(JSON.stringify(f.state.generationContext.value))
    f.state.editorDrafts.value['p1:c.py'].content += '# typed later\n'
    f.files['a.py'] = 'value = 42\n'
    f.files['b.py'] = 'other = 42\n'
    f.files['c.py'] = 'third = 42\n'
    f.committed()
    await f.state.generationApplied({ result: { project_id: 'p1', revision_id: 'r2', changed_paths: ['a.py', 'b.py', 'c.py'] }, snapshot: captured })
    assert.equal(f.state.revision.value.revision_id, 'r2')
    assert.equal(f.state.editorDrafts.value['p1:a.py'].content, 'value = 42\n')
    assert.equal(f.state.isDirty(f.state.editorDrafts.value['p1:a.py']), false)
    assert.equal(f.state.editorDrafts.value['p1:b.py'], undefined)
    assert.match(f.state.editorDrafts.value['p1:c.py'].content, /typed later/)
    assert.equal(f.state.editorDrafts.value['p2:x.py'].content, 'other project draft')
    assert.equal(f.state.editorSaving.value, false)
    assert.equal(f.state.generationOpen.value, false)
  } finally { f.stop() }
})

test('applying generation refreshes the file tree and opens a newly created data module', async () => {
  const f = await workspace()
  try {
    f.state.editorDrafts.value['p1:a.py'].content += '## 把商品数据放进 items.py ##\n'
    const captured = JSON.parse(JSON.stringify(f.state.generationContext.value))
    f.files['a.py'] = 'from items import items\n'
    f.files['items.py'] = 'items = [{"name": "茶", "price": 20}]\n'
    f.committed()
    await f.state.generationApplied({ result: { project_id: 'p1', revision_id: 'r2', changed_paths: ['a.py', 'items.py'] }, snapshot: captured })
    assert.equal(f.state.revision.value.revision_id, 'r2')
    assert.equal(f.state.revision.value.sources.find(file => file.path === 'items.py').content, f.files['items.py'])
    await f.state.ensureEditorDraft('p1', 'r2', 'items.py')
    assert.equal(f.state.editorDrafts.value['p1:items.py'].content, f.files['items.py'])
    assert.equal(f.state.isDirty(f.state.editorDrafts.value['p1:items.py']), false)
    assert.equal(f.state.generationOpen.value, false)
  } finally { f.stop() }
})
