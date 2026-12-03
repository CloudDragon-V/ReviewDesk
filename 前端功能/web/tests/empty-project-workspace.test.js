import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { parse, compileScript } from '@vue/compiler-sfc'
import * as Vue from 'vue'
import * as utils from '../src/utils.js'
import * as v3 from '../src/v3-utils.js'

function workspace({ failure = false, createGate = Promise.resolve() } = {}) {
  const { descriptor } = parse(fs.readFileSync(new URL('../src/App.vue', import.meta.url), 'utf8'))
  let code = compileScript(descriptor, { id: 'empty-project-workspace' }).content
  code = code.replace(/import\s*\{([^}]+)\}\s*from\s*['"]([^'"]+)['"]/g, (_, bindings, module) => {
    const target = { vue: 'Vue', './utils.js': 'utils', './v3-utils.js': 'v3' }[module]
    assert.ok(target, module)
    return `const {${bindings.replace(/\s+as\s+/g, ':')}} = ${target}`
  }).replace(/import (\w+) from ['"]\.\/components\/[^'"]+['"]/g, 'const $1 = {}').replace('export default', 'return')
  const calls = []
  const oldRevision = { revision_id: 'old-r', project_id: 'old', sources: [], program: {}, findings: [] }
  const createdRevision = { revision_id: 'new-r', project_id: 'new', project_name: '空白项目', sources: [], program: { files: [], symbols: [], calls: [] }, findings: [] }
  const fetch = async (url, options = {}) => {
    const body = options.body ? JSON.parse(options.body) : undefined
    calls.push({ url, method: options.method, body })
    let data = {}, ok = true
    if (url === '/api/projects' && options.method === 'POST') {
      await createGate
      ok = !failure; data = failure ? { detail: '测试存储不可写' } : { job_id: 'create-project' }
    } else if (url === '/api/jobs/create-project') data = { status: 'succeeded', result: { project_id: 'new', revision_id: 'new-r', empty_project: true } }
    else if (url === '/api/projects') data = { projects: [{ id: 'new', name: '空白项目', latest_revision_id: 'new-r' }, { id: 'old', latest_revision_id: 'old-r' }] }
    else if (url === '/api/revisions/new-r') data = createdRevision
    else if (url === '/api/projects/new/revisions') data = { revisions: [{ id: 'new-r' }] }
    else if (url.startsWith('/api/manuals?')) data = { manuals: [] }
    else if (url.startsWith('/api/reviews?')) data = { reviews: [] }
    else if (url.startsWith('/api/jobs?')) data = { jobs: [] }
    else throw new Error('Unexpected fixture request: ' + url)
    return { ok, status: ok ? 200 : 400, json: async () => data }
  }
  const component = new Function('Vue', 'utils', 'v3', 'fetch', code)({ ...Vue, onMounted() {}, onUnmounted() {} }, utils, v3, fetch)
  const scope = Vue.effectScope(), state = scope.run(() => component.setup({}, { expose() {} }))
  state.connected.value = true; state.token.value = 'fixture'
  state.revision.value = oldRevision
  state.projects.value = [{ id: 'old', latest_revision_id: 'old-r' }]
  state.editorDrafts.value['old:main.py'] = { project_id: 'old', path: 'main.py', content: 'unsaved = 2', original: 'saved = 1' }
  state.scratch.value.content = 'scratch = 3'
  return { state, calls, oldRevision, stop: () => scope.stop() }
}

test('new empty project opens the code workspace and keeps other project and scratch drafts', async () => {
  const { state, calls, stop } = workspace()
  try {
    state.openNewProject()
    await state.createBlankProject(' 空白项目 ')
    assert.equal(state.newProjectOpen.value, false)
    assert.equal(state.tab.value, 'code')
    assert.equal(state.revision.value.project_id, 'new')
    assert.deepEqual(state.revision.value.sources, [])
    assert.equal(state.canManageFiles.value, true)
    assert.equal(state.editorDrafts.value['old:main.py'].content, 'unsaved = 2')
    assert.equal(state.scratch.value.content, 'scratch = 3')
    assert.deepEqual(calls.filter(c => c.method === 'POST'), [{ url: '/api/projects', method: 'POST', body: { project_name: '空白项目' } }])
    assert.ok(state.tabs.every(tab => tab.id !== 'review'))
    state.selectView('review')
    assert.equal(state.tab.value, 'code', 'saved review entry opens the shared code workspace')
    assert.equal(state.editorSide.value, 'review')
  } finally { stop() }
})

test('creation failure retains the dialog, previous project and unsaved edits', async () => {
  const { state, oldRevision, stop } = workspace({ failure: true })
  try {
    state.openNewProject(); await state.createBlankProject('空白项目')
    assert.equal(state.newProjectOpen.value, true)
    assert.equal(state.newProjectError.value, '测试存储不可写')
    assert.equal(state.revision.value.revision_id, oldRevision.revision_id)
    assert.equal(state.editorDrafts.value['old:main.py'].content, 'unsaved = 2')
    assert.equal(state.busy.value, false)
  } finally { stop() }
})

test('invalid names send no requests and repeated clicks cannot create two projects in flight', async () => {
  let release
  const createGate = new Promise(resolve => { release = resolve })
  const { state, calls, stop } = workspace({ createGate })
  try {
    await state.createBlankProject('   '); await state.createBlankProject('x\u0000y')
    assert.equal(calls.length, 0)
    const first = state.createBlankProject('空白项目')
    await state.createBlankProject('空白项目')
    assert.equal(calls.filter(c => c.method === 'POST').length, 1)
    release(); await first
    assert.equal(state.busy.value, false)
  } finally { release(); stop() }
})
