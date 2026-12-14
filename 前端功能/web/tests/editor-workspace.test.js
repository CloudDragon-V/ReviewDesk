import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { parse, compileScript } from '@vue/compiler-sfc'
import * as Vue from 'vue'
import * as utils from '../src/utils.js'
import * as v3 from '../src/v3-utils.js'

// Run the App's actual editing handlers against a small versioned API fixture.
function workspace({ saveFailure = false, deleteFailure = false, content = 'value = 1\r\n', version = 1, respond } = {}) {
  const { descriptor } = parse(fs.readFileSync(new URL('../src/App.vue', import.meta.url), 'utf8'))
  let source = compileScript(descriptor, { id: 'editor-workspace' }).content
  source = source.replace(/import\s*\{([^}]+)\}\s*from\s*['"]([^'"]+)['"]/g, (_, bindings, module) => {
    const target = { vue: 'Vue', './utils.js': 'utils', './v3-utils.js': 'v3' }[module]
    assert.ok(target, module)
    return `const {${bindings.replace(/\s+as\s+/g, ':')}} = ${target}`
  }).replace(/import (\w+) from ['"]\.\/components\/[^'"]+['"]/g, 'const $1 = {}').replace('export default', 'return')
  const calls = [], files = { 'a.py': content, 'b.py': 'other = 1\n' }
  let result = {}
  const revision = () => ({ revision_id: `r${version}`, project_id: 'p1', project_name: 'Fixture', sources: Object.keys(files).map(path => ({ path, content: '[REDACTED SNAPSHOT]' })), findings: [], program: {} })
  const project = () => ({ id: 'p1', latest_revision_id: `r${version}`, name: 'Fixture' })
  const fetch = async (url, options) => {
    const body = options.body ? JSON.parse(options.body) : null
    calls.push({ url, body })
    if (respond) {
      const response = await respond(url, body)
      if (response !== undefined) return { ok: true, json: async () => response }
    }
    let data = {}, ok = true
    if (url === '/api/editor/open') data = { revision_id: body.revision_id, path: body.path, content: files[body.path], expected_sha256: `hash-${body.path}-${body.revision_id}`, disk_sha256: `disk-${body.path}`, save_target: 'file' }
    else if (url === '/api/editor/save') {
      assert.equal(body.revision_id, `r${version}`, 'saves must target the latest revision')
      assert.equal(body.expected_sha256, `hash-${body.path}-r${version}`)
      if (saveFailure) { ok = false; data = { detail: '磁盘文件已被修改' } }
      else { files[body.path] = body.content; version++; result = { revision_id: `r${version}`, project_id: 'p1', path: body.path }; data = { job_id: 'save' } }
    } else if (/^\/api\/revisions\/r\d+\/files\/delete$/.test(url)) {
      assert.equal(url, `/api/revisions/r${version}/files/delete`)
      assert.ok(body.path in files)
      if (deleteFailure) { ok = false; data = { detail: '文件已在磁盘上修改' } }
      else {
        delete files[body.path]; version++
        result = { revision_id: `r${version}`, project_id: 'p1', path: body.path, removed_paths: [body.path], save_target: 'workspace' }
        data = { job_id: 'delete' }
      }
    } else if (/^\/api\/revisions\/r\d+\/files$/.test(url)) {
      assert.equal(url, `/api/revisions/r${version}/files`)
      if (body.files.some(file => file.path in files)) { ok = false; data = { detail: '项目中已有同名文件' } }
      else {
        const paths = body.files.map(file => file.path)
        for (const file of body.files) files[file.path] = Buffer.from(file.content_base64, 'base64').toString()
        version++
        result = { revision_id: `r${version}`, project_id: 'p1', path: paths[0], added_paths: paths }
        data = { job_id: 'append' }
      }
    } else if (url === '/api/import') {
      files[body.files[0].path] = body.files[0].content; version++; result = { revision_id: `r${version}`, project_id: 'p1' }; data = { job_id: 'import' }
    } else if (url === '/api/review') {
      result = { review_id: 'report', revision_id: body.revision_id }
      data = { job_id: 'review' }
    } else if (url === '/api/reviews/report') data = { id: 'report', revision_id: result.revision_id, report: { findings: [] } }
    else if (url === '/api/projects/p1/refresh') {
      result = { project_id: 'p1', revision_id: `r${version}` }
      data = { job_id: 'refresh' }
    } else if (url.startsWith('/api/jobs/')) data = { status: 'done', result }
    else if (url === '/api/projects') data = { projects: [project()] }
    else if (url.startsWith('/api/revisions/')) data = { ...revision(), revision_id: url.split('/').at(-1) }
    else if (url.startsWith('/api/projects/')) data = { revisions: [] }
    else if (url.startsWith('/api/manuals?')) data = { manuals: [] }
    else if (url.startsWith('/api/reviews?')) data = { reviews: [] }
    else if (url === '/api/review/preview') data = { preview_id: 'new-preview', model: body.model }
    else if (url === '/api/editor/format') { ok = false; data = { detail: 'Python 语法错误' } }
    return { ok, status: ok ? 200 : 400, json: async () => data }
  }
  const component = new Function('Vue', 'utils', 'v3', 'fetch', source)({ ...Vue, onMounted() {}, onUnmounted() {} }, utils, v3, fetch)
  const scope = Vue.effectScope(), state = scope.run(() => component.setup({}, { expose() {} }))
  state.bootstrap.value = { has_key: true, review_models: [{ id: 'deepseek-flash', name: 'DeepSeek Flash', provider: 'deepseek' }] }
  state.revision.value = revision(); state.projects.value = [project()]
  return { state, calls, files, stop: () => scope.stop() }
}

test('a Chinese starter creates a separate main.py project without changing an existing scratch draft', async () => {
  const { state, calls, stop } = workspace()
  try {
    state.openScratch()
    state.updateScratch('private = 1\n')
    state.page.value = 'workspace'; state.revision.value = null
    await Vue.nextTick()
    state.openIntent('new')
    await state.submitIntent('## 输出平均数 ##')
    const request = calls.find(call => call.url === '/api/import').body
    assert.equal(request.new_project, true)
    assert.deepEqual(request.files, [{ path: 'main.py', content: '## 输出平均数 ##\n' }])
    assert.equal(state.scratch.value.content, 'private = 1\n')
    assert.equal(state.scratchDirty.value, true)
    assert.equal(state.sourcePath.value, 'main.py')
    assert.equal(state.generationOpen.value, true)
    assert.equal(state.continueToRun.value, true)
    assert.equal(calls.some(call => /\/api\/(?:generation\/generate|execution\/start)/.test(call.url)), false)
  } finally { stop() }
})

test('call graph exploration keeps the diagram wide until explicitly locating code', () => {
  const { state, stop } = workspace()
  try {
    state.sourcePath.value = 'a.py'
    state.selectView('calls')
    assert.equal(state.rightPaneOpen.value, false)
    state.focusCallSymbol({ id: 'b.py:worker' })
    assert.equal(state.selectedId.value, 'b.py:worker')
    assert.equal(state.sourcePath.value, 'a.py')
    assert.equal(state.rightPaneOpen.value, false)
    state.locate('b.py', 7)
    assert.equal(state.sourcePath.value, 'b.py')
    assert.equal(state.sourceLine.value, 7)
    assert.equal(state.rightPaneOpen.value, true)
  } finally { stop() }
})

test('explicit repeated locations navigate again but do not apply saved line numbers to dirty drafts', async () => {
  const { state, stop } = workspace()
  const locations = []
  try {
    await state.ensureEditorDraft('p1', 'r1', 'a.py')
    state.sourcePath.value = 'a.py'
    state.editorRef.value = { goToLine: (...args) => locations.push(args) }
    state.updateEditor('# inserted\nvalue = 1\n')
    state.locate('a.py', 1)
    await Vue.nextTick()
    assert.deepEqual(locations, [])
    state.updateEditor('value = 1\n')
    state.locate('a.py', 1)
    await Vue.nextTick()
    state.locate('a.py', 1)
    await Vue.nextTick()
    assert.deepEqual(locations, [[1, 1], [1, 1]])
  } finally { stop() }
})

test('opens raw text, normalizes CRLF and keeps independent drafts while changing files', async () => {
  const { state, stop } = workspace()
  try {
    await state.ensureEditorDraft('p1', 'r1', 'a.py')
    state.sourcePath.value = 'a.py'
    assert.equal(state.currentDraft.value.content, 'value = 1\n')
    assert.equal(state.currentDirty.value, false)
    state.preview.value = { preview_id: 'old' }
    state.updateEditor('value = 2\n')
    assert.equal(state.preview.value, null)
    await state.ensureEditorDraft('p1', 'r1', 'b.py')
    state.openSourceFile('b.py'); state.updateEditor('other = 2\n')
    state.openSourceFile('a.py')
    assert.equal(state.currentDraft.value.content, 'value = 2\n')
    assert.equal(state.editorDrafts.value['p1:b.py'].content, 'other = 2\n')
    assert.equal(state.hasProjectDrafts.value, true)
  } finally { stop() }
})

test('chat follows the visible draft or historical snapshot and keeps file sessions across saves', async () => {
  const { state, calls, stop } = workspace()
  try {
    state.openSourceFile('a.py')
    await Vue.nextTick()
    await new Promise(resolve => setImmediate(resolve))
    state.updateEditor('value = 42\n')
    state.selectEditorSide('chat')
    const active = { ...state.chatContext.value }
    assert.equal(active.path, 'a.py')
    assert.equal(active.content, 'value = 42\n')
    assert.equal(active.dirty, true)
    state.toggleRightPane()
    assert.equal(state.rightPaneOpen.value, false)
    state.selectEditorSide('chat')
    assert.equal(state.rightPane.value, 'AI 对话')
    assert.equal(calls.some(call => call.url === '/api/editor/save' || call.url === '/api/chat'), false)
    await state.saveCurrentEditor()
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(state.chatContext.value.key, active.key)
    assert.equal(state.chatContext.value.dirty, false)
    state.openSourceFile('b.py')
    await new Promise(resolve => setImmediate(resolve))
    assert.notEqual(state.chatContext.value.key, active.key)
    assert.equal(state.chatContext.value.content, 'other = 1\n')
    state.revision.value = { ...state.revision.value, revision_id: 'r1' }
    state.openSourceFile('a.py')
    assert.equal(state.chatContext.value.content, '[REDACTED SNAPSHOT]')
    assert.notEqual(state.chatContext.value.key, active.key)
    state.closeCleanFile('a.py')
    state.openSourceFile('')
    assert.equal(state.chatContext.value, null)
  } finally { stop() }
})

test('scratch chat retains the draft on a settings visit and chooses its model independently of review', () => {
  const { state, stop } = workspace()
  try {
    state.openScratch()
    state.scratch.value.path = 'new.py'
    state.updateScratch('example = 17')
    state.toggleRightPane()
    assert.equal(state.rightPaneId.value, 'scratch-chat')
    assert.equal(state.rightPaneOpen.value, true)
    assert.equal(state.chatContext.value.content, 'example = 17')
    assert.equal(state.chatContext.value.path, 'new.py')
    const key = state.chatContext.value.key
    state.selectedChatModel.value = 'gpt-6.2-sol'
    assert.equal(state.chatProps.value.model, 'gpt-6.2-sol')
    assert.equal(state.reviewModel.value, 'deepseek-flash')
    assert.equal(state.chatProps.value.hasKey, false)
    state.configureKey(state.chatProvider.value, '')
    assert.equal(state.keyProvider.value, 'openai')
    assert.equal(state.settingsReturnPage.value, 'scratch')
    state.page.value = state.settingsReturnPage.value
    assert.equal(state.chatContext.value.key, key)
    assert.equal(state.chatContext.value.content, 'example = 17')
    state.toggleRightPane()
    assert.equal(state.rightPaneOpen.value, false)
  } finally { stop() }
})

test('workspace sides fold independently while the draft and saved layout survive view switches', async () => {
  const { state, stop } = workspace()
  try {
    await state.ensureEditorDraft('p1', 'r1', 'a.py')
    state.openSourceFile('a.py'); state.updateEditor('unsaved = True\n')
    state.toggleRightPane()
    assert.equal(state.explorerVisible.value, true)
    assert.equal(state.layoutSnapshot().details, false)
    state.toggleExplorer()
    state.selectView('knowledge')
    assert.equal(state.rightPane.value, '参考源码')
    assert.equal(state.rightPaneOpen.value, false)
    const saved = state.layoutSnapshot()
    state.locate('a.py', 1)
    assert.equal(state.rightPaneOpen.value, true)
    state.selectView('review'); state.applyLayout(saved)
    assert.equal(state.explorerVisible.value, false)
    assert.equal(state.rightPaneOpen.value, false)
    state.toggleRightPane()
    assert.equal(state.rightPane.value, '审查与建议')
    assert.equal(state.rightPaneOpen.value, true)
    assert.equal(state.explorerVisible.value, false)
    assert.equal(state.currentDraft.value.content, 'unsaved = True\n')
  } finally { stop() }
})

test('AI preview saves every edited tab and rebases the second save to the new revision', async () => {
  const { state, calls, files, stop } = workspace()
  try {
    await state.ensureEditorDraft('p1', 'r1', 'a.py'); state.sourcePath.value = 'a.py'; state.updateEditor('value = 2\n')
    await state.ensureEditorDraft('p1', 'r1', 'b.py'); state.sourcePath.value = 'b.py'; state.updateEditor('other = 2\n')
    state.sourcePath.value = 'a.py'
    state.specificationId.value = 'project-requirement'
    await state.previewReview()
    assert.equal(state.error.value, '')
    const saves = calls.filter(call => call.url === '/api/editor/save')
    assert.deepEqual(saves.map(call => call.body.revision_id), ['r1', 'r2'])
    assert.deepEqual(saves.map(call => call.body.path), ['a.py', 'b.py'])
    assert.equal(files['a.py'], 'value = 2\n'); assert.equal(files['b.py'], 'other = 2\n')
    assert.equal(calls.find(call => call.url === '/api/review/preview').body.revision_id, 'r3')
    assert.equal(calls.find(call => call.url === '/api/review/preview').body.specification_id, 'project-requirement')
    assert.equal(state.sourcePath.value, 'a.py')
    assert.equal(state.hasProjectDrafts.value, false)
    assert.equal(state.review.value, null)
    assert.equal(state.preview.value.preview_id, 'new-preview')
  } finally { stop() }
})

test('failed saves keep the edited draft and never preview the older code', async () => {
  const { state, calls, stop } = workspace({ saveFailure: true })
  try {
    await state.ensureEditorDraft('p1', 'r1', 'a.py'); state.sourcePath.value = 'a.py'; state.updateEditor('value = 2\n')
    await state.previewReview()
    assert.match(state.error.value, /磁盘文件/)
    assert.equal(state.currentDraft.value.content, 'value = 2\n')
    assert.equal(state.currentDirty.value, true)
    assert.equal(calls.some(call => call.url === '/api/review/preview'), false)
  } finally { stop() }
})

test('concurrent opens share one request and a save stays on the selected file with fresh hashes', async () => {
  const { state, calls, stop } = workspace()
  try {
    await Promise.all([state.ensureEditorDraft('p1', 'r1', 'b.py'), state.ensureEditorDraft('p1', 'r1', 'b.py')])
    state.openSourceFile('b.py')
    state.updateEditor('other = 2\n')
    assert.equal(await state.saveCurrentEditor(), true)
    assert.deepEqual(calls.filter(c => c.url === '/api/editor/open').map(c => c.body), [
      { revision_id: 'r1', path: 'b.py' }, { revision_id: 'r2', path: 'b.py' },
    ])
    assert.equal(state.sourcePath.value, 'b.py')
    assert.equal(state.currentDraft.value.expected_sha256, 'hash-b.py-r2')
    state.updateEditor('other = 3\n')
    assert.equal(await state.saveCurrentEditor(), true)
    assert.equal(state.currentDraft.value.expected_sha256, 'hash-b.py-r3')
  } finally { stop() }
})

test('a failed draft read can retry and an older response cannot replace the next revision', async () => {
  let attempts = 0, release
  const gate = new Promise(resolve => { release = resolve })
  const { state, stop } = workspace({ respond: async (url, body) => {
    if (url !== '/api/editor/open') return
    if (++attempts === 1) throw new Error('stale file')
    if (body.revision_id === 'r1') await gate
  } })
  try {
    await assert.rejects(state.ensureEditorDraft('p1', 'r1', 'b.py'), /stale file/)
    const previous = state.ensureEditorDraft('p1', 'r1', 'b.py')
    await state.ensureEditorDraft('p1', 'r2', 'b.py')
    release()
    await previous
    assert.equal(state.editorDrafts.value['p1:b.py'].revision_id, 'r2')
    assert.equal(attempts, 3)
  } finally { release(); stop() }
})

test('large snapshots use indexed relationships and bounded pages with full-result filtering', async () => {
  const { state, stop } = workspace()
  try {
    const symbols = Array.from({ length: 510 }, (_, i) => ({
      name: 'Worker' + i, id: 's' + i, path: i % 2 ? 'a.py' : 'b.py', kind: 'function',
      variables: [{ name: 'fee' + i, events: [{ expression: String(i) }] }],
    }))
    const calls = symbols.slice(1).map(symbol => ({ source: symbol.id, target: 's0', resolved: true }))
    state.revision.value = { ...state.revision.value, program: { symbols, calls } }
    state.tab.value = 'symbols'
    assert.equal(Vue.isProxy(state.revision.value.program.symbols), false)
    assert.equal(state.visibleSymbols.value.length, 100)
    state.selectedId.value = 's0'
    assert.equal(state.callers.value.length, 509)
    assert.deepEqual(state.selectedCalls.value, [])
    state.selectSymbol(symbols.at(-1))
    await Vue.nextTick()
    assert.equal(state.visibleSymbols.value.at(-1).id, 's509')
    assert.equal(state.selectedCalls.value[0].target, 's0')
    state.symbolQuery.value = 'WORKER501'
    await Vue.nextTick()
    assert.deepEqual(state.visibleSymbols.value.map(s => s.id), ['s501'])
    state.tab.value = 'variables'
    assert.equal(state.visibleVariables.value.length, 20)
    state.variablePage.value = 2
    assert.equal(state.visibleVariables.value[0].name, 'fee20')
    state.variableScope.value = 's509'
    await Vue.nextTick()
    assert.equal(state.visibleVariables.value[0].name, 'fee509')
    state.variableScope.value = ''
    state.variableQuery.value = 'FEE401'
    assert.equal(state.visibleVariables.value[0].symbol.id, 's401')
  } finally { stop() }
})

test('historical local, AI and targeted reviews keep the selected revision and preserve latest edits', async () => {
  const { state, calls, stop } = workspace({ version: 2 })
  try {
    await state.ensureEditorDraft('p1', 'r2', 'a.py')
    state.sourcePath.value = 'a.py'
    state.updateEditor('value = 3\n')
    await state.openRevision('r1')
    await state.runReview(false)
    await state.previewReview()
    await state.runReview(true)
    state.query.value = 'value'
    state.searchResults.value = [{ id: 'unit' }]
    state.selectedUnits.value = ['unit']
    await state.useEvidence('review')
    assert.equal(state.error.value, '')
    assert.deepEqual(calls.filter(c => c.url === '/api/editor/save'), [])
    const requests = calls.filter(c => ['/api/review', '/api/review/preview'].includes(c.url))
    assert.deepEqual(requests.map(c => [c.url, c.body.revision_id]), [
      ['/api/review', 'r1'], ['/api/review/preview', 'r1'], ['/api/review', 'r1'], ['/api/review/preview', 'r1'],
    ])
    assert.deepEqual(requests.at(-1).body.evidence_selection.unit_ids, ['unit'])
    assert.equal(state.review.value.revision_id, 'r1')
    assert.equal(state.hasProjectDrafts.value, false)
    assert.equal(state.anyDirty.value, true)
    state.closeSourceFile('a.py')
    assert.equal(state.pendingEditorAction.value, null)
    await state.openRevision('r2')
    assert.equal(state.currentDraft.value.content, 'value = 3\n')
    assert.equal(state.currentDirty.value, true)
  } finally { stop() }
})

function revisionRoutes(id) {
  return {
    [`/api/revisions/${id}`]: { project_id: id, revision_id: id, project_name: id, sources: [{ path: id + '.py' }] },
    [`/api/projects/${id}/revisions`]: { revisions: [{ id }, { id: id + '-old' }] },
    [`/api/manuals?revision_id=${id}`]: { manuals: [{ id }] },
    [`/api/reviews?revision_id=${id}`]: { reviews: [{ id }] },
    [`/api/manuals/${id}`]: { id, revision_id: id },
    [`/api/reviews/${id}`]: { id, revision_id: id, report: { findings: [{ path: id + '.py', start_line: 7 }] } },
  }
}

for (const delayed of ['revisions/A', 'projects/A/revisions', 'manuals/A', 'reviews/A', 'failed request']) {
  test(`opening B discards stale response for A at ${delayed}`, async () => {
    let release, reached
    const gate = new Promise(resolve => { release = resolve })
    const entered = new Promise(resolve => { reached = resolve })
    const routes = { ...revisionRoutes('A'), ...revisionRoutes('B') }
    const { state, stop } = workspace({ respond: async url => {
      if (url === '/api/' + (delayed === 'failed request' ? 'projects/A/revisions' : delayed)) {
        reached()
        await gate
        if (delayed === 'failed request') throw new Error('A failed')
      }
      return routes[url]
    } })
    try {
      const previous = state.openRevision('A')
      await entered
      await state.openRevision('B')
      release()
      await previous
      assert.equal(state.error.value, '')
      assert.equal(state.revision.value.revision_id, 'B')
      assert.equal(state.projectName.value, 'B')
      assert.equal(state.revisions.value[0].id, 'B')
      assert.equal(state.baseRevision.value, 'B-old')
      assert.equal(state.manuals.value[0].id, 'B')
      assert.equal(state.manual.value.id, 'B')
      assert.equal(state.reviews.value[0].id, 'B')
      assert.equal(state.review.value.id, 'B')
      assert.equal(state.sourcePath.value, 'B.py')
      assert.equal(state.sourceLine.value, 7)
    } finally { release(); stop() }
  })
}

test('a local project only refreshes its original directory and can start a separate paste import', async () => {
  const { state, calls, stop } = workspace()
  try {
    const folder = 'D:/example'
    state.revision.value.source_path = folder
    state.projects.value[0].source_path = folder
    state.openImport(true)
    assert.equal(state.importMode.value, 'folder')
    assert.equal(state.folderPath.value, folder)
    for (const mode of ['upload', 'paste', 'git', 'folder']) {
      state.importMode.value = mode
      state.folderPath.value = 'D:/another'
      await state.submitImport()
      assert.match(state.error.value, /另建项目/)
    }
    assert.equal(calls.some(c => c.body), false)
    state.openImport(true)
    await state.submitImport()
    assert.equal(calls.filter(c => c.url === '/api/projects/p1/refresh').length, 1)
    assert.equal(state.importOpen.value, false)
    state.openImport(false)
    state.importMode.value = 'paste'
    state.pastedCode.value = 'from_new_project = True'
    await state.submitImport()
    const submission = calls.find(c => c.url === '/api/import').body
    assert.equal(submission.new_project, true)
    assert.equal(submission.project_id, undefined)
  } finally { stop() }
})

test('a delayed history lookup cannot reopen the previous project or replace a new task error', async () => {
  let release
  const gate = new Promise(resolve => { release = resolve })
  const routes = { ...revisionRoutes('A'), ...revisionRoutes('B') }
  const { state, stop } = workspace({ respond: async url => {
    if (url === '/api/manuals/A') await gate
    if (url === '/api/reviews/A') { await gate; throw new Error('stale review') }
    return routes[url]
  } })
  try {
    const history = state.openJobResult({ result: { manual_id: 'A' } })
    const report = state.loadReview('A')
    await state.openRevision('B')
    state.error.value = 'B error'
    release()
    await Promise.all([history, report])
    assert.equal(state.error.value, 'B error')
    assert.equal(state.revision.value.revision_id, 'B')
    assert.equal(state.manual.value.id, 'B')
    assert.equal(state.tab.value, 'code')
  } finally { release(); stop() }
})

test('empty new files can be saved; scratch survives navigation and replacements require a choice', async () => {
  const { state, calls, stop } = workspace()
  try {
    state.openScratch(); state.scratch.value.path = 'blank.py'
    assert.equal(await state.saveScratch(), true)
    assert.deepEqual(calls.find(call => call.url === '/api/import').body.files, [{ path: 'blank.py', content: '' }])
    state.openScratch(); state.updateScratch('draft = 1\n'); state.page.value = 'settings'; state.openScratch()
    assert.equal(state.scratch.value.content, 'draft = 1\n')
    await state.readScratchFile([{ name: 'new.py', size: 4, arrayBuffer: async () => new TextEncoder().encode('x=2\n').buffer }])
    assert.equal(state.scratch.value.content, 'draft = 1\n')
    assert.equal(state.pendingEditorAction.value.kind, 'replace')
    await state.resolveEditorAction()
    assert.equal(state.scratch.value.path, 'new.py')
    assert.equal(state.scratch.value.content, 'x=2\n')
  } finally { stop() }
})

test('new code starts blank after saving while reopening an unsaved draft keeps its content and editor history key', async () => {
  const { state, stop } = workspace()
  try {
    state.openScratch()
    state.scratch.value.path = 'completed.py'; state.updateScratch('saved = True\n')
    assert.equal(await state.saveScratch(), true)
    assert.equal(state.scratchDirty.value, false)
    const savedKey = state.scratchSequence.value
    state.openScratch()
    assert.equal(state.scratch.value.path, 'main.py')
    assert.equal(state.scratch.value.content, '')
    assert.ok(state.scratchSequence.value > savedKey)
    state.scratch.value.path = 'working.py'; state.updateScratch('draft = True\n')
    const draftKey = state.scratchSequence.value
    state.page.value = 'workspace'; state.openScratch()
    assert.equal(state.scratch.value.path, 'working.py')
    assert.equal(state.scratch.value.content, 'draft = True\n')
    assert.equal(state.scratchSequence.value, draftKey)
  } finally { stop() }
})

test('formatting failure preserves edits and historical revisions remain readonly', async () => {
  const { state, stop } = workspace()
  try {
    await state.ensureEditorDraft('p1', 'r1', 'a.py'); state.sourcePath.value = 'a.py'; state.updateEditor('broken (')
    await state.formatEditor()
    assert.equal(state.currentDraft.value.content, 'broken (')
    assert.match(state.error.value, /语法/)
    state.revision.value = { ...state.revision.value, revision_id: 'old' }
    assert.equal(state.editableRevision.value, false)
    state.revision.value = { ...state.revision.value, revision_id: 'r1' }; state.tab.value = 'manual'
    assert.equal(state.editableRevision.value, false)
  } finally { stop() }
})

test('the project plus opens a new empty file and preserves open tabs and unsaved changes', async () => {
  const { state, calls, files, stop } = workspace()
  try {
    state.openSourceFile('a.py')
    await state.ensureEditorDraft('p1', 'r1', 'a.py')
    state.updateEditor('value = 3\n')
    state.openSourceFile('b.py')
    await Vue.nextTick()
    assert.equal(await state.createProjectFile('pricing'), true)
    assert.equal(state.sourcePath.value, 'pricing.py')
    assert.deepEqual(state.openedFiles.value, ['a.py', 'b.py', 'pricing.py'])
    assert.equal(files['pricing.py'], '')
    assert.equal(files['a.py'], 'value = 1\r\n')
    assert.equal(state.editorDrafts.value['p1:a.py'].content, 'value = 3\n')
    assert.equal(calls.some(call => ['/api/import', '/api/editor/save'].includes(call.url)), false)
    assert.equal(await state.createProjectFile('b.py'), false)
    assert.equal(state.sourcePath.value, 'pricing.py')
    assert.match(state.error.value, /同名/)
    state.revision.value = { ...state.revision.value, revision_id: 'old' }
    assert.equal(await state.createProjectFile('historical'), false)
    assert.equal(calls.some(call => call.url === '/api/revisions/old/files'), false)
  } finally { stop() }
})

test('adding multiple selected Python files preserves their original bytes and opens the first', async () => {
  const { state, calls, stop } = workspace()
  try {
    // Windows-936 source with CRLF, followed by a genuinely empty file.
    const bytes = Uint8Array.from([35, 32, 214, 208, 13, 10])
    const selected = [new File([bytes], 'stock.py'), new File([], 'batch.py')]
    assert.equal(await state.attachProjectFiles(selected), true)
    const append = calls.find(call => call.url === '/api/revisions/r1/files')
    assert.deepEqual(append.body.files.map(file => file.path), ['stock.py', 'batch.py'])
    assert.deepEqual(Buffer.from(append.body.files[0].content_base64, 'base64'), Buffer.from(bytes))
    assert.equal(state.sourcePath.value, 'stock.py')
    assert.deepEqual(state.openedFiles.value, ['stock.py', 'batch.py'])
  } finally { stop() }
})

test('closing a tab and cancelling deletion preserve files; deleting a dirty file selects its neighbor', async () => {
  const { state, calls, files, stop } = workspace()
  try {
    state.openSourceFile('a.py'); await state.ensureEditorDraft('p1', 'r1', 'a.py')
    state.updateEditor('keep = 1\n')
    state.openSourceFile('b.py'); await state.ensureEditorDraft('p1', 'r1', 'b.py')
    state.closeSourceFile('b.py')
    assert.ok('b.py' in files)
    state.openSourceFile('b.py'); state.updateEditor('draft = True\n')
    state.requestFileDeletion('b.py')
    assert.equal(state.pendingFileDelete.value.path, 'b.py')
    state.dismissFileDeletion()
    assert.equal(state.currentDraft.value.content, 'draft = True\n')
    assert.equal(calls.filter(call => call.url.endsWith('/files/delete')).length, 0)
    state.requestFileDeletion('b.py')
    assert.equal(await state.deleteProjectFile(), true)
    assert.equal('b.py' in files, false)
    assert.equal(state.editorDrafts.value['p1:b.py'], undefined)
    assert.deepEqual(state.openedFiles.value, ['a.py'])
    assert.equal(state.sourcePath.value, 'a.py')
    assert.equal(state.currentDraft.value.content, 'keep = 1\n')
  } finally { stop() }
})

test('deleting the last file leaves an editable empty project and recreating it starts fresh', async () => {
  const { state, calls, stop } = workspace()
  try {
    state.openSourceFile('a.py')
    const original = await state.ensureEditorDraft('p1', 'r1', 'a.py')
    state.requestFileDeletion('a.py'); await state.deleteProjectFile()
    assert.equal(state.sourcePath.value, 'b.py')
    state.requestFileDeletion('b.py'); await state.deleteProjectFile()
    assert.equal(state.sourcePath.value, '')
    assert.deepEqual(state.openedFiles.value, [])
    assert.deepEqual(state.revision.value.sources, [])
    assert.equal(state.canManageFiles.value, true)
    await state.createProjectFile('a.py')
    const recreated = await state.ensureEditorDraft('p1', 'r4', 'a.py')
    assert.equal(recreated.content, '')
    assert.notEqual(recreated.historyKey, original.historyKey)
    state.revision.value = { ...state.revision.value, revision_id: 'old' }
    state.requestFileDeletion('a.py')
    assert.equal(state.pendingFileDelete.value, null)
    assert.equal(await state.deleteProjectFile(), false)
    assert.equal(calls.filter(call => call.url.endsWith('/files/delete')).length, 2)
  } finally { stop() }
})

test('failed deletion keeps the affected draft and its tab open', async () => {
  const { state, files, stop } = workspace({ deleteFailure: true })
  try {
    state.openSourceFile('a.py'); await state.ensureEditorDraft('p1', 'r1', 'a.py')
    state.updateEditor('edited = True\n')
    state.requestFileDeletion('a.py')
    assert.equal(await state.deleteProjectFile(), false)
    assert.ok('a.py' in files)
    assert.equal(state.currentDraft.value.content, 'edited = True\n')
    assert.equal(state.sourcePath.value, 'a.py')
    assert.match(state.error.value, /磁盘/)
  } finally { stop() }
})
