<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { diagnoseRun, repairIntent } from '../natural-intent.js'

const props = defineProps({ context: { type: Object, default: () => ({}) }, api: { type: Function, required: true }, busy: Boolean })
const emit = defineEmits(['close', 'locate', 'generate', 'repair'])
const dialog = ref(null), runtime = ref(null), runtimeLoading = ref(false), runtimeError = ref('')
const initial = props.context.runSettings || {}
const entryPath = ref(initial.entryPath || props.context.active_path || ''), interpreterMode = ref(initial.interpreterMode || 'builtin'), interpreterPath = ref(initial.interpreterPath || '')
const argsText = ref(initial.argsText || ''), stdinText = ref(initial.stdinText || ''), timeoutSeconds = ref(initial.timeoutSeconds ?? '30')
const compiling = ref(false), starting = ref(false), stopping = ref(false), localError = ref(''), pollError = ref('')
const restoring = ref(false), restoreError = ref(''), closeWhenStopped = ref(false)
const compileResult = ref(null), compileFingerprint = ref(''), run = ref(null), runScope = ref(null)
const outputTab = ref('stdout'), outputElement = ref(null), followOutput = ref(true)
let mounted = false, previousFocus = null, pollTimer = null, requestSequence = 0, runtimeSequence = 0
const files = computed(() => (props.context.files || []).map(file => typeof file === 'string' ? file : file.path).filter(Boolean))
const drafts = computed(() => props.context.drafts || [])
const hasDrafts = computed(() => drafts.value.length > 0)
const running = computed(() => run.value?.status === 'running')
const locked = computed(() => props.busy || compiling.value || starting.value || stopping.value || running.value || restoring.value)
const latest = computed(() => Boolean(props.context.revision_id && props.context.revision_id === props.context.latest_revision_id))
const contextFingerprint = computed(() => JSON.stringify(captureCompileContext()))
const compileStale = computed(() => Boolean(compileResult.value && compileFingerprint.value !== contextFingerprint.value))
const pendingCount = computed(() => {
  if (!latest.value) return 0
  if (compileResult.value && !compileStale.value) return compileResult.value.requirements?.length || 0
  return hasDrafts.value ? 0 : props.context.pendingRequirements || 0
})
const canRepair = computed(() => latest.value && !hasDrafts.value && ['failed', 'timed_out'].includes(run.value?.status) &&
  runScope.value?.project_id === props.context.project_id && runScope.value?.revision_id === props.context.revision_id &&
  files.value.includes(runScope.value.entry_path))
const diagnosis = computed(() => canRepair.value ? diagnoseRun(run.value, files.value) : null)
const maxTimeout = computed(() => Math.min(300, Number(runtime.value?.max_timeout_seconds) || 300))
const args = computed(() => argsText.value.replace(/\r\n?/g, '\n').split('\n').filter(line => line.length > 0))
const runBlockReason = computed(() => {
  if (!props.context.revision_id) return '请先打开一个项目。'
  if (restoreError.value) return '请先重试读取运行状态，以免重复启动程序。'
  if (!latest.value) return '请打开项目的最新版本后运行。'
  if (hasDrafts.value) return `有 ${drafts.value.length} 个文件尚未保存，请返回编辑器保存后运行。编译检查仍可检查当前草稿。`
  if (!files.value.includes(entryPath.value)) return '请选择项目中的 Python 入口文件。'
  if (interpreterMode.value === 'builtin' && !runtime.value?.builtin?.available) return runtimeLoading.value ? '正在检查内置 Python…' : '内置 Python 不可用，请选择自定义 Python 解释器。'
  if (interpreterMode.value === 'custom' && !interpreterPath.value.trim()) return '请填写 Python 解释器的完整 exe 路径。'
  if (args.value.length > 32) return '运行参数最多 32 项，每行一项。'
  if (new TextEncoder().encode(stdinText.value).length > 65536) return '标准输入最多 64 KiB，请减少输入内容。'
  const timeout = Number(timeoutSeconds.value)
  if (!Number.isInteger(timeout) || timeout < 1 || timeout > maxTimeout.value) return `超时时间需为 1–${maxTimeout.value} 秒的整数。`
  return ''
})
const canRun = computed(() => !locked.value && !runBlockReason.value)
const output = computed(() => String(run.value?.[outputTab.value] || ''))
const statusName = computed(() => ({ running: '运行中', succeeded: '已完成', failed: '运行失败', cancelled: '已停止', timed_out: '运行超时' })[run.value?.status] || '尚未运行')
const compileStatusName = computed(() => ({ passed: '编译检查通过', failed: '编译检查未通过', blocked: '暂不能编译' })[compileResult.value?.status] || '编译检查结果')
const displayedRevision = computed(() => runScope.value?.revision_id || props.context.revision_id || '')
const sourceModeName = computed(() => run.value?.source_mode === 'local_folder' ? '本机项目根目录' : run.value?.source_mode === 'workspace_copy' ? '工作台临时副本（仅导入的 .py 文件）' : '')
const post = (path, payload) => props.api(path, { method: 'POST', body: JSON.stringify(payload) })

function captureCompileContext() {
  return { revision_id: props.context.revision_id || '', drafts: (props.context.drafts || []).map(draft => ({
    path: draft.path, content: draft.content, expected_sha256: draft.expected_sha256 ?? null, disk_sha256: draft.disk_sha256 ?? null,
  })).sort((a, b) => a.path.localeCompare(b.path)) }
}
function fail(error) { localError.value = error?.message || String(error) }
function cancelPoll() { if (pollTimer !== null) { clearTimeout(pollTimer); pollTimer = null } }
function dismiss() {
  if (locked.value) return
  dialog.value?.close(); emit('close')
}
async function loadRuntime() {
  const request = ++runtimeSequence
  runtimeLoading.value = true; runtimeError.value = ''
  try {
    const result = await props.api('/execution/runtime')
    if (mounted && request === runtimeSequence) runtime.value = result
  } catch (error) { if (mounted && request === runtimeSequence) runtimeError.value = error?.message || String(error) }
  finally { if (request === runtimeSequence) runtimeLoading.value = false }
}
async function restoreRuns() {
  if (running.value || starting.value || stopping.value || compiling.value) return
  const request = ++requestSequence
  restoring.value = true; restoreError.value = ''
  try {
    const result = await props.api('/execution/runs')
    if (!mounted || request !== requestSequence) return
    if (result.active_id) {
      const active = (result.runs || []).find(item => item.run_id === result.active_id) || await props.api(`/execution/runs/${encodeURIComponent(result.active_id)}`)
      if (!mounted || request !== requestSequence) return
      if (active.run_id !== result.active_id) throw new Error('运行状态编号不匹配，请重试读取。')
      run.value = active
      runScope.value = { project_id: active.project_id, revision_id: active.revision_id, entry_path: active.entry_path }
      if (active.project_id === props.context.project_id && active.revision_id === props.context.revision_id && files.value.includes(active.entry_path)) entryPath.value = active.entry_path
      if (active.status === 'running') pollTimer = setTimeout(() => pollRun(active.run_id, request), 500)
    }
  } catch (error) { if (mounted && request === requestSequence) restoreError.value = error?.message || String(error) }
  finally { if (request === requestSequence) restoring.value = false }
}
async function compile() {
  if (locked.value || !props.context.revision_id) return
  const payload = captureCompileContext(), fingerprint = JSON.stringify(payload), request = ++requestSequence
  compiling.value = true; localError.value = ''; compileResult.value = null
  try {
    const result = await post('/execution/compile', payload)
    if (!mounted || request !== requestSequence) return
    compileResult.value = result; compileFingerprint.value = fingerprint
  } catch (error) { if (mounted && request === requestSequence) fail(error) }
  finally { if (request === requestSequence) compiling.value = false }
}
async function pollRun(id, request = requestSequence) {
  cancelPoll()
  try {
    const result = await props.api(`/execution/runs/${encodeURIComponent(id)}`)
    if (!mounted || request !== requestSequence || run.value?.run_id !== id) return
    if (result.run_id !== id) throw new Error('后台返回的运行编号不匹配，已保留原有输出。')
    run.value = result; pollError.value = ''
  } catch (error) {
    if (mounted && request === requestSequence) pollError.value = `读取输出失败，正在重试；已有输出保留。${error?.message || String(error)}`
  } finally {
    if (mounted && request === requestSequence && run.value?.run_id === id) {
      if (running.value) pollTimer = setTimeout(() => pollRun(id, request), 500)
      else if (closeWhenStopped.value) { closeWhenStopped.value = false; dismiss() }
    }
  }
}
async function start() {
  if (locked.value) return
  if (runBlockReason.value) { localError.value = runBlockReason.value; return }
  const payload = { revision_id: props.context.revision_id, entry_path: entryPath.value,
    interpreter_path: interpreterMode.value === 'custom' ? interpreterPath.value.trim() : '', args: [...args.value],
    stdin: stdinText.value, timeout_seconds: Number(timeoutSeconds.value) }
  const projectId = props.context.project_id, request = ++requestSequence
  starting.value = true; localError.value = ''; pollError.value = ''
  try {
    const result = await post('/execution/start', payload)
    if (!mounted || request !== requestSequence) return
    if (!result.run_id) throw new Error('后台没有返回运行编号。')
    runScope.value = { project_id: projectId, revision_id: payload.revision_id, entry_path: payload.entry_path }
    run.value = { run_id: result.run_id, status: 'running', revision_id: payload.revision_id, entry_path: payload.entry_path, stdout: '', stderr: '' }
    outputTab.value = 'stdout'; followOutput.value = true
    starting.value = false
    await pollRun(result.run_id, request)
  } catch (error) { if (mounted && request === requestSequence) fail(error) }
  finally { if (request === requestSequence) starting.value = false }
}
async function stop(closeAfter = false) {
  if (!running.value || stopping.value || starting.value) return
  const id = run.value.run_id, request = ++requestSequence
  cancelPoll(); stopping.value = true; localError.value = ''; closeWhenStopped.value = closeAfter
  try {
    const result = await post(`/execution/runs/${encodeURIComponent(id)}/stop`, {})
    if (!mounted || request !== requestSequence) return
    if (result.run_id !== id) throw new Error('后台返回的运行编号不匹配，不能确认已停止。')
    run.value = result; pollError.value = ''
  } catch (error) { if (mounted && request === requestSequence) { closeWhenStopped.value = false; fail(error) } }
  finally {
    if (request === requestSequence) {
      stopping.value = false
      if (mounted && running.value) pollTimer = setTimeout(() => pollRun(id, request), 500)
      else if (mounted && closeWhenStopped.value) { closeWhenStopped.value = false; dismiss() }
    }
  }
}
function locateDiagnostic(item) {
  if (locked.value || compileStale.value) return
  emit('locate', { path: item.path, line: item.line || 1 }); dismiss()
}
function generatePending() {
  if (locked.value || !pendingCount.value) return
  // These local settings stay out of the generation payload.
  emit('generate', { entryPath: entryPath.value, interpreterMode: interpreterMode.value, interpreterPath: interpreterPath.value,
    argsText: argsText.value, stdinText: stdinText.value, timeoutSeconds: timeoutSeconds.value })
}
function draftRepair() {
  if (locked.value || !canRepair.value) return
  emit('repair', { path: runScope.value.entry_path, description: repairIntent(run.value) })
}
function locateRunError() {
  if (locked.value || !diagnosis.value?.location) return
  emit('locate', diagnosis.value.location)
  dismiss()
}
watch(() => props.context.active_path, path => { if (!locked.value && files.value.includes(path)) entryPath.value = path })
watch(files, paths => { if (!locked.value && !paths.includes(entryPath.value)) entryPath.value = paths[0] || '' }, { immediate: true })
watch(output, async () => { if (followOutput.value) { await nextTick(); if (outputElement.value) outputElement.value.scrollTop = outputElement.value.scrollHeight } })
onMounted(async () => {
  mounted = true; previousFocus = document.activeElement
  await nextTick(); dialog.value?.showModal(); loadRuntime(); restoreRuns()
})
onBeforeUnmount(() => { mounted = false; ++requestSequence; ++runtimeSequence; cancelPoll(); dialog.value?.close(); previousFocus?.focus?.({ preventScroll: true }) })
</script>

<template>
  <dialog ref="dialog" class="run-dialog" aria-labelledby="run-panel-title" @cancel.prevent="dismiss" @keydown.esc.stop.prevent="dismiss">
    <header class="run-heading"><div><span class="run-eyebrow">检查代码 · 查看真实输出</span><h2 id="run-panel-title">编译 / 运行</h2><p>编译只检查 Python 语法。运行会以当前用户权限执行代码，可读写本机和访问网络，并非沙箱。</p></div><button class="run-close" aria-label="关闭编译运行" :disabled="locked" @click="dismiss">×</button></header>
    <div class="run-body">
      <section class="run-settings" aria-label="运行设置">
        <label>入口文件<select v-model="entryPath" aria-label="运行入口文件" :disabled="locked"><option v-if="!files.length" value="">暂无 Python 文件</option><option v-for="path in files" :key="path" :value="path">{{ path }}</option></select></label>
        <label>Python 解释器<select v-model="interpreterMode" aria-label="运行Python解释器" :disabled="locked"><option value="builtin">{{ runtime?.builtin?.label || '内置 Python（标准库）' }}</option><option value="custom">自定义 Python / 虚拟环境</option></select></label>
        <label v-if="interpreterMode === 'custom'">解释器 exe 路径<input v-model="interpreterPath" aria-label="自定义Python解释器路径" :disabled="locked" placeholder="C:\项目\.venv\Scripts\python.exe" spellcheck="false"></label>
        <p v-else class="run-help">{{ runtime?.builtin?.available ? '适合仅依赖 Python 标准库的程序。' : runtimeLoading ? '正在检查内置 Python…' : '内置 Python 当前不可用，请选择自定义解释器。' }}</p>
        <p v-if="runtimeError" class="run-warning" role="alert">{{ runtimeError }} <button class="text-button" :disabled="runtimeLoading" @click="loadRuntime">重试检查</button></p>
        <p class="run-help">第三方依赖使用你已安装依赖的 Python 解释器，不会自动安装。上传项目运行副本仅包含已导入的 .py 文件，不含数据资源。</p>
        <p v-if="runtime?.compile_python_version" class="run-help">语法检查使用 Python {{ runtime.compile_python_version }}；自定义解释器的兼容性以运行结果为准。</p>
        <label>运行参数<textarea v-model="argsText" rows="3" aria-label="运行参数每行一项" :disabled="locked" placeholder="--risk&#10;high" spellcheck="false"></textarea></label><p class="run-help">每行一项，最多 32 项；空行忽略，引号按普通字符传入。</p>
        <details class="run-stdin"><summary>标准输入（可选）</summary><textarea v-model="stdinText" rows="4" aria-label="程序标准输入" :disabled="locked" placeholder="预先输入程序需要读取的文本，最多 64 KiB" spellcheck="false"></textarea></details>
        <label class="run-timeout">超时（秒）<input v-model="timeoutSeconds" type="number" min="1" :max="maxTimeout" step="1" aria-label="运行超时秒数" :disabled="locked"></label>
        <p v-if="runBlockReason && !running" class="run-warning" role="status">{{ runBlockReason }}</p>
        <div class="run-actions"><button class="button" :disabled="locked || !context.revision_id" @click="compile">{{ compiling ? '检查中…' : '编译检查' }}</button><button class="button primary" :disabled="!canRun" :title="runBlockReason" @click="start">{{ starting ? '启动中…' : '运行' }}</button></div>
      </section>
      <section class="run-results" aria-label="编译和运行结果">
        <p v-if="restoring" class="run-help" role="status">正在读取当前会话的运行状态…</p>
        <p v-if="restoreError" class="run-error" role="alert">{{ restoreError }} <button class="text-button" @click="restoreRuns">重试读取运行状态</button></p>
        <p v-if="localError" class="run-error" role="alert">{{ localError }}</p>
        <div v-if="pendingCount" class="run-next">
          <span>有 {{ pendingCount }} 个待实现的需求块。先预览生成范围，应用后再确认运行。</span>
          <button class="button run-to-generation" :disabled="locked" @click="generatePending">去生成需求</button>
        </div>
        <section v-if="compileResult" class="run-compile-result" :class="{ passed: compileResult.ok && !compileStale }" aria-label="编译结果"><div><h3>{{ compileStatusName }}</h3><span>{{ compileResult.files_checked ?? 0 }} 个文件{{ compileResult.includes_drafts ? ' · 包含未保存草稿' : '' }}</span></div><p v-if="compileStale" class="run-warning">代码或版本已变化，这份编译结果仅对应上次检查。请重新编译。</p><p v-if="compileResult.ok" class="run-help">语法检查通过，不代表依赖、输入或实际行为已验证。</p><ul v-if="compileResult.diagnostics?.length"><li v-for="(item, index) in compileResult.diagnostics" :key="index"><button :disabled="locked || compileStale" @click="locateDiagnostic(item)">{{ item.path }}:{{ item.line || 1 }}{{ item.column ? `:${item.column}` : '' }}</button><span>{{ item.message }}</span></li></ul><p v-if="compileResult.requirements?.length" class="run-help">检测到 {{ compileResult.requirements.length }} 个尚未实现的需求块，请先完成需求生成。</p></section>
        <div class="run-output-heading"><h3>{{ statusName }}</h3><div><span v-if="run">{{ run.elapsed_seconds == null ? '—' : Number(run.elapsed_seconds).toFixed(2) }} 秒 · 退出码 {{ run.exit_code ?? '—' }}</span><button v-if="running" class="button run-stop" :disabled="stopping || starting" @click="stop()">{{ stopping ? '停止中…' : '停止' }}</button></div></div>
        <p v-if="runScope" class="run-scope">{{ runScope.entry_path }} · 项目 {{ runScope.project_id || '未知' }} · 版本 {{ displayedRevision }}<span v-if="runScope.revision_id !== context.revision_id || runScope.project_id !== context.project_id">（其他项目或版本的运行，未关联当前编辑内容）</span></p>
        <details v-if="run?.cwd" class="run-location"><summary>{{ sourceModeName }}</summary><p>工作目录：<code>{{ run.cwd }}</code></p><p>解释器：<code>{{ run.interpreter }}</code></p></details>
        <p v-if="pollError" class="run-warning" role="status">{{ pollError }}</p>
        <p v-if="run?.message" class="run-help">{{ run.message }}</p>
        <div v-if="diagnosis" class="run-next run-diagnosis">
          <span><strong>排查方向 · {{ diagnosis.category }} {{ diagnosis.name }}</strong><br>{{ diagnosis.hint }}
            <button v-if="diagnosis.location" class="text-button run-error-locate" :disabled="locked" @click="locateRunError">定位 {{ diagnosis.location.path }} · 第 {{ diagnosis.location.line }} 行</button>
          </span>
          <button class="button run-repair" :disabled="locked" @click="draftRepair">写修复需求</button>
        </div>
        <nav class="run-output-tabs" aria-label="程序输出类型"><button :class="{ active: outputTab === 'stdout' }" :aria-pressed="outputTab === 'stdout'" @click="outputTab = 'stdout'">标准输出</button><button :class="{ active: outputTab === 'stderr' }" :aria-pressed="outputTab === 'stderr'" @click="outputTab = 'stderr'">错误输出{{ run?.stderr ? ' · 有内容' : '' }}</button><label><input v-model="followOutput" type="checkbox">跟随输出</label></nav>
        <pre ref="outputElement" class="run-output" :aria-label="outputTab === 'stdout' ? '程序标准输出' : '程序错误输出'">{{ output || (run ? '此输出流暂无内容。' : '点击“运行”后，在这里查看程序输出。') }}</pre>
        <p v-if="run?.truncated" class="run-warning">输出达到显示上限，部分内容已截断。</p><p class="run-help run-output-note">运行输出仅保留在当前后台会话，不写入项目改动日志。</p>
      </section>
    </div>
    <footer class="run-footer"><p>{{ running ? '关闭前请先停止程序，输出会保留到面板关闭。' : '编译与运行均不调用 AI 模型。' }}</p><button v-if="running" class="button" :disabled="stopping || starting" @click="stop(true)">停止并关闭</button><button v-else class="button" :disabled="locked" @click="dismiss">{{ hasDrafts ? '返回编辑器保存' : '关闭' }}</button></footer>
  </dialog>
</template>

<style scoped>
.run-next { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 10px 12px; margin-bottom: 12px; background: #f3f7ef; border: 1px solid #dbe5d2; border-radius: 8px; font-size: 12px; line-height: 1.65; color: #526449; }
.run-next button { flex: none; }
.run-dialog { width: min(1110px, calc(100vw - 40px)); height: min(820px, calc(100vh - 44px)); max-width: none; max-height: none; padding: 0; border: 1px solid #dce5d8; border-radius: 14px; color: #3c4b37; background: #fff; box-shadow: 0 22px 90px #24331e38; }
.run-dialog[open] { display: flex; flex-direction: column; }.run-dialog::backdrop { background: #17241566; backdrop-filter: blur(3px); }.run-heading { display: flex; align-items: flex-start; justify-content: space-between; gap: 20px; padding: 20px 24px 15px; border-bottom: 1px solid #e3eadf; flex: none; }.run-eyebrow { color: #7c9174; font-size: 11px; letter-spacing: .08em; }.run-heading h2 { font-size: 21px; font-weight: 600; margin: 6px 0 7px; }.run-heading p { margin: 0; color: #78846f; font-size: 12px; line-height: 1.7; }.run-close { border: 0; background: none; color: #8b9782; font-size: 25px; padding: 0 5px; }.run-body { flex: 1; min-height: 0; display: grid; grid-template-columns: 310px minmax(0, 1fr); }.run-settings { padding: 17px 20px; background: #fbfcf9; border-right: 1px solid #e3eadf; overflow: auto; }.run-settings > label { display: flex; flex-direction: column; gap: 6px; margin: 0 0 13px; font-size: 12px; color: #526449; }.run-dialog select, .run-dialog textarea, .run-dialog input:not([type=checkbox]) { width: 100%; border: 1px solid #d8e2d2; border-radius: 6px; background: #fff; padding: 8px 9px; font: 12px/1.5 Consolas, 'Microsoft YaHei', monospace; color: #43563b; }.run-dialog textarea { resize: vertical; min-height: 60px; }.run-help { font-size: 11px; line-height: 1.65; color: #829079; margin: 8px 0 12px; }.run-stdin { font-size: 12px; margin: 15px 0; color: #697b5e; }.run-stdin summary { cursor: pointer; margin-bottom: 9px; }.run-settings > .run-timeout { flex-direction: row; align-items: center; justify-content: space-between; margin-top: 17px; }.run-timeout input { max-width: 110px; }.run-actions { display: flex; gap: 9px; margin-top: 16px; }.run-actions > button { flex: 1; }.run-results { display: flex; flex-direction: column; overflow: auto; min-height: 0; padding: 17px 21px 0; min-width: 0; }.run-error,.run-warning { font-size: 12px; line-height: 1.65; padding: 9px 11px; border-radius: 6px; margin: 0 0 12px; white-space: pre-wrap; overflow-wrap: anywhere; }.run-error { background: #fff0ed; color: #a05a4c; }.run-warning { background: #fff7e5; color: #8e7644; }.run-compile-result { flex: none; background: #fcfaf2; border: 1px solid #e7dfc7; padding: 12px; border-radius: 8px; margin-bottom: 17px; max-height: 220px; overflow: auto; }.run-compile-result.passed { background: #f3f8ef; border-color: #d3e2c9; }.run-compile-result > div { display: flex; align-items: center; justify-content: space-between; gap: 8px; }.run-compile-result h3 { font-size: 13px; margin: 0; }.run-compile-result > div span { font-size: 10px; color: #819275; }.run-compile-result ul { list-style: none; margin: 9px 0 0; padding: 0; }.run-compile-result li { display: flex; gap: 9px; align-items: baseline; border-top: 1px solid #e8e5da; padding-top: 8px; margin-top: 8px; font-size: 12px; line-height: 1.5; }.run-compile-result li button { border: 0; background: none; color: #567545; text-decoration: underline; padding: 0; font: 11px Consolas, monospace; flex-shrink: 0; }.run-compile-result li span { overflow-wrap: anywhere; }.run-output-heading { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin: 2px 0 9px; }.run-output-heading h3 { margin: 0; font-size: 14px; }.run-output-heading > div { display: flex; align-items: center; gap: 10px; }.run-output-heading span { font-size: 11px; color: #7a8970; }.run-scope { font: 10px/1.6 Consolas, 'Microsoft YaHei', monospace; color: #8b987f; margin: 0 0 7px; overflow-wrap: anywhere; }.run-location { font-size: 11px; color: #77866c; margin: 5px 0 10px; }.run-location summary { cursor: pointer; }.run-location p { margin: 7px 0; overflow-wrap: anywhere; }.run-output-tabs { display: flex; gap: 5px; align-items: center; border-bottom: 1px solid #dce5d5; flex: none; }.run-output-tabs > button { background: none; border: 0; border-bottom: 2px solid transparent; color: #8c9981; padding: 10px 11px; font-size: 11px; }.run-output-tabs > button.active { color: #456937; border-color: #7b9b68; }.run-output-tabs > label { display: flex; gap: 5px; align-items: center; margin-left: auto; color: #88977d; font-size: 10px; }.run-output-tabs input { margin: 0; }.run-output { flex: 1; min-height: 180px; padding: 14px; margin: 0; border: 1px solid #dce5d5; border-top: 0; border-radius: 0 0 7px 7px; background: #f8faf5; color: #43583a; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; font: 12px/1.7 Consolas, 'Microsoft YaHei', monospace; }.run-output-note { flex: none; margin: 8px 0; }.run-footer { display: flex; justify-content: space-between; align-items: center; gap: 12px; padding: 12px 23px; border-top: 1px solid #dfe8d9; background: #fafcf7; flex: none; }.run-footer p { color: #8a977f; font-size: 11px; margin: 0; }.run-dialog .button { min-height: 33px; padding: 6px 11px; font-size: 12px; }.run-dialog .primary { color: #fff; background: #446a3d; border-color: #446a3d; }.run-dialog .run-stop { color: #9c654a; border-color: #e4cbbd; background: #fff8f3; }.run-dialog button:disabled { opacity: .5; cursor: not-allowed; }.run-dialog button:focus-visible,.run-dialog summary:focus-visible { outline: 2px solid #91a981; outline-offset: 2px; }
.run-output-tabs > label { flex-direction: row; margin-top: 0; margin-bottom: 0; white-space: nowrap; }
@media(max-width: 760px) { .run-dialog { width: calc(100vw - 16px); height: calc(100vh - 16px); }.run-body { grid-template-columns: 1fr; overflow: auto; }.run-settings { border-right: 0; border-bottom: 1px solid #e3eadf; overflow: visible; }.run-results { overflow: visible; min-height: 400px; }.run-output { min-height: 230px; }.run-heading { padding: 16px; }.run-heading p { font-size: 11px; } }
</style>
