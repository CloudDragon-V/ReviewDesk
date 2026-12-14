<script setup>
import { computed, ref, watch } from 'vue'

const props = defineProps({ api: { type: Function, required: true }, revisionId: { type: String, required: true } })
const report = ref(null), error = ref(''), task = ref(''), mode = ref('all')
let sequence = 0
async function refresh() {
  const id = ++sequence
  error.value = ''; report.value = null
  try {
    const data = await props.api('/lab/metrics/' + encodeURIComponent(props.revisionId))
    if (id === sequence && data.revision_id === props.revisionId) report.value = data
  } catch (e) { if (id === sequence) error.value = e.message }
}
watch(() => props.revisionId, () => { task.value = ''; mode.value = 'all'; refresh() }, { immediate: true })
const records = computed(() => (report.value?.attempts || []).filter(row =>
  (!task.value || row.task === task.value) && (mode.value === 'all' || mode.value === row.mode)))
const stages = { proposal: '已生成', request: '请求未完成', validation: '补丁未通过', compile: '编译失败', checks: '检查未完成' }
const sum = (rows, key) => rows.reduce((n, row) => n + row[key], 0)
const ratio = (a, b) => b ? a + ' / ' + b : '暂无样本'
const effect = computed(() => {
  const all = records.value, checked = all.filter(row => row.compiled != null)
  const applied = all.filter(row => row.version), tested = applied.filter(row => row.tests).map(row => row.tests)
  const repeat = tested.filter(row => row.fixed != null)
  const multiple = applied.filter(row => row.files >= 2).map(row => row.tests).filter(Boolean)
  const items = [
    ['形成提案 / 已记录请求', ratio(all.filter(row => row.stage === 'proposal').length, all.length)],
    ['编译通过 / 到达编译', ratio(checked.filter(row => row.compiled).length, checked.length)],
    ['验收通过 / 用例', ratio(sum(tested, 'passed'), sum(tested, 'total'))],
    ['多文件全过 / 已测多文件版本', ratio(multiple.filter(t => t.passed === t.total).length, multiple.length)],
    ['同套件修复 / 退步用例', repeat.length ? sum(repeat, 'fixed') + ' / ' + sum(repeat, 'regressed') : '暂无复测'],
    ['平均生成与检查耗时', all.length ? Math.round(sum(all, 'duration_ms') / all.length) + ' ms' : '暂无样本'],
  ]
  return items
})
const show = row => row.mode === 'demo' ? '固定演示' : row.model || '未知'
function exportReport() {
  // No prompts, source files or user-entered requirements in the export.
  const payload = { project_revision: props.revisionId, exported_at: new Date().toISOString(),
    metrics: effect.value, attempts: records.value.map(({ requirements, ...safe }) => safe) }
  const url = URL.createObjectURL(new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' }))
  const link = document.createElement('a')
  link.href = url; link.download = 'generation-evaluation.json'; link.click()
  setTimeout(() => URL.revokeObjectURL(url), 10000)
}
</script>

<template>
  <section class="generation-metrics-report">
    <div class="metric-bar">
      <h3>自然语言生成评价</h3>
      <select v-model="mode" aria-label="按生成方式筛选">
        <option value="all">全部方式</option><option value="ai">云端</option>
        <option value="ollama">Ollama</option><option value="demo">固定演示</option>
      </select>
      <button v-if="task" class="button" @click="task = ''">取消同任务筛选</button>
      <button class="button" @click="refresh">刷新</button>
      <button class="button export-metrics" :disabled="!records.length" @click="exportReport">导出评价 JSON</button>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-else-if="!report">正在读取本地版本证据…</p>
    <template v-else>
      <p>最近 {{ report.window }} 次请求和 {{ report.window }} 个版本。验收只计每个已应用版本的最后一次结果。耗时不含排队和人工确认。</p>
      <div class="metric-grid">
        <div v-for="[label, value] in effect" :key="label"><span>{{ label }}</span><b>{{ value }}</b></div>
      </div>
      <p v-if="!records.length">暂无匹配记录。完成生成并在本项目运行验收后，可在这里追踪结果。</p>
      <template v-else>
        <p>点击任务编号对比相同源码和需求下的不同尝试。补充计划、项目记忆和模型可不同。固定演示不代表模型能力。</p>
        <div class="metric-table">
          <table>
            <thead><tr><th>任务 / 生成方式</th><th>阶段 / 文件</th><th>新增问题</th><th>输入估算<br>全量 → 选中</th><th>回执 Token<br>输入 / 输出</th><th>估算费用<br>美元</th><th>耗时</th><th>验收 / 版本</th></tr></thead>
            <tbody>
              <tr v-for="(row, i) in records" :key="i" class="metric-row">
                <td><button class="text-button" :title="row.task" @click="task = row.task">{{ row.task.slice(0, 8) }}</button><br>{{ show(row) }}</td>
                <td>{{ row.version ? '已应用 · ' + row.files : stages[row.stage] }}</td>
                <td>{{ row.new ?? '未知' }}</td>
                <td>{{ row.mode === 'demo' ? '未发送' : row.full + ' → ' + row.estimated }}</td>
                <td>{{ row.mode === 'demo' ? '未调用' : row.input == null ? '未知' : row.input + ' / ' + row.output }}</td>
                <td>{{ row.mode !== 'ai' ? '无云端费用' : row.cost_usd ?? '未知' }}</td>
                <td>{{ row.duration_ms }} ms</td>
                <td><strong>{{ row.tests ? ratio(row.tests.passed, row.tests.total) : '未记录' }}</strong><br>{{ row.version?.slice(0, 8) || '—' }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <details v-for="row in records.filter(item => item.version)" :key="row.version">
          <summary>{{ row.version.slice(0, 8) }} · {{ show(row) }} · {{ new Date(row.time).toLocaleString() }}</summary>
          <p>来源 {{ row.source.slice(0, 8) }} · {{ row.tests ? '套件 ' + row.tests.suite.slice(0, 8) : '未记录验收' }}</p>
          <p v-for="(requirement, i) in row.requirements" :key="i">{{ requirement }}</p>
        </details>
      </template>
      <p v-if="report.historical.length">另有 {{ report.historical.length }} 个历史生成版本在统计范围内没有匹配的请求记录，未纳入统计。</p>
      <p>只有同套件上次失败、本次通过才计修复，反向计退步。静态工具未完整返回时新增数未知。导出不包含需求原文或源码。</p>
    </template>
  </section>
</template>
<style scoped>
.generation-metrics-report { min-width:0; overflow:auto; font-size:13px; color:#355044; }
.metric-bar { display:flex; flex-wrap:wrap; gap:10px; align-items:center; }
.metric-bar h3 { flex:1; min-width:170px; }
.metric-bar select { width:auto; }
.metric-grid { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:10px; }
@media (max-width:760px) { .metric-grid { grid-template-columns:repeat(2,minmax(0,1fr)); } }
.metric-grid div { background:#f1f6f2; border:1px solid #dce8df; padding:14px; border-radius:10px; }
.metric-grid b { display:block; font-size:21px; margin-top:6px; color:#1f503b; }
.metric-table { overflow:auto; max-height:360px; }
.metric-table table { width:100%; min-width:800px; border-collapse:collapse; font-variant-numeric:tabular-nums; }
.metric-table td,.metric-table th { color:#345145; font-size:13px; padding:10px; text-align:left; border-bottom:1px solid #dce8df; }
.metric-table th { position:sticky; top:0; background:white; }
details { margin-top:12px; overflow-wrap:anywhere; }
summary { cursor:pointer; color:#286749; }
</style>
