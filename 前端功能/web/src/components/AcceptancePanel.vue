<script setup>
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { displayDate } from '../utils.js'

const props = defineProps({
  context: { type: Object, required: true }, api: { type: Function, required: true },
  runJob: { type: Function, required: true }, busy: Boolean, jobError: String,
})
const emit = defineEmits(['close', 'repair'])
const dialog = ref(null), loading = ref(false), working = ref(false), error = ref(''), confirmation = ref('')
const suggestions = shallowRef([]), suites = shallowRef([]), runs = shallowRef([])
const cases = ref([]), suiteId = ref(''), modified = ref(false), ready = ref(false)
let sequence = 0
const locked = computed(() => props.busy || loading.value || working.value)
const paths = computed(() => props.context.files || [])
const blocked = computed(() => {
  if (props.context.revision_id !== props.context.latest_revision_id) return '历史版本仅供查看。请打开最新版本后验收。'
  if (props.context.drafts?.length) return '请先保存项目草稿，验收只针对已保存的版本。'
  if (!paths.value.length) return '请先添加 Python 文件。'
  return ''
})
const suite = computed(() => suites.value.find(row => row.id === suiteId.value))
const current = computed(() => suite.value?.cases || cases.value)
const history = computed(() => runs.value.filter(row => row.suite_id === suiteId.value))
const latest = computed(() => history.value.find(row => row.revision_id === props.context.revision_id))
const previous = computed(() => history.value.find(row => row.revision_id !== props.context.revision_id))
const validation = computed(() => {
  if (!current.value.length || current.value.length > 10) return '每套需包含 1 至 10 条用例。'
  for (const [index, item] of current.value.entries()) {
    const label = '用例 ' + (index + 1) + ' · '
    if (!paths.value.includes(item.path)) return label + '请选择当前版本中的 Python 文件。'
    if (item.mode === 'function' && (!/^[_\p{ID_Start}][\p{ID_Continue}]*$/u.test(item.function) ||
      item.function.startsWith('__') || Array.from(item.function).length > 128)) return label + '请填写一个合法的顶层函数名，不能以双下划线开头。'
    if (Array.from(item.input).length > 2000 || Array.from(item.expected).length > 2000) return label + '输入和预期各限 2000 字。'
  }
  return ''
})
const post = (route, body) => props.api('/acceptance/' + route, { method: 'POST', body: JSON.stringify(body) })
function addCase() {
  if (cases.value.length >= 10 || suite.value || locked.value) return
  const path = paths.value.includes(props.context.active_path) ? props.context.active_path : paths.value[0] || ''
  cases.value.push({ mode: 'stdio', path, function: '', input: '', expected: '' })
  modified.value = true
}
function edit(rows) {
  cases.value = rows.slice(0, 10).map(item => ({ ...item }))
  suiteId.value = ''; confirmation.value = ''; error.value = ''
  if (!cases.value.length) addCase()
  modified.value = false
}
function choose(id) {
  if (locked.value) return
  suiteId.value = id; confirmation.value = ''; error.value = ''
}
async function load() {
  const request = ++sequence, id = props.context.revision_id
  loading.value = true; working.value = false; ready.value = false; confirmation.value = ''; error.value = ''
  suites.value = []; runs.value = []; cases.value = []; suiteId.value = ''; modified.value = false
  try {
    const result = await props.api('/acceptance/' + encodeURIComponent(id))
    if (request !== sequence) return
    if (result.revision_id !== id) throw new Error('验收记录与当前版本不匹配，请重新读取。')
    suggestions.value = result.suggestions || []; suites.value = result.suites || []; runs.value = result.runs || []
    loading.value = false
    edit(suggestions.value)
    suiteId.value = suites.value[0]?.id || ''
    ready.value = true
  } catch (e) { if (request === sequence) error.value = e.message }
  finally { if (request === sequence) loading.value = false }
}
async function confirmCases() {
  if (locked.value || !ready.value || suite.value || blocked.value || validation.value) return
  const request = ++sequence, revision_id = props.context.revision_id
  working.value = true; error.value = ''
  try {
    const data = cases.value.map(item => ({ mode: item.mode, path: item.path, function: item.mode === 'function' ? item.function : '',
      input: item.input, expected: item.expected }))
    const saved = await post('confirm', { revision_id, cases: data })
    if (request !== sequence) return
    if (!saved.id || saved.revision_id !== revision_id) throw new Error('验收套件版本不匹配，请重新打开。')
    suites.value = [saved, ...suites.value]; suiteId.value = saved.id
    modified.value = false
  } catch (e) { if (request === sequence) error.value = e.message }
  finally { if (request === sequence) working.value = false }
}
function requestRun() {
  if (suite.value && !locked.value && !blocked.value && !validation.value) confirmation.value = 'run'
}
async function execute() {
  if (confirmation.value !== 'run' || !suite.value || locked.value || blocked.value || validation.value) return
  const revision_id = props.context.revision_id, suite_id = suite.value.id, request = ++sequence
  confirmation.value = ''; working.value = true; error.value = ''
  let completed = false
  try {
    await props.runJob(() => post('run', { revision_id, suite_id, confirmed: true }), result => {
      if (request !== sequence) return
      if (result.revision_id !== revision_id || result.suite_id !== suite_id || result.results?.length !== suite.value.cases.length) {
        throw new Error('验收结果与本次版本或用例不匹配。')
      }
      const previousRun = result.previous?.suite_id === suite_id ? [result.previous] : []
      runs.value = [result, ...previousRun, ...runs.value]
      completed = true
    })
    if (!completed && request === sequence) error.value = props.jobError || '验收没有完成，请查看任务记录。'
  } catch (e) { if (request === sequence) error.value = e.message }
  finally { if (request === sequence) working.value = false }
}
function repair(index) {
  const result = latest.value?.results[index], item = suite.value?.cases[index]
  if (locked.value || blocked.value || !item || !paths.value.includes(item.path) || !result || result.passed) return
  const show = text => JSON.stringify(String(text ?? '')).slice(0, 1400)
  const description = [
    `请修复${item.mode === 'function' ? '函数 ' + item.function : '标准输入输出'}的验收失败。保留已确认的用例和预期。`,
    '输入 ' + show(item.input), '预期 ' + show(item.expected), '实际 ' + show(result.actual),
    result.error && '错误 ' + show(result.error), '请同时检查空输入、边界值及异常分支，避免影响原有通过的用例。',
  ].filter(Boolean).join('\n')
  emit('repair', { path: item.path, description, kind: 'acceptance', revisionId: latest.value.revision_id })
}
function close() {
  if (working.value) return
  if (modified.value) confirmation.value = 'discard'
  else emit('close')
}
watch(() => props.context.revision_id, load, { flush: 'sync' })
onMounted(() => { dialog.value?.showModal(); load() })
onBeforeUnmount(() => { ++sequence; dialog.value?.close() })
</script>

<template>
  <dialog ref="dialog" class="acceptance-dialog" aria-labelledby="acceptance-title" @cancel.prevent="close" @keydown.esc.stop.prevent="close">
    <header><h2 id="acceptance-title">验收测试</h2><button class="text-button acceptance-close" aria-label="关闭验收测试" :disabled="working" @click="close">×</button></header>
    <main>
      <p v-if="loading">正在读取验收记录…</p>
      <p v-if="error" role="alert" class="bad">{{ error }} <button v-if="!ready" class="text-button" @click="load">重新读取</button></p>
      <template v-if="ready">
        <div class="suite-row">
          <select class="suite-picker" aria-label="验收套件" :value="suiteId" :disabled="locked" @change="choose($event.target.value)">
            <option value="">编辑未确认用例</option>
            <option v-for="(row, i) in suites" :key="row.id" :value="row.id">套件 {{ suites.length - i }} · {{ row.cases.length }} 条 · {{ displayDate(row.created_at) }}</option>
          </select>
          <button v-if="suite && !blocked" class="button" :disabled="locked || modified" @click="edit(suite.cases)">复制为新套件</button>
        </div>
        <p v-if="blocked" class="bad">{{ blocked }}</p>
        <p v-if="suite">已确认的输入和预期固定不变，可在项目新版本重复运行。</p>
        <p v-else>{{ suggestions.length ? '请核对从需求中提取的建议用例，按需修改。' : '请填写输入和期望输出。' }}确认只在本机保存用例，请勿填入敏感信息。</p>
        <p v-if="latest" class="run-summary" role="status">当前版本 {{ latest.revision_id.slice(0, 8) }} · 通过 {{ latest.passed }} / {{ latest.total }} · {{ displayDate(latest.created_at) }}</p>
        <p v-if="previous" class="acceptance-previous">同套件其他版本 {{ previous.revision_id.slice(0, 8) }} · 通过 {{ previous.passed }} / {{ previous.total }}</p>
        <article v-for="(item, index) in current" :key="suiteId + ':' + index" class="acceptance-case" @input="modified = true">
          <div class="case-head">
            <strong>用例 {{ index + 1 }}</strong>
            <template v-if="!suite">
              <select v-model="item.mode" class="case-mode" aria-label="验收方式" :disabled="locked"><option value="stdio">控制台</option><option value="function">函数</option></select>
              <select v-model="item.path" class="case-path" aria-label="验收文件" :disabled="locked"><option v-for="path in paths" :key="path" :value="path">{{ path }}</option></select>
              <input v-if="item.mode === 'function'" v-model.trim="item.function" aria-label="验收函数名" class="case-function" :disabled="locked" placeholder="函数名">
              <button class="text-button case-remove" :disabled="locked" @click="cases.splice(index, 1); modified = true">删除</button>
            </template>
            <span v-else>{{ item.path }} · {{ item.mode === 'function' ? item.function + '()' : '控制台' }}</span>
          </div>
          <p v-if="!suite && item.mode === 'function'">JSON 数组按位置传参，[] 不传参，[[1,2]] 传入一个列表。非 JSON 文本作为单个字符串。仅比较返回值，预期字符串直接填写，其他类型填写 JSON。</p>
          <div class="case-fields">
            <label>输入<textarea v-model="item.input" class="case-input" :readonly="Boolean(suite) || locked" rows="2"></textarea></label>
            <label>预期{{ item.mode === 'function' ? '返回值' : '输出' }}<textarea v-model="item.expected" class="case-expected" :readonly="Boolean(suite) || locked" rows="2"></textarea></label>
          </div>
          <div v-if="latest" class="acceptance-result" :class="latest.results[index].passed ? 'good' : 'bad'">
            <strong>{{ latest.results[index].passed ? '通过' : '失败' }}</strong>
            <span v-if="previous"> · 其他版本{{ previous.results[index].passed ? '通过' : '失败' }}</span>
            <pre>实际 {{ latest.results[index].actual || '（空）' }}</pre>
            <pre v-if="latest.results[index].error">{{ latest.results[index].error }}</pre>
            <button v-if="!latest.results[index].passed && !blocked" class="button acceptance-repair" :disabled="locked" @click="repair(index)">写修复需求</button>
          </div>
        </article>
        <button v-if="!suite" class="button case-add" :disabled="locked || cases.length >= 10" @click="addCase">添加用例</button>
        <p>每套最多 10 条。输入和预期各限 2000 字。字符串忽略末尾换行，保留空格。实际输出最多显示 2000 字。</p>
        <p v-if="validation" class="bad">{{ validation }}</p>
      </template>
    </main>
    <footer v-if="confirmation">
      <span>{{ confirmation === 'run' ? '将以本机用户权限执行项目代码，可读写文件和访问网络。每例使用独立的 .py 副本和内置标准库 Python，限时 3 秒，未提供沙箱。仅运行可信代码。' : '放弃尚未确认的用例修改？' }}</span>
      <button class="button" @click="confirmation = ''">取消</button>
      <button v-if="confirmation === 'run'" class="button primary acceptance-run-confirm" :disabled="locked || !!blocked || !!validation" @click="execute">确认执行</button>
      <button v-else class="button" @click="emit('close')">放弃并关闭</button>
    </footer>
    <footer v-else-if="ready">
      <span>{{ working ? '处理中，请稍候…' : '本地验收不会调用 AI 模型。' }}</span>
      <button v-if="!suite" class="button primary acceptance-confirm" :disabled="locked || !!blocked || !!validation" @click="confirmCases">确认用例</button>
      <button v-else class="button primary acceptance-run" :disabled="locked || !!blocked || !!validation" @click="requestRun">运行验收</button>
    </footer>
  </dialog>
</template>

<style scoped>
.acceptance-dialog { width: min(800px, calc(100vw - 36px)); max-height: calc(100dvh - 40px); padding: 0; margin: auto; color: var(--ink); border: 1px solid var(--line); border-radius: 14px; background: white; font-size: 13px; }
.acceptance-dialog[open] { display: flex; flex-direction: column; }
.acceptance-dialog::backdrop { background: #17211f66; }
main { padding: 0 22px 15px; overflow: auto; min-height: 0; }
header, footer, .suite-row, .case-head { display: flex; align-items: center; gap: 9px; }
header, footer { justify-content: space-between; padding: 15px 22px; border-bottom: 1px solid var(--line); }
h2 { font-size: 18px; margin: 0; }
.acceptance-close { font-size: 22px; }
.suite-row, .case-head { flex-wrap: wrap; margin: 12px 0; }
article { border: 1px solid var(--line); margin: 10px 0; padding: 0 14px 12px; border-radius: 9px; background: #fafbf8; }
.acceptance-dialog select, .acceptance-dialog input, .acceptance-dialog textarea { min-width: 0; max-width: 100%; border-radius: 6px; border: 1px solid var(--line); background: white; padding: 7px; font-size: 12px; }
.case-path, .suite-picker { flex: 1; }
.case-function { flex: 0 1 170px; }
.case-fields { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.case-fields textarea { width: 100%; margin-top: 5px; font: 13px/1.55 Consolas, 'Microsoft YaHei', monospace; }
.case-fields textarea[readonly] { background: #f4f5f2; }
p, footer { font-size: 12px; color: var(--muted); line-height: 1.65; }
footer { border-top: 1px solid var(--line); border-bottom: 0; }
footer span { flex: 1; }
.run-summary, .good { color: #386641; }
.bad { color: #9b4934; }
.acceptance-result { margin-top: 10px; }
pre, .case-head span { white-space: pre-wrap; overflow-wrap: anywhere; }
pre { max-height: 120px; overflow: auto; margin: 6px 0; }
</style>
