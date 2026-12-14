import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { parse, compileScript } from '@vue/compiler-sfc'
import * as Vue from 'vue'
import * as VueSSR from 'vue/server-renderer'
import * as naturalIntent from '../src/natural-intent.js'

const fixtureContext = () => ({ project_id: 'project-1', revision_id: 'revision-1', latest_revision_id: 'revision-1', active_path: 'main.py', files: ['main.py', 'module.py'], drafts: [] })
const snapshot = (changes = {}) => ({ run_id: 'run-1', project_id: 'project-1', revision_id: 'revision-1', entry_path: 'main.py',
  status: 'running', stdout: 'hello\n', stderr: '', exit_code: null, elapsed_seconds: 0.5, interpreter: 'python.exe', cwd: 'C:/fixture', source_mode: 'local_folder', truncated: false, ...changes })
const settle = () => new Promise(resolve => setImmediate(resolve))
const deferred = () => { let resolve, reject; const promise = new Promise((yes, no) => { resolve = yes; reject = no }); return { promise, resolve, reject } }

function component(vue = Vue, ssr = false) {
  const file = new URL('../src/components/RunPanel.vue', import.meta.url)
  const { descriptor } = parse(fs.readFileSync(file, 'utf8'))
  let source = compileScript(descriptor, { id: 'run-test', inlineTemplate: ssr, templateOptions: { ssr } }).content
  const modules = { vue, 'vue/server-renderer': VueSSR, '../natural-intent.js': naturalIntent }
  source = source.replace(/import\s*\{([^}]+)\}\s*from\s*['"]([^'"]+)['"]/g, (_, names, name) => {
    assert.ok(name in modules, name)
    return `const {${names.replace(/\s+as\s+/g, ':')}} = modules[${JSON.stringify(name)}]`
  }).replace('export default', 'return')
  return new Function('modules', 'document', source)(modules, { activeElement: { focus() {} } })
}
async function panel({ context = fixtureContext(), handlers = {} } = {}) {
  const mounted = [], unmounted = [], calls = [], events = []
  const loaded = component({ ...Vue, onMounted: fn => mounted.push(fn), onBeforeUnmount: fn => unmounted.push(fn) })
  const props = Vue.reactive({ context, busy: false, api: async (route, options) => {
    const body = options?.body ? JSON.parse(options.body) : null
    calls.push({ route, body })
    if (handlers[route]) return handlers[route](body, calls)
    if (route === '/execution/runtime') return { builtin: { available: true, label: '内置 Python', path: 'python.exe' }, max_timeout_seconds: 300 }
    if (route === '/execution/runs') return { runs: [], active_id: null }
    if (route === '/execution/compile') return { ok: true, status: 'passed', revision_id: body.revision_id, files_checked: 2, includes_drafts: body.drafts.length > 0, diagnostics: [], requirements: [] }
    if (route === '/execution/start') return { run_id: 'run-1' }
    if (route === '/execution/runs/run-1') return snapshot()
    if (route === '/execution/runs/run-1/stop') return snapshot({ status: 'cancelled', exit_code: -1 })
    throw new Error('unexpected route: ' + route)
  } })
  const scope = Vue.effectScope()
  const state = scope.run(() => loaded.setup(props, { expose() {}, emit: (name, value) => events.push({ name, value }) }))
  for (const fn of mounted) await fn()
  await settle()
  return { state, props, calls, events, close() { for (const fn of unmounted) fn(); scope.stop() } }
}

test('opening the run panel only reads runtime and active-run state; compilation never starts code', async () => {
  const f = await panel()
  try {
    assert.deepEqual(f.calls.map(call => call.route), ['/execution/runtime', '/execution/runs'])
    assert.equal(f.state.timeoutSeconds.value, '30')
    assert.equal(f.state.entryPath.value, 'main.py')
    assert.equal(f.state.canRun.value, true)
    await f.state.compile()
    assert.equal(f.calls.at(-1).route, '/execution/compile')
    assert.equal(f.calls.some(call => call.route === '/execution/start'), false)
    assert.equal(f.state.compileResult.value.ok, true)
  } finally { f.close() }
})

test('pending requirements offer the generation handoff without running a model or program', async () => {
  const context = { ...fixtureContext(), pendingRequirements: 2 }
  const f = await panel({ context, handlers: {
    '/execution/compile': () => ({ ok: false, status: 'blocked', requirements: [{ path: 'main.py' }] }),
  } })
  try {
    assert.equal(f.state.pendingCount.value, 2)
    f.props.context.drafts = [{ path: 'main.py', content: '## 计算分数 ##' }]
    assert.equal(f.state.pendingCount.value, 0)
    await f.state.compile()
    assert.equal(f.state.pendingCount.value, 1)
    f.state.entryPath.value = 'module.py'; f.state.argsText.value = '--group\nabc'
    f.state.generatePending()
    assert.equal(f.events[0].name, 'generate')
    assert.equal(f.events[0].value.entryPath, 'module.py')
    assert.equal(f.events[0].value.argsText, '--group\nabc')
    f.props.context.drafts[0].content = 'print(1)'
    f.state.generatePending()
    assert.equal(f.events.length, 1)
    assert.deepEqual(f.calls.map(call => call.route), ['/execution/runtime', '/execution/runs', '/execution/compile'])
  } finally { f.close() }
})

test('failed runs produce only an editable allowlisted error summary for the same project revision', async () => {
  const f = await panel({ handlers: { '/execution/runs/run-1': () => snapshot({ status: 'failed',
    stderr: 'File "C:/private/data.py", line 4\nValueError: user-token=never-forward', stdout: 'private output' }) } })
  try {
    await f.state.start()
    assert.equal(f.events.length, 0)
    assert.equal(f.state.canRepair.value, true)
    f.state.draftRepair()
    assert.equal(f.events[0].name, 'repair')
    assert.equal(f.events[0].value.path, 'main.py')
    assert.match(f.events[0].value.description, /ValueError/)
    assert.doesNotMatch(JSON.stringify(f.events), /private|token|never-forward/)
    f.props.context.project_id = 'other-project'
    assert.equal(f.state.canRepair.value, false)
    f.state.draftRepair()
    assert.equal(f.events.length, 1)
    assert.doesNotMatch(naturalIntent.repairIntent({ status: 'failed', stderr: 'SecretKeyError: token' }), /Secret|token/)
    assert.match(naturalIntent.repairIntent({ status: 'timed_out' }), /超时/)
  } finally { f.close() }
})

test('traceback hints locate only verified project paths, without carrying process text into a repair', async () => {
  const run = snapshot({ status: 'failed', stderr: '  File "C:/fixture/main.py", line 3\n  File "C:/fixture/module.py", line 7\n  File "C:/outside/module.py", line 10\nZeroDivisionError: PRIVATE-DETAIL' })
  const f = await panel({ handlers: { '/execution/runs/run-1': () => run } })
  try {
    await f.state.start()
    assert.equal(f.state.diagnosis.value.category, '除数为零')
    assert.match(f.state.diagnosis.value.hint, /分母/)
    assert.doesNotMatch(naturalIntent.repairIntent(run), /PRIVATE|fixture|module\.py/)
    f.state.locateRunError()
    assert.deepEqual(f.events, [{ name: 'locate', value: { path: 'module.py', line: 7 } }, { name: 'close', value: undefined }])
    assert.equal(naturalIntent.diagnoseRun({ status: 'failed', stderr: 'File "C:/outside/main.py", line 1\nModuleNotFoundError: xxx' }, ['main.py']).location, undefined)
  } finally { f.close() }
})

test('all unsaved drafts compile without writes while dirty and historical projects cannot run', async () => {
  const context = fixtureContext()
  context.drafts = [{ path: 'module.py', content: 'def invalid(:\n', expected_sha256: 'before', disk_sha256: 'disk' }, { path: 'main.py', content: 'print(1)\n' }]
  const original = JSON.stringify(context), f = await panel({ context })
  try {
    await f.state.start()
    assert.match(f.state.localError.value, /2 个文件尚未保存/)
    assert.equal(f.state.canRun.value, false)
    await f.state.compile()
    assert.deepEqual(f.calls.at(-1).body.drafts.map(item => item.path), ['main.py', 'module.py'])
    assert.equal(f.calls.at(-1).body.drafts[1].content, 'def invalid(:\n')
    assert.equal(JSON.stringify(context), original)
    f.props.context.drafts = []; f.props.context.latest_revision_id = 'revision-2'
    await f.state.start()
    assert.match(f.state.localError.value, /最新版本/)
    assert.equal(f.calls.some(call => call.route === '/execution/start'), false)
  } finally { f.close() }
})

test('failed compilation exposes the exact diagnostic source and does not automatically execute', async () => {
  const diagnostic = { path: 'module.py', line: 4, column: 9, message: 'invalid syntax <img src=x>' }
  const f = await panel({ handlers: { '/execution/compile': () => ({ ok: false, status: 'failed', revision_id: 'revision-1', files_checked: 2,
    includes_drafts: false, requirements: [], diagnostics: [diagnostic] }) } })
  try {
    await f.state.compile()
    assert.equal(f.state.compileStatusName.value, '编译检查未通过')
    assert.deepEqual(f.state.compileResult.value.diagnostics[0], diagnostic)
    f.state.locateDiagnostic(diagnostic)
    assert.deepEqual(f.events[0], { name: 'locate', value: { path: 'module.py', line: 4 } })
    assert.equal(f.events[1].name, 'close')
    assert.equal(f.calls.some(call => call.route === '/execution/start'), false)
  } finally { f.close() }
})

test('start failure retains compile results and never presents an invented process as running', async () => {
  const f = await panel({ handlers: { '/execution/start': () => { throw new Error('所选解释器不存在。') } } })
  try {
    await f.state.compile(); await f.state.start()
    assert.equal(f.state.compileResult.value.ok, true)
    assert.equal(f.state.run.value, null)
    assert.equal(f.state.starting.value, false)
    assert.equal(f.state.running.value, false)
    assert.match(f.state.localError.value, /解释器不存在/)
  } finally { f.close() }
})

test('explicit run sends literal argument arrays and stdin with the selected interpreter and saved revision', async () => {
  const f = await panel()
  try {
    f.state.interpreterMode.value = 'custom'; f.state.interpreterPath.value = ' C:\\project\\.venv\\Scripts\\python.exe '
    f.state.argsText.value = '--label\nhello world\n\n$(echo unsafe)\n"quoted"\n'
    f.state.stdinText.value = '中文输入\nsecond line\n'; f.state.timeoutSeconds.value = '120'
    await f.state.start()
    const sent = f.calls.find(call => call.route === '/execution/start')
    assert.deepEqual(sent.body, { revision_id: 'revision-1', entry_path: 'main.py', interpreter_path: 'C:\\project\\.venv\\Scripts\\python.exe',
      args: ['--label', 'hello world', '$(echo unsafe)', '"quoted"'], stdin: '中文输入\nsecond line\n', timeout_seconds: 120 })
    assert.equal('drafts' in sent.body, false)
    assert.equal(f.state.run.value.stdout, 'hello\n')
    assert.equal(f.state.running.value, true)
    f.state.dismiss()
    assert.equal(f.events.some(event => event.name === 'close'), false)
    await f.state.stop(true)
    assert.equal(f.state.run.value.status, 'cancelled')
    assert.equal(f.events.some(event => event.name === 'close'), true)
  } finally { f.close() }
})

test('invalid timeout, excessive arguments, oversized UTF-8 stdin and missing interpreter prevent start', async () => {
  const f = await panel()
  try {
    for (const timeout of ['0', '301', '1.5', '']) {
      f.state.timeoutSeconds.value = timeout; await f.state.start()
      assert.match(f.state.runBlockReason.value, /超时/)
    }
    f.state.timeoutSeconds.value = '30'; f.state.argsText.value = Array(33).fill('arg').join('\n')
    await f.state.start(); assert.match(f.state.runBlockReason.value, /32 项/)
    f.state.argsText.value = ''; f.state.stdinText.value = '中'.repeat(22000)
    await f.state.start(); assert.match(f.state.runBlockReason.value, /64 KiB/)
    f.state.stdinText.value = ''; f.state.interpreterMode.value = 'custom'
    await f.state.start(); assert.match(f.state.runBlockReason.value, /解释器/)
    assert.equal(f.calls.some(call => call.route === '/execution/start'), false)
  } finally { f.close() }
})

test('polling failures retain output; a later result updates stdout, stderr, exit code and elapsed time', async () => {
  let polls = 0
  const f = await panel({ handlers: { '/execution/runs/run-1': () => {
    polls++
    if (polls === 2) throw new Error('network interrupted')
    return polls === 1 ? snapshot() : snapshot({ status: 'failed', stdout: 'hello\nmore\n', stderr: 'Traceback <script>alert(1)</script>', exit_code: 1, elapsed_seconds: 1.25 })
  } } })
  try {
    await f.state.start(); await f.state.pollRun('run-1')
    assert.equal(f.state.run.value.stdout, 'hello\n')
    assert.match(f.state.pollError.value, /已有输出保留/)
    await f.state.pollRun('run-1')
    assert.equal(f.state.run.value.exit_code, 1)
    assert.equal(f.state.run.value.elapsed_seconds, 1.25)
    f.state.outputTab.value = 'stderr'
    assert.match(f.state.output.value, /Traceback/)
    assert.equal(f.state.running.value, false)
    assert.equal(f.state.pollError.value, '')
  } finally { f.close() }
})

test('late poll responses cannot overwrite explicit stop and delayed stop completion closes only after termination', async () => {
  const pending = deferred(); let polls = 0
  const f = await panel({ handlers: {
    '/execution/runs/run-1': () => ++polls === 2 ? pending.promise : snapshot({ status: polls > 2 ? 'cancelled' : 'running' }),
    '/execution/runs/run-1/stop': () => snapshot({ status: 'running', message: '正在停止' }),
  } })
  try {
    await f.state.start()
    const oldPoll = f.state.pollRun('run-1')
    await f.state.stop(true)
    assert.equal(f.events.some(event => event.name === 'close'), false)
    pending.resolve(snapshot({ stdout: 'obsolete output' })); await oldPoll
    assert.notEqual(f.state.run.value.stdout, 'obsolete output')
    await f.state.pollRun('run-1')
    assert.equal(f.state.run.value.status, 'cancelled')
    assert.equal(f.events.some(event => event.name === 'close'), true)
  } finally { pending.resolve(snapshot()); f.close() }
})

test('stop failure preserves the running process view and allows another stop attempt', async () => {
  let stops = 0
  const f = await panel({ handlers: { '/execution/runs/run-1/stop': () => {
    if (++stops === 1) throw new Error('stop failed')
    return snapshot({ status: 'cancelled' })
  } } })
  try {
    await f.state.start(); await f.state.stop(true)
    assert.equal(f.state.running.value, true)
    assert.match(f.state.localError.value, /stop failed/)
    assert.equal(f.events.some(event => event.name === 'close'), false)
    await f.state.stop()
    assert.equal(f.state.running.value, false)
  } finally { f.close() }
})

test('page reopen restores the active run using its actual project and revision, never starts another', async () => {
  const active = snapshot({ project_id: 'other-project', revision_id: 'old-revision', entry_path: 'old.py' })
  const f = await panel({ handlers: { '/execution/runs': () => ({ runs: [active], active_id: active.run_id }) } })
  try {
    assert.equal(f.state.running.value, true)
    assert.deepEqual(f.state.runScope.value, { project_id: 'other-project', revision_id: 'old-revision', entry_path: 'old.py' })
    f.props.context.revision_id = 'revision-new'; f.props.context.project_id = 'another-project'
    assert.equal(f.state.displayedRevision.value, 'old-revision')
    await f.state.start()
    assert.equal(f.calls.some(call => call.route === '/execution/start'), false)
    await f.state.stop()
    assert.equal(f.calls.at(-1).route, '/execution/runs/run-1/stop')
  } finally { f.close() }
})

test('restoring a run in the current project shows its actual entry file in the disabled selector', async () => {
  const active = snapshot({ entry_path: 'module.py' })
  const f = await panel({ handlers: { '/execution/runs': () => ({ runs: [active], active_id: active.run_id }) } })
  try {
    assert.equal(f.props.context.active_path, 'main.py')
    assert.equal(f.state.entryPath.value, 'module.py')
    assert.equal(f.state.runScope.value.entry_path, 'module.py')
    assert.equal(f.state.locked.value, true)
  } finally { f.close() }
})

test('a delayed start keeps its original project identity after the editor changes projects', async () => {
  const pending = deferred()
  const f = await panel({ handlers: { '/execution/start': () => pending.promise } })
  try {
    const starting = f.state.start()
    f.props.context = { ...fixtureContext(), project_id: 'new-project', revision_id: 'new-revision', latest_revision_id: 'new-revision' }
    pending.resolve({ run_id: 'run-1' }); await starting
    assert.deepEqual(f.state.runScope.value, { project_id: 'project-1', revision_id: 'revision-1', entry_path: 'main.py' })
    assert.equal(f.state.displayedRevision.value, 'revision-1')
  } finally { pending.resolve({ run_id: 'run-1' }); f.close() }
})

test('state restore failure blocks duplicate execution, and compilation results become stale after edits', async () => {
  const f = await panel({ handlers: { '/execution/runs': () => { throw new Error('state unavailable') } } })
  try {
    assert.equal(f.state.canRun.value, false)
    assert.match(f.state.restoreError.value, /state unavailable/)
    await f.state.compile()
    f.props.context.drafts.push({ path: 'main.py', content: 'print(2)' })
    assert.equal(f.state.compileStale.value, true)
    f.state.locateDiagnostic({ path: 'main.py', line: 1 })
    assert.equal(f.events.length, 0)
  } finally { f.close() }
})

test('unmount cancels polling without automatically issuing a process-stop request', async () => {
  const f = await panel()
  await f.state.start()
  const count = f.calls.length
  f.close()
  await new Promise(resolve => setTimeout(resolve, 550))
  assert.equal(f.calls.length, count)
  assert.equal(f.calls.some(call => call.route.endsWith('/stop')), false)
})

test('actual run template explains permissions, imported resources and dependency choice, and escapes filenames', async () => {
  const html = await VueSSR.renderToString(Vue.createSSRApp(component(Vue, true), {
    context: { ...fixtureContext(), files: ['<img src=x onerror=alert(1)>.py'] }, api: async () => ({}),
  }))
  assert.match(html, /并非沙箱/)
  assert.match(html, /不会自动安装/)
  assert.match(html, /不含数据资源/)
  assert.match(html, /编译与运行均不调用 AI/)
  assert.match(html, /&lt;img/)
  assert.doesNotMatch(html, /<img src=x/)
})
