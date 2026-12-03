<script setup>
import { computed, ref, watch } from 'vue'

const props = defineProps({
  api: { type: Function, required: true },
  projectId: { type: String, default: '' },
  refreshKey: { type: Number, default: 0 },
  busy: Boolean,
})
defineEmits(['open'])
const events = ref([]), cursor = ref(null), loading = ref(false), error = ref('')
let request = 0
const kinds = { create_project: '创建', import: '导入', edit: '编辑', remove: '删除', revision: '版本', generation: '生成', review: '审查', evidence: '证据', verification: '核查' }
const evidenceStates = { passed: '通过', failed: '失败', not_run: '未运行' }
const stepStates = { done: '已完成', completed: '已完成', pending: '待执行', running: '执行中', blocked: '等待处理', interrupted: '已中断', uncertain: '结果待核对', passed: '通过', failed: '失败', not_run: '未检查', skipped: '跳过' }
const dateFormat = new Intl.DateTimeFormat('zh-CN', { year: 'numeric', month: 'long', day: 'numeric' })
const timeFormat = new Intl.DateTimeFormat('zh-CN', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })
const days = computed(() => {
  const groups = new Map()
  for (const event of events.value) {
    const date = new Date(event.created_at)
    const label = dateFormat.format(date)
    if (!groups.has(label)) groups.set(label, { label, entries: [], counts: {} })
    const day = groups.get(label)
    day.entries.push({ ...event, time: timeFormat.format(date), context: eventContext(event) })
    day.counts[event.kind] = (day.counts[event.kind] || 0) + 1
  }
  return [...groups.values()]
})
function eventContext(event) {
  if (event.kind === 'generation') return `${event.requirement_count} 个需求` + (Array.isArray(event.changed_paths) ? ` · ${event.changed_paths.length} 个改动文件` : ' · 文件明细未记录')
  if (event.path && ['edit', 'import', 'remove'].includes(event.kind)) return event.path.split(/[\\/]/).at(-1)
  if (event.kind === 'review') {
    const count = event.finding_count == null ? '' : `${event.finding_count} 条意见`
    return [event.model, count].filter(Boolean).join(' · ')
  }
  if (event.kind === 'evidence' && event.lab_events?.length && event.detail) {
    const firstSentence = event.detail.trim().split(/[。！？\r\n]|[.!?](?:\s|$)/u, 1)[0]
    return firstSentence.length > 60 ? firstSentence.slice(0, 59) + '…' : firstSentence
  }
  return ''
}
function actionLabel(event) {
  if (event.kind === 'generation') return '打开应用后的版本'
  if (event.evidence_id) return '打开证据记录'
  if (event.kind === 'remove') return '打开删除后的版本'
  if (event.review_id) return event.kind === 'verification' ? '打开核查意见' : '打开审查报告'
  return event.path ? '打开该版文件' : '打开代码版本'
}
function simulationTime(minutes) {
  const elapsed = 9 * 60 + minutes
  const day = Math.floor(elapsed / 1440) + 1
  const hour = String(Math.floor(elapsed / 60) % 24).padStart(2, '0')
  const minute = String(elapsed % 60).padStart(2, '0')
  return `第 ${day} 天 ${hour}:${minute}`
}
async function load(append = false) {
  if (append && (loading.value || !cursor.value)) return
  const current = ++request
  error.value = ''
  if (!props.projectId) { loading.value = false; return }
  loading.value = true
  const query = new URLSearchParams({ limit: '50' })
  if (append) query.set('cursor', cursor.value)
  try {
    const data = await props.api(`/projects/${encodeURIComponent(props.projectId)}/journal?${query}`)
    if (current !== request) return
    events.value = append ? [...events.value, ...data.events] : data.events
    cursor.value = data.next_cursor
  } catch (reason) {
    if (current === request) error.value = reason.message
  } finally {
    if (current === request) loading.value = false
  }
}
watch(() => [props.projectId, props.refreshKey], ([project], previous) => {
  if (!previous || previous[0] !== project) { events.value = []; cursor.value = null }
  load()
}, { immediate: true, flush: 'sync' })
</script>

<template>
  <section class="review-journal" aria-label="项目审查日记" :aria-busy="loading">
    <p v-if="!projectId" class="journal-message">打开项目即可查看它的审查日记。</p>
    <template v-else>
      <header class="journal-tools"><span>已显示 {{ events.length }} 条记录</span><button class="text-button" :disabled="loading" @click="load()">刷新</button></header>
      <p v-if="error" class="journal-message" role="alert">{{ error }}</p>
      <p v-else-if="!events.length" class="journal-message">{{ loading ? '正在读取日记…' : '这个项目还没有审查记录。' }}</p>
      <details v-for="(day, index) in days" :key="day.label" :open="index === 0" class="journal-day">
        <summary class="journal-day-heading">
          <strong>{{ day.label }}</strong><span v-for="(count, kind) in day.counts" :key="kind">{{ kinds[kind] }} {{ count }}</span>
        </summary>
        <details v-for="event in day.entries" :key="event.id" class="journal-event" :data-kind="event.kind">
          <summary><time :datetime="event.created_at">{{ event.time }}</time><span class="journal-kind">{{ kinds[event.kind] }}</span><strong>{{ event.title }}</strong><span v-if="event.context" class="journal-context">{{ event.context }}</span></summary>
          <div class="journal-detail">
            <p v-if="event.detail && event.kind !== 'review'">{{ event.detail }}</p>
            <div class="journal-meta"><span v-if="event.revision_id">版本 <code>{{ event.revision_id.slice(0, 8) }}</code></span><span v-if="event.model">{{ event.model }}</span><span v-if="event.finding_count != null">{{ event.finding_count }} 条意见</span><span v-if="event.status && evidenceStates[event.status]">{{ evidenceStates[event.status] }}</span><span v-if="event.match_status">{{ event.match_status === 'matched' ? '版本匹配' : '版本不匹配' }}</span></div>
            <div v-if="event.kind === 'generation'" class="journal-generation">
              <p>{{ event.mode === 'demo' ? '本地固定示例' : '需求代码生成' }} · {{ event.requirement_count }} 个需求</p>
              <p v-if="event.changed_paths?.length">改动文件：{{ event.changed_paths.join('、') }}</p>
              <ol v-if="event.requirements?.length"><li v-for="requirement in event.requirements" :key="requirement.id"><code>{{ requirement.path }}:{{ requirement.start_line }}</code> {{ requirement.text }}</li></ol>
              <p v-if="event.checked === 'python-compile-only'">已做 Python 编译检查，未运行项目测试。</p>
              <button v-if="event.source_revision_id" class="text-button" :disabled="busy" @click="$emit('open', { kind: 'revision', revision_id: event.source_revision_id }, projectId)">打开生成前的版本</button>
            </div>
            <div v-if="event.lab_events?.length" class="journal-lab">
              <strong>虚拟员工 · 实验时间</strong>
              <ol><li v-for="(step, index) in event.lab_events" :key="index">
                <span v-if="step.sim_minute != null">{{ simulationTime(step.sim_minute) }}</span>
                <b>{{ step.actor }}</b> {{ step.title }} <small v-if="step.status">{{ stepStates[step.status] || step.status }}</small>
                <p v-if="step.detail">{{ step.detail }}</p>
              </li></ol>
            </div>
            <button v-if="event.revision_id" class="text-button" :disabled="busy" @click="$emit('open', event, projectId)">{{ actionLabel(event) }} ↗</button>
          </div>
        </details>
      </details>
      <button v-if="cursor" class="text-button journal-more" :disabled="loading" @click="load(true)">{{ loading ? '正在读取…' : '加载更早的记录' }}</button>
    </template>
  </section>
</template>

<style scoped>
.review-journal { padding: 8px 16px 12px; font-size: 12px; color: var(--ink, #30362f); }
.journal-tools, .journal-meta { display: flex; align-items: baseline; flex-wrap: wrap; gap: 4px 12px; }
.journal-tools { justify-content: space-between; color: #626861; }
.journal-day-heading { padding: 8px 0 4px; color: #666c66; font-size: 11px; cursor: pointer; }
.journal-day-heading span { display: inline-block; margin-left: 12px; }
.journal-day-heading strong { color: #303b35; font-size: 13px; }
.journal-day + .journal-day { margin-top: 8px; border-top: 1px solid var(--line); }
.journal-event { margin: 0; }
.journal-event summary { padding: 5px 0; cursor: pointer; overflow-wrap: anywhere; }
.journal-event time { color: #646a65; font-variant-numeric: tabular-nums; }
.journal-kind { display: inline-block; margin: 0 9px; padding: 1px 5px; background: #eef2ef; color: #365e53; border-radius: 4px; font-size: 11px; }
.journal-event[data-kind="evidence"] .journal-kind { background: #eef1f7; color: #475b76; }
.journal-event summary strong { font-weight: 550; }
.journal-context { display: inline-block; max-width: calc(100% - 8px); margin-inline-start: 8px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; vertical-align: bottom; color: #626861; }
.journal-detail { margin: 0 0 6px 15px; border-left: 2px solid #dee6df; padding: 2px 0 2px 12px; overflow-wrap: anywhere; }
.journal-detail p, .journal-message { margin: 3px 0 6px; }
.journal-meta, .journal-lab small { color: #646a65; font-size: 11px; }
.journal-detail .text-button, .journal-more { margin-top: 5px; }
.journal-lab { margin: 8px 0; }
.journal-lab ol { margin: 6px 0; padding-inline-start: 24px; }
.journal-lab li { margin: 4px 0; }
.journal-lab li span { color: #626861; margin-right: 6px; }
</style>
