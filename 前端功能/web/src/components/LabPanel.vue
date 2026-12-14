<script setup>
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { architectureGraph } from '../lab-graph.js'

const GenerationMetrics = defineAsyncComponent(() => import('./GenerationMetrics.vue'))
const props = defineProps({
  context: { type: Object, required: true }, api: { type: Function, required: true },
  runJob: { type: Function, required: true }, busy: Boolean, jobError: String,
})
const emit = defineEmits(['close', 'locate'])
const tabs = ['架构图', '语义检索', '性能热点', '生成评价']
const dialog = ref(null), tab = ref(0), error = ref(''), working = ref('')
const architecture = shallowRef(null), filter = ref(''), page = ref(1), selected = ref(''), expanded = ref([])
const query = ref(''), model = ref(''), models = shallowRef(null), search = shallowRef(null)
const entry = ref(''), stdin = ref(''), confirm = ref(false), profile = shallowRef(null)
let sequence = 0
const files = computed(() => props.context.files || [])
const locked = computed(() => props.busy || Boolean(working.value))
const dirty = computed(() => Boolean(props.context.drafts?.length))
const graph = computed(() => architectureGraph(architecture.value, filter.value, expanded.value, page.value))
const focus = computed(() => graph.value.nodes.find(item => item.id === selected.value) || graph.value.nodes[0])
const relations = computed(() => {
  if (!focus.value) return []
  const members = new Set(focus.value.members.map(item => item.path))
  return architecture.value.edges.filter(edge => members.has(edge.source) || members.has(edge.target))
})
const warnings = computed(() => [architecture.value, search.value, profile.value][tab.value]?.warnings || [])
const invalidQuery = computed(() => !query.value.trim() || Array.from(query.value.trim()).length > 500)
const profileBlock = computed(() => {
  if (props.context.latest_revision_id !== props.context.revision_id) return '请打开最新版本后再分析性能。'
  if (dirty.value) return '请先保存项目草稿。'
  if (props.context.pendingRequirements) return '请先实现并应用待处理的需求块。'
  if (!files.value.includes(entry.value)) return '请选择当前项目中的入口文件。'
  if (new TextEncoder().encode(stdin.value).length > 65536) return '标准输入最多 64 KiB。'
  return ''
})
function close() { if (!working.value || ['architecture', 'models'].includes(working.value)) emit('close') }
function showTab(index) {
  if (locked.value) return
  tab.value = index; error.value = ''; confirm.value = false
  if (!index && !architecture.value) loadArchitecture()
}
function locate(path, line = 1) {
  if (locked.value || !files.value.includes(path)) return
  emit('locate', { path, line: Math.max(1, Number(line) || 1) })
}
function toggleGroup(group) {
  expanded.value = expanded.value.includes(group) ? expanded.value.filter(value => value !== group) : [...expanded.value, group]
  selected.value = ''; page.value = 1
}
function nodeLabel(value) {
  const letters = Array.from(value)
  return letters.length > 16 ? '…' + letters.slice(-15).join('') : value
}
async function request(kind, handler) {
  const id = ++sequence
  working.value = kind; error.value = ''
  try {
    const result = await handler()
    if (id !== sequence) return
    if (!result || (result.revision_id && result.revision_id !== props.context.revision_id)) throw new Error('结果与当前项目版本不匹配，请重试。')
    if (kind === 'architecture') {
      architecture.value = result
      entry.value = result.nodes.find(item => item.entry)?.path || entry.value
    } else if (kind === 'models') {
      models.value = result.models || []
      if (!models.value.includes(model.value)) model.value = ''
    } else if (kind === 'search') search.value = result
    else profile.value = result
  } catch (reason) { if (id === sequence) error.value = reason.message }
  finally { if (id === sequence) working.value = '' }
}
function loadArchitecture() {
  return request('architecture', () => props.api('/lab/architecture/' + encodeURIComponent(props.context.revision_id)))
}
function listModels() {
  if (!locked.value) return request('models', () => props.api('/ollama/models'))
}
async function runJob(kind, payload) {
  let output = null
  await props.runJob(() => props.api('/lab/' + kind, { method: 'POST', body: JSON.stringify(payload) }), value => { output = value })
  if (!output) throw new Error(props.jobError || '任务未完成，请查看任务记录。')
  if (kind === 'profile' && (output.entry_path !== payload.entry_path || output.revision_id !== payload.revision_id)) {
    throw new Error('性能结果与当前入口或版本不匹配。')
  }
  return output
}
function submitSearch() {
  if (locked.value || invalidQuery.value || (model.value && !models.value?.includes(model.value))) return
  search.value = null
  return request('search', () => runJob('search', { revision_id: props.context.revision_id, query: query.value.trim(), model: model.value }))
}
function requestProfile() {
  if (!locked.value && !profileBlock.value) confirm.value = true
}
function executeProfile() {
  if (locked.value || !confirm.value || profileBlock.value) return
  confirm.value = false; profile.value = null
  return request('profile', () => runJob('profile', { revision_id: props.context.revision_id,
    entry_path: entry.value, stdin: stdin.value, confirmed: true }))
}
function reset() {
  ++sequence
  tab.value = 0; filter.value = ''; page.value = 1; expanded.value = []; selected.value = ''; architecture.value = null
  query.value = ''; model.value = ''; models.value = null; search.value = null
  entry.value = files.value.includes(props.context.active_path) ? props.context.active_path : files.value[0] || ''
  stdin.value = ''; profile.value = null; confirm.value = false
  loadArchitecture()
}
watch([query, model], () => { search.value = null }, { flush: 'sync' })
watch([entry, stdin], () => { profile.value = null; confirm.value = false }, { flush: 'sync' })
watch(filter, () => { page.value = 1; selected.value = '' })
watch(() => props.context.revision_id, reset, { flush: 'sync' })
onMounted(() => { dialog.value?.showModal(); reset() })
onBeforeUnmount(() => { ++sequence; dialog.value?.close() })
</script>

<template>
  <dialog ref="dialog" class="lab-dialog" aria-labelledby="lab-title" @cancel.prevent="close" @keydown.esc.stop.prevent="close">
    <header>
      <h2 id="lab-title">项目实验室</h2>
      <nav class="lab-tabs" aria-label="项目分析工具">
        <button v-for="(name, i) in tabs" :key="name" :disabled="locked" :aria-pressed="tab === i" @click="showTab(i)">{{ name }}</button>
      </nav>
      <button class="text-button lab-close" aria-label="关闭项目实验室" :disabled="['search','profile'].includes(working)" @click="close">×</button>
    </header>
    <div class="lab-body">
      <p v-if="dirty && tab < 2">当前结果依据已保存版本。未保存的草稿可能使行号发生变化。</p>
      <p v-if="working" role="status">正在{{ { architecture: '读取架构图', models: '读取本机模型', search: '检索项目', profile: '执行性能分析' }[working] }}…</p>
      <p v-if="error" class="lab-warning" role="alert">{{ error }} <button v-if="!tab && !architecture" class="text-button" @click="loadArchitecture">重试</button></p>
      <p v-for="(warning, index) in warnings" :key="index" class="lab-warning">{{ warning }}</p>
      <template v-if="!tab && architecture">
        <div class="lab-row">
          <input v-model="filter" class="architecture-filter" type="search" placeholder="按目录或文件路径搜索" aria-label="搜索架构图">
          <span>{{ architecture.nodes.length }} 个文件 · {{ architecture.edges.length }} 条静态关系</span>
          <button v-if="expanded.length" class="text-button" @click="expanded = []; page = 1; selected = ''">按目录聚合</button>
        </div>
        <p>箭头从使用方指向依赖方。实线表示存在静态调用，虚线表示仅有导入。入口按 __main__ 判断，动态调用可能遗漏。</p>
        <div v-if="focus" class="architecture-layout">
          <section class="graph-canvas">
            <svg class="architecture-graph" :viewBox="'0 0 750 ' + graph.height" aria-label="静态模块关系">
              <defs><marker id="lab-arrow" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto"><path d="M0 0 L8 4 L0 8 Z" fill="#517a74"/></marker></defs>
              <path v-for="(edge,i) in graph.edges" :key="i" class="graph-edge" :d="edge.d" :stroke-dasharray="edge.calls ? null : '5 4'"
                :opacity="edge.source === focus || edge.target === focus ? 1 : 0.45" marker-end="url(#lab-arrow)">
                <title>{{ edge.source.name }} → {{ edge.target.name }} · {{ edge.calls }} 次调用 · {{ edge.imports }} 处导入</title>
              </path>
              <g v-for="node in graph.nodes" :key="node.id" class="graph-node" :class="{ chosen: focus === node }"
                :transform="'translate(' + node.x + ' ' + node.y + ')'" role="button" :aria-label="node.name" :aria-pressed="node === focus" tabindex="0"
                @click="selected = node.id" @keydown.enter.prevent="selected = node.id" @keydown.space.prevent="selected = node.id">
                <title>{{ node.name }}</title>
                <rect x="-95" y="-33" width="190" height="66" rx="9"/>
                <text text-anchor="middle" y="-4">{{ nodeLabel(node.name) }}</text>
                <text class="graph-caption" text-anchor="middle" y="17">{{ node.entry ? '入口 · ' : '' }}{{ node.grouped ? node.members.length + ' 个文件' : '文件' }} · {{ node.symbols }} 个符号</text>
              </g>
            </svg>
            <div class="lab-row graph-footer">
              <span>本页显示 {{ graph.nodes.length }} / {{ graph.total }} 个节点 · {{ graph.edges.length }} / {{ graph.allEdges }} 条聚合关系</span>
              <template v-if="graph.pages > 1">
                <button class="button" :disabled="graph.page <= 1" @click="page--; selected = ''">上一页</button>
                <span>{{ graph.page }} / {{ graph.pages }}</span>
                <button class="button" :disabled="graph.page >= graph.pages" @click="page++; selected = ''">下一页</button>
              </template>
            </div>
          </section>
          <section class="graph-details">
            <h3>{{ focus.name }}</h3>
            <button v-if="focus.grouped" class="text-button expand-group" @click="toggleGroup(focus.group)">展开目录</button>
            <div class="architecture-files">
              <button v-for="file in focus.members" :key="file.path" @click="locate(file.path)">{{ file.path }}{{ file.entry ? ' · 入口' : '' }} ↗</button>
            </div>
            <h3>直接关系 · {{ relations.length }}</h3>
            <p v-for="(edge, index) in relations" :key="index">{{ edge.source }} → {{ edge.target }}<br>{{ edge.calls }} 次调用 · {{ edge.imports }} 处导入</p>
          </section>
        </div>
        <p v-else>没有匹配的文件。</p>
      </template>
      <section v-if="tab === 1">
        <h3>语义检索</h3>
        <p>默认在本机用关键词、中英同义词和代码结构查找。可选用已安装的 Ollama 嵌入模型。</p>
        <div class="lab-row">
          <button class="button semantic-model-load" :disabled="locked" @click="listModels">读取本机模型</button>
          <select v-model="model" class="semantic-model" aria-label="选择检索模型" :disabled="locked">
            <option value="">本机概念检索</option>
            <option v-for="name in models" :key="name" :value="name">{{ name }}</option>
          </select>
          <span v-if="models && !models.length">未找到已安装的模型。</span>
        </div>
        <p v-if="model" class="lab-warning">点击检索后，将向本机 127.0.0.1:11434 发送脱敏查询及最多 48 项路径、符号名和职责摘要。摘要可能包含文档字符串。</p>
        <form class="lab-row" @submit.prevent="submitSearch">
          <input v-model="query" class="semantic-query" type="search" aria-label="语义检索内容" :disabled="locked" placeholder="例如，哪里处理了用户登录和身份验证？">
          <button class="button primary semantic-submit" :disabled="locked || invalidQuery">检索</button>
        </form>
        <p v-if="query.trim() && invalidQuery" class="lab-warning">查询最多 500 字。</p>
        <template v-if="search">
          <p>{{ search.mode === 'embedding' ? '本机向量检索' : '本机概念检索' }} · {{ search.results.length }} 条结果</p>
          <button v-for="(hit,index) in search.results" :key="index" class="lab-result semantic-result" @click="locate(hit.path, hit.line)">
            <strong>{{ hit.name }} · {{ hit.path }}:{{ hit.line }}</strong>
            <span>相关分 {{ Number(hit.score).toFixed(3) }}</span><small>{{ hit.reason }}</small>
          </button>
        </template>
      </section>
      <section v-if="tab === 2">
        <h3>性能热点</h3>
        <p>仅使用内置 Python 和项目中 .py 文件的临时副本，单次限时 10 秒。程序输出不会保存。</p>
        <div class="lab-row">
          <label for="lab-entry-path">入口文件</label>
          <select id="lab-entry-path" v-model="entry" class="profile-entry" :disabled="locked">
            <option v-for="file in files" :key="file" :value="file">{{ file }}</option>
          </select>
        </div>
        <textarea v-model="stdin" class="profile-stdin" aria-label="性能分析标准输入" :disabled="locked" rows="3" placeholder="可选的标准输入，最多 64 KiB"></textarea>
        <p v-if="profileBlock" class="lab-warning">{{ profileBlock }}</p>
        <div v-if="confirm" class="lab-row lab-warning" role="alert">
          <span>将以本机用户权限执行代码，可读写文件、访问网络，未提供沙箱。确认信任该项目后再执行。</span>
          <button class="button" @click="confirm = false">取消</button>
          <button class="button primary profile-confirm" :disabled="locked || !!profileBlock" @click="executeProfile">确认执行</button>
        </div>
        <button v-else class="button primary profile-run" :disabled="locked || !!profileBlock" @click="requestProfile">分析性能</button>
        <template v-if="profile">
          <h3>本次耗时 {{ profile.elapsed_ms }} 毫秒 · {{ profile.hotspots.length }} 个热点</h3>
          <p>按自身耗时排列，最多显示 50 项。累计耗时包含被调用函数，可能重复计算。单次测量会受输入和运行环境影响。</p>
          <table><thead><tr><th>函数与位置</th><th>调用次数</th><th>自身耗时（毫秒）</th><th>累计耗时（毫秒）</th></tr></thead>
            <tbody><tr v-for="(row,index) in profile.hotspots" :key="index">
              <td><button class="text-button profile-hotspot" @click="locate(row.path,row.line)">{{ row.name }} · {{ row.path }}:{{ row.line }}</button></td>
              <td>{{ row.calls }}</td><td>{{ row.self_ms }}</td><td>{{ row.total_ms }}</td>
            </tr></tbody>
          </table>
        </template>
      </section>
      <GenerationMetrics v-if="tab === 3" :api="api" :revision-id="context.revision_id"/>
    </div>
  </dialog>
</template>

<style scoped>
.lab-dialog { width: min(1100px, calc(100vw - 36px)); height: min(740px, calc(100dvh - 40px)); max-height: none; padding: 0; margin: auto; color: var(--ink); border: 1px solid var(--line); border-radius: 14px; background: white; font-size: 13px; }
.lab-dialog[open] { display: flex; flex-direction: column; }
.lab-dialog::backdrop { background: #17211f66; }
header, .lab-row, .lab-tabs { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
header { padding: 15px 22px; border-bottom: 1px solid var(--line); gap: 18px; }
h2 { font-size: 18px; margin: 0; }
h3 { font-size: 15px; margin: 18px 0 10px; }
.lab-tabs { gap: 4px; background: #f3f5ef; border-radius: 7px; padding: 3px; }
.lab-tabs button { padding: 7px 12px; border-radius: 6px; color: #566155; }
.lab-tabs button[aria-pressed=true] { color: #294c3c; background: white; box-shadow: 0 1px 4px #2a401929; }
.lab-close { margin-left: auto; font-size: 23px; }
.lab-body { padding: 8px 22px 22px; overflow: auto; min-height: 0; }
.lab-row { margin: 12px 0; }
.lab-body input, .lab-body select, .lab-body textarea { padding: 8px 11px; font: inherit; border: 1px solid #d7ded3; border-radius: 7px; min-width: 0; max-width: 100%; }
.architecture-filter { width: min(300px, 100%); }
.lab-body .semantic-query, .lab-warning span { flex: 1; }
.lab-body .profile-stdin { width: 100%; margin: 4px 0 12px; }
p, .graph-footer { color: #62705f; line-height: 1.7; font-size: 12px; }
.lab-warning { color: #90572b; padding: 10px 13px; border-radius: 7px; background: #fff6e8; line-height: 1.65; }
.architecture-layout { display: grid; grid-template-columns: minmax(0, 1fr) 255px; align-items: start; gap: 16px; }
.graph-canvas, .graph-details { min-width: 0; border: 1px solid #e0e5dc; border-radius: 10px; overflow: auto; background: #fafbf8; }
.architecture-graph { display: block; width: 100%; min-width: 600px; }
.graph-edge { stroke: #517a74; stroke-width: 2; fill: none; }
.graph-node { cursor: pointer; }
.graph-node rect { stroke: #cbd7c9; fill: white; }
.graph-node text { font-weight: 600; fill: #2d4a38; }
.graph-node .graph-caption { font-size: 11px; font-weight: 400; fill: #627b64; }
.graph-node.chosen rect, .graph-node:focus rect { stroke: #4d8062; fill: #eaf4e9; stroke-width: 2; }
.graph-footer { padding: 0 14px; justify-content: center; }
.graph-details { max-height: 460px; padding: 0 15px; overflow-wrap: anywhere; }
.architecture-files button { display: block; padding: 9px 0; font: inherit; text-align: left; color: #276846; }
.lab-result { display: grid; grid-template-columns: 1fr auto; gap: 6px; width: 100%; text-align: left; padding: 14px 10px; border-bottom: 1px solid var(--line); overflow-wrap: anywhere; }
.lab-result:hover, .lab-result:focus-visible { background: #f4f8f2; }
.lab-result small { grid-column: 1 / -1; font-size: 12px; color: var(--muted); }
table { width: 100%; border-collapse: collapse; font-size: 12px; }
th, td { text-align: right; padding: 10px 7px; border-bottom: 1px solid var(--line); }
th:first-child, td:first-child, .profile-hotspot { text-align: left; overflow-wrap: anywhere; }
@media (max-width: 950px) { .architecture-layout { grid-template-columns: minmax(0, 1fr); } .graph-details { max-height: 270px; } }
</style>
