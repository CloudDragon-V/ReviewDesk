<script setup>
import { computed, ref, watch } from 'vue'
import { displayDate } from '../utils.js'
import { parseEvidenceJson } from '../v3-utils.js'

const props = defineProps({ api: { type: Function, required: true }, revision: { type: Object, required: true }, revisions: { type: Array, default: () => [] }, review: { type: Object, default: null }, busy: Boolean, specificationId: { type: String, default: '' }, gitScopeId: { type: String, default: '' } })
const emit = defineEmits(['update:specificationId', 'update:gitScopeId', 'evidence', 'evidence-saved', 'import', 'open-review', 'error', 'notice'])
const specifications = ref([]), scopes = ref([]), scope = ref(null), evidence = ref([]), loading = ref(false), saving = ref(false), localError = ref('')
const spec = ref({ title: '', text: '', source: 'user_requirement', version: '', confirmed_by: '' })
const git = ref({ repo_path: '', base_ref: 'HEAD~1', head_ref: 'HEAD' })
const evidenceText = ref(''), evidenceRevision = ref(''), evidenceKind = ref('test'), loadingEvidence = ref(false)
const evidenceTarget = ref(null)
const baseRevision = ref(''), baseReviews = ref([]), baseReview = ref(''), comparison = ref(null), comparing = ref(false)
const benchmarkBaseRevision = ref(''), benchmarkTargetRevision = ref(''), benchmarkBaseRecords = ref([]), benchmarkTargetRecords = ref([])
const benchmarkBase = ref(''), benchmarkTarget = ref(''), correctnessEvidence = ref([]), benchmarkGoal = ref('lower'), benchmarkComparison = ref(null), comparingBenchmark = ref(false)
const benchmarkSequences = { base: 0, target: 0 }
// Evidence and benchmark selectors often open the same revision together.
// Share only the pending request, so revisiting a version always refreshes it.
const pendingEvidence = new Map()
function readRecords(id) {
  if (!pendingEvidence.has(id)) {
    const request = props.api(`/revisions/${encodeURIComponent(id)}/evidence`).finally(() => {
      if (pendingEvidence.get(id) === request) pendingEvidence.delete(id)
    })
    pendingEvidence.set(id, request)
  }
  return pendingEvidence.get(id)
}

let generation = 0, evidenceGeneration = 0, scopeGeneration = 0, comparisonGeneration = 0
let evidenceFileSequence = 0
const sourceNames = { user_requirement: '已确认的业务需求', interface_contract: '接口契约', test_expectation: '测试预期', readme: 'README 约定', comment: '源码注释' }
const kindNames = { test: '测试记录', benchmark: '性能记录', profile: '性能热点摘要' }
const statusNames = { not_run: '未运行', passed: '通过', failed: '失败' }
const selectedSpec = computed(() => specifications.value.find(item => item.id === props.specificationId))
const currentScopes = computed(() => scopes.value.filter(item => (item.target_revision_id || item.revision_id) === props.revision.revision_id))
const reviewGroups = [['new', '新报告新增意见'], ['still_present', '两个报告均出现'], ['not_rechecked', '本次未再出现'], ['verified_fixes', '已登记修复验证']]
const correctnessRecords = computed(() => [...new Map([...benchmarkBaseRecords.value, ...benchmarkTargetRecords.value].filter(item => item.kind === 'test').map(item => [item.id, item])).values()])
const benchmarkOutcomes = { improved: '测量值改善', regressed: '测量值退化', unchanged: '数值未变化', unknown: '未比较' }
const post = (path, body) => props.api(path, { method: 'POST', body: JSON.stringify(body) })
function fail(error) { localError.value = error?.message || String(error); emit('error', localError.value) }
watch(() => props.revision.revision_id, async () => {
  const current = ++generation
  loading.value = true; localError.value = ''; scope.value = null; comparison.value = null; specifications.value = []; scopes.value = []
  spec.value = { title: '', text: '', source: 'user_requirement', version: '', confirmed_by: '' }
  evidenceText.value = ''; evidenceRevision.value = props.revision.revision_id
  benchmarkBaseRevision.value = ''; benchmarkTargetRevision.value = props.revision.revision_id
  git.value.repo_path = props.revision.source_path || ''
  baseRevision.value = props.revisions.find(item => (item.id || item.revision_id) !== props.revision.revision_id)?.id || ''
  try {
    const project = encodeURIComponent(props.revision.project_id)
    const [specs, gitScopes] = await Promise.all([props.api(`/projects/${project}/specifications`), props.api(`/projects/${project}/git-scopes`)])
    if (current !== generation) return
    specifications.value = specs.specifications || []; scopes.value = gitScopes.scopes || []
  } catch (error) { if (current === generation) fail(error) }
  finally { if (current === generation) loading.value = false }
}, { immediate: true })
watch(evidenceRevision, async id => {
  const current = ++evidenceGeneration
  ++evidenceFileSequence
  evidenceText.value = ''
  evidence.value = []; emit('evidence', []); loadingEvidence.value = Boolean(id)
  if (!id) return
  try {
    const result = await readRecords(id)
    if (current !== evidenceGeneration) return
    evidence.value = result.evidence || []; emit('evidence', evidence.value)
  } catch (error) { if (current === evidenceGeneration) fail(error) }
  finally { if (current === evidenceGeneration) loadingEvidence.value = false }
}, { immediate: true })
function openEvidence(revisionId, evidenceId) {
  evidenceRevision.value = revisionId
  evidenceTarget.value = { revisionId, evidenceId }
}
defineExpose({ openEvidence })
watch([evidenceTarget, loadingEvidence, evidence], ([target, loading]) => {
  if (!target || loading || target.revisionId !== evidenceRevision.value) return
  const entry = document.getElementById(`external-evidence-${target.evidenceId}`)
  if (entry) { entry.focus({ preventScroll: true }); entry.scrollIntoView({ block: 'nearest' }) }
  else emit('error', '这条证据记录已无法打开。')
  evidenceTarget.value = null
}, { flush: 'post' })
watch(() => props.gitScopeId, async id => {
  const current = ++scopeGeneration
  scope.value = null
  if (!id) return
  try { const result = await props.api(`/git/scopes/${encodeURIComponent(id)}`); if (current === scopeGeneration) scope.value = result }
  catch (error) { if (current === scopeGeneration) fail(error) }
}, { immediate: true })
watch(baseRevision, async id => {
  const current = ++comparisonGeneration
  baseReviews.value = []; baseReview.value = ''; comparison.value = null
  if (!id) return
  try {
    const result = await props.api(`/reviews?revision_id=${encodeURIComponent(id)}`)
    if (current !== comparisonGeneration) return
    baseReviews.value = result.reviews || []; baseReview.value = baseReviews.value[0]?.id || ''
  } catch (error) { if (current === comparisonGeneration) fail(error) }
})
watch([baseReview, () => props.review?.id], () => { comparison.value = null })
async function loadBenchmarkRecords(side, id) {
  const current = ++benchmarkSequences[side]
  const records = side === 'base' ? benchmarkBaseRecords : benchmarkTargetRecords
  const selection = side === 'base' ? benchmarkBase : benchmarkTarget
  records.value = []; selection.value = ''; correctnessEvidence.value = []; benchmarkComparison.value = null
  if (!id) return
  try {
    const result = await readRecords(id)
    if (current !== benchmarkSequences[side]) return
    records.value = result.evidence || []
    selection.value = records.value.find(item => item.kind === 'benchmark')?.id || ''
  } catch (error) { if (current === benchmarkSequences[side]) fail(error) }
}
watch(benchmarkBaseRevision, id => loadBenchmarkRecords('base', id))
watch(benchmarkTargetRevision, id => loadBenchmarkRecords('target', id), { immediate: true })
watch([benchmarkBase, benchmarkTarget, correctnessEvidence, benchmarkGoal], () => { benchmarkComparison.value = null }, { deep: true })
async function saveSpecification() {
  if (saving.value || props.busy) return
  saving.value = true; localError.value = ''
  const projectId = props.revision.project_id
  try {
    const result = await post(`/projects/${encodeURIComponent(projectId)}/specifications`, { ...spec.value })
    if (projectId !== props.revision.project_id) return
    const item = result.specification || result
    specifications.value = [item, ...specifications.value.filter(value => value.id !== item.id)]
    emit('update:specificationId', item.id); emit('notice', '需求已保存，将用于下一次审查。')
  } catch (error) { fail(error) } finally { saving.value = false }
}
function copySpecification() {
  if (!selectedSpec.value) return
  const value = selectedSpec.value
  spec.value = { title: value.title, text: value.text, source: value.source, version: value.version, confirmed_by: value.confirmed_by }
}
function importGit() {
  if (props.busy || !git.value.repo_path.trim() || !git.value.base_ref.trim() || !git.value.head_ref.trim()) return
  const body = { name: props.revision.project_name, project_id: props.revision.project_id, ...git.value }
  emit('import', () => post('/git/import', body))
}
async function readEvidence(event) {
  const file = event.target.files?.[0]
  event.target.value = ''
  if (!file) return
  const sequence = ++evidenceFileSequence
  evidenceText.value = ''
  localError.value = ''
  try {
    let text
    if (/\.zip$/i.test(file.name)) {
      if (file.size > 12 * 1024 * 1024) throw new Error('请选择 12 MiB 以内的实验包。')
      const record = await props.api('/lab/evidence-preview', { method: 'POST', body: file, headers: { 'Content-Type': 'application/zip' } })
      text = JSON.stringify(record, null, 2)
    } else {
      if (file.size > 1024 * 1024) throw new Error('证据文件超过 1 MiB，请只导出必要的结果摘要。')
      text = await file.text()
      parseEvidenceJson(text)
    }
    if (sequence === evidenceFileSequence) evidenceText.value = text
  } catch (error) { if (sequence === evidenceFileSequence) fail(error) }
}
async function evidenceTemplate() {
  try {
    const id = evidenceRevision.value
    const snapshot = id === props.revision.revision_id ? props.revision : await props.api(`/revisions/${encodeURIComponent(id)}`)
    if (id !== evidenceRevision.value) return
    const evidenceScope = scopes.value.find(item => item.id === props.gitScopeId && item.target_revision_id === id) || scopes.value.find(item => item.target_revision_id === id)
    evidenceText.value = JSON.stringify({ kind: evidenceKind.value, status: 'not_run', source_hashes: Object.fromEntries((snapshot.sources || []).map(item => [item.path, item.sha256])), commit: evidenceScope?.head_commit || null, environment: {}, command: '', summary: '填写运行内容和结果摘要。', metrics: {}, exit_code: null, git_scope_id: evidenceScope?.id || null }, null, 2)
  } catch (error) { fail(error) }
}
async function saveEvidence() {
  if (saving.value || !evidenceRevision.value) return
  saving.value = true
  const id = evidenceRevision.value
  try {
    const result = await post(`/revisions/${encodeURIComponent(id)}/evidence`, parseEvidenceJson(evidenceText.value))
    pendingEvidence.delete(id)
    emit('evidence-saved')
    if (id !== evidenceRevision.value) return
    const item = result.evidence || result
    evidence.value = [item, ...evidence.value.filter(value => value.id !== item.id)]; emit('evidence', evidence.value)
    if (id === benchmarkBaseRevision.value) await loadBenchmarkRecords('base', id)
    if (id === benchmarkTargetRevision.value) await loadBenchmarkRecords('target', id)
    emit('notice', item.match_status === 'matched' ? '记录已保存，源码版本匹配。' : '记录已保存，源码版本不匹配。')
    evidenceText.value = ''
  } catch (error) { fail(error) } finally { saving.value = false }
}
async function compareReports() {
  if (!props.review || !baseReview.value) return
  const base = baseReview.value, target = props.review.id
  comparing.value = true
  try {
    const result = await props.api(`/review-comparison?base_review_id=${encodeURIComponent(base)}&target_review_id=${encodeURIComponent(target)}`)
    if (base === baseReview.value && target === props.review?.id) comparison.value = result
  } catch (error) { fail(error) } finally { comparing.value = false }
}
async function compareBenchmarks() {
  if (!benchmarkBase.value || !benchmarkTarget.value || comparingBenchmark.value) return
  const request = { base_evidence_id: benchmarkBase.value, target_evidence_id: benchmarkTarget.value, correctness_evidence_ids: [...correctnessEvidence.value], goal: benchmarkGoal.value }
  comparingBenchmark.value = true
  try {
    const result = await post('/benchmark-comparison', request)
    if (request.base_evidence_id === benchmarkBase.value && request.target_evidence_id === benchmarkTarget.value && request.goal === benchmarkGoal.value && JSON.stringify(request.correctness_evidence_ids) === JSON.stringify(correctnessEvidence.value)) benchmarkComparison.value = result
  } catch (error) { fail(error) } finally { comparingBenchmark.value = false }
}
function measurement(value) { return typeof value === 'number' && Number.isFinite(value) ? Number(value.toPrecision(6)).toString() : '—' }
</script>

<template>
  <div class="production-panel">
    <div class="section-intro"><h2>把代码变化、需求与验证结果放在一起</h2><p>保存需求、查看 Git 变更，导入测试和性能结果。</p></div>
    <p v-if="localError" class="notice error" role="alert">{{ localError }}</p>
    <section class="card">
      <h2>1. 需求与接口约定</h2>
      <label class="judgment-field">本次审查采用的需求<select :value="specificationId" :disabled="busy || loading" @change="emit('update:specificationId', $event.target.value)"><option value="">直接审查代码</option><option v-for="item in specifications" :key="item.id" :value="item.id">{{ item.title || '未命名需求' }} · {{ item.version || displayDate(item.created_at) }}</option></select></label>
      <div v-if="selectedSpec" class="selected-spec"><p>{{ sourceNames[selectedSpec.source] || selectedSpec.source }} · 确认人：{{ selectedSpec.confirmed_by || '未填写' }}</p><pre class="finding-evidence">{{ selectedSpec.text }}</pre><button class="text-button" :disabled="busy" @click="copySpecification">复制为草稿并修订</button></div>
      <details><summary>新增或修订需求快照</summary><div class="production-form"><label>名称<input v-model="spec.title" maxlength="200" :disabled="busy || saving" placeholder="例如：订单计价与库存失败约定"></label><label>依据来源<select v-model="spec.source" :disabled="busy || saving"><option v-for="(label, value) in sourceNames" :key="value" :value="value">{{ label }}</option></select></label><label>需求版本<input v-model="spec.version" maxlength="120" :disabled="busy || saving" placeholder="例如：2026-11-需求修订2"></label><label>确认人<input v-model="spec.confirmed_by" maxlength="120" :disabled="busy || saving" placeholder="记录由谁确认业务规则"></label></div><label class="judgment-field">需求条款与验收条件<textarea v-model="spec.text" rows="7" maxlength="8000" :disabled="busy || saving" placeholder="写明正常输出、边界输入、异常处理及需要保持的行为"/></label><p class="field-help">{{ spec.text.length }} / 8000 字。每次修订保存为新的需求快照。</p><button class="button primary" :disabled="busy || saving || !spec.text.trim()" @click="saveSpecification">保存并采用这份需求</button></details>
    </section>
    <section class="card">
      <h2>2. Git 变更范围</h2><p class="field-help">比较基准与目标提交的代码变化，并展示影响文件。</p>
      <div class="production-form"><label class="wide-field">仓库目录<input v-model="git.repo_path" :disabled="busy" placeholder="例如 D:\项目\订单服务"></label><label>基准分支或提交<input v-model="git.base_ref" :disabled="busy" placeholder="main"></label><label>目标分支或提交<input v-model="git.head_ref" :disabled="busy" placeholder="HEAD"></label></div><button class="button" :disabled="busy || !git.repo_path.trim() || !git.base_ref.trim() || !git.head_ref.trim()" @click="importGit">导入 Git 变更为新版本</button>
      <label class="judgment-field">当前代码的审查范围<select :value="gitScopeId" :disabled="busy || loading" @change="emit('update:gitScopeId', $event.target.value)"><option value="">当前完整代码快照</option><option v-for="item in currentScopes" :key="item.id || item.git_scope_id" :value="item.id || item.git_scope_id">{{ String(item.base_commit || '').slice(0, 8) }} → {{ String(item.head_commit || '').slice(0, 8) }} · {{ displayDate(item.created_at) }}</option></select></label>
      <div v-if="scope" class="git-scope"><div class="scope-facts"><span>基准 {{ String(scope.base_commit || '').slice(0, 12) }}</span><span>共同祖先 {{ String(scope.merge_base || scope.merge_base_commit || '').slice(0, 12) }}</span><span>目标 {{ String(scope.head_commit || '').slice(0, 12) }}</span></div><p class="notice neutral">{{ scope.workspace?.dirty ? '工作区有未提交改动；当前显示提交版本。' : '工作区已提交。' }}</p><details v-if="scope.workspace?.entries?.length"><summary>查看未提交文件（{{ scope.workspace.entries.length }}）</summary><ul><li v-for="(item, index) in scope.workspace.entries" :key="index">{{ item.status }} · {{ item.path }}</li></ul></details><p>变更文件 {{ scope.impact?.changed_paths?.length || scope.changes?.length || 0 }} 个；包含影响范围 {{ scope.impact?.analysis_paths?.length || 0 }} 个文件。</p><details v-if="scope.impact?.analysis_paths?.length"><summary>本次分析的文件</summary><ul><li v-for="path in scope.impact.analysis_paths" :key="path">{{ path }}</li></ul></details><details v-if="scope.limitations?.length || scope.impact?.limitations?.length"><summary>读取记录</summary><ul class="field-help"><li v-for="(item, index) in [...(scope.limitations || []), ...(scope.impact?.limitations || [])]" :key="index">{{ item }}</li></ul></details>
        <details v-for="(file, fileIndex) in scope.changes || []" :key="fileIndex" class="git-file"><summary>{{ ({ added: '新增', deleted: '删除', modified: '修改', renamed: '重命名' })[file.status] || file.status }} · {{ file.old_path && file.old_path !== file.path ? file.old_path + ' → ' : '' }}{{ file.path }}</summary><div v-if="file.hunks?.length" class="table-scroll"><table class="git-diff-table"><thead><tr><th>原版本行</th><th>目标版本行</th><th>源码变化</th></tr></thead><tbody v-for="(hunk, hunkIndex) in file.hunks" :key="hunkIndex"><tr class="hunk"><td colspan="3">原版本 {{ hunk.old_start }} 起 {{ hunk.old_count }} 行 → 目标版本 {{ hunk.new_start }} 起 {{ hunk.new_count }} 行</td></tr><tr v-for="(line, lineIndex) in hunk.lines" :key="lineIndex" :class="line.kind"><td>{{ line.old_line ?? '—' }}</td><td>{{ line.new_line ?? '—' }}</td><td><pre>{{ line.kind === 'added' ? '+' : line.kind === 'deleted' ? '−' : ' ' }} {{ line.text }}</pre></td></tr></tbody></table></div><p v-else class="field-help">该文件没有文本差异。</p></details>
      </div>
    </section>
    <section class="card">
      <h2>3. 导入外部测试与性能证据</h2><label class="judgment-field">记录对应的代码版本<select aria-label="记录对应的代码版本" v-model="evidenceRevision" :disabled="busy || saving"><option v-for="item in revisions" :key="item.id || item.revision_id" :value="item.id || item.revision_id">{{ displayDate(item.created_at) }} · {{ String(item.id || item.revision_id).slice(0, 8) }}</option></select></label>
      <p class="field-help">选择代码版本，加载测试或性能结果。也可先生成模板，再填入运行数据。</p><details><summary>怎样填写运行结果？</summary><p>填写运行环境、状态和退出码。通过使用 passed 和退出码 0；未运行使用 not_run。</p><p>性能记录填写 values（测量值）、name（指标）、unit（单位）和 workload（负载）；测量次数自动计算，预热设置 warmup 选填。对比时使用相同的环境、指标、单位与负载。</p></details>
      <div class="button-row"><label class="button file-input">选择证据 JSON 或 Lab 实验包<input type="file" accept=".json,.zip,application/json,application/zip" :disabled="busy || saving" @change="readEvidence"></label><select v-model="evidenceKind" aria-label="证据模板类型"><option v-for="(label, value) in kindNames" :key="value" :value="value">{{ label }}</option></select><button class="text-button" :disabled="busy || saving" @click="evidenceTemplate">生成待填写模板</button></div><details :open="Boolean(evidenceText)"><summary>查看与填写导入内容</summary><textarea v-model="evidenceText" class="code-textarea evidence-json" rows="12" :disabled="busy || saving" spellcheck="false" aria-label="外部证据 JSON" placeholder="粘贴外部运行产生的 JSON 记录，或选择文件"/><button class="button primary" :disabled="busy || saving || !evidenceText.trim()" @click="saveEvidence">保存外部证据</button></details>
      <p v-if="loadingEvidence">正在读取该版本的记录…</p><p v-else-if="!evidence.length" class="field-help">该版本还没有外部验证记录。</p><article v-for="item in evidence" :key="item.id" :id="`external-evidence-${item.id}`" tabindex="-1" class="external-evidence"><div class="button-row"><strong>{{ kindNames[item.kind] || '外部记录' }}</strong><span class="badge">{{ statusNames[item.status] || item.status }}</span><span class="badge" :class="{ green: item.match_status === 'matched', amber: item.match_status !== 'matched' }">{{ item.match_status === 'matched' ? '版本匹配' : '版本不匹配' }}</span></div><p>{{ item.summary || '未提供结果摘要' }}</p><p class="field-help">{{ displayDate(item.created_at) }} · 外部导入</p><ul v-if="item.mismatches?.length"><li v-for="(reason, index) in item.mismatches" :key="index">{{ reason }}</li></ul><details><summary>查看环境、命令与测量</summary><p v-if="item.commit">提交：{{ item.commit }}</p><pre class="finding-evidence">{{ item.command || '未填写执行命令' }}</pre><dl class="evidence-metrics"><template v-for="(value, key) in item.environment || {}" :key="'env-' + key"><dt>{{ key }}</dt><dd>{{ typeof value === 'object' ? JSON.stringify(value) : value }}</dd></template><template v-for="(value, key) in item.metrics || {}" :key="'metric-' + key"><dt>{{ key }}</dt><dd>{{ typeof value === 'object' ? JSON.stringify(value) : value }}</dd></template></dl></details></article>
    </section>
    <section class="card benchmark-comparison">
      <h2>4. 对照前后性能记录</h2><p class="field-help">选择两份性能记录，比较最小值、中位数、最大值与变化比例。</p>
      <div class="production-form"><label>基准性能版本<select v-model="benchmarkBaseRevision" aria-label="基准性能版本" :disabled="busy || comparingBenchmark"><option value="">选择版本</option><option v-for="item in revisions" :key="item.id || item.revision_id" :value="item.id || item.revision_id">{{ displayDate(item.created_at) }} · {{ String(item.id || item.revision_id).slice(0, 8) }}</option></select></label><label>目标性能版本<select v-model="benchmarkTargetRevision" aria-label="目标性能版本" :disabled="busy || comparingBenchmark"><option value="">选择版本</option><option v-for="item in revisions" :key="item.id || item.revision_id" :value="item.id || item.revision_id">{{ displayDate(item.created_at) }} · {{ String(item.id || item.revision_id).slice(0, 8) }}</option></select></label><label>基准性能记录<select v-model="benchmarkBase" aria-label="基准性能记录" :disabled="busy || comparingBenchmark"><option value="">选择外部性能记录</option><option v-for="item in benchmarkBaseRecords.filter(value => value.kind === 'benchmark')" :key="item.id" :value="item.id">{{ item.summary || displayDate(item.created_at) }}</option></select></label><label>目标性能记录<select v-model="benchmarkTarget" aria-label="目标性能记录" :disabled="busy || comparingBenchmark"><option value="">选择外部性能记录</option><option v-for="item in benchmarkTargetRecords.filter(value => value.kind === 'benchmark')" :key="item.id" :value="item.id">{{ item.summary || displayDate(item.created_at) }}</option></select></label></div>
      <details class="benchmark-test-records"><summary>关联测试记录（选填）</summary><fieldset class="evidence-choices benchmark-correctness"><legend>测试记录</legend><label v-for="item in correctnessRecords" :key="item.id" class="checkbox-label"><input v-model="correctnessEvidence" type="checkbox" :value="item.id" :disabled="busy || comparingBenchmark || item.status !== 'passed' || item.match_status !== 'matched'">{{ item.summary || '外部测试记录' }} · 版本 {{ String(item.revision_id).slice(0, 8) }} · {{ statusNames[item.status] || item.status }}</label><p v-if="!correctnessRecords.length" class="field-help">可在上方导入测试记录。</p></fieldset></details>
      <div class="button-row"><label>优化目标<select v-model="benchmarkGoal" aria-label="优化目标" :disabled="busy || comparingBenchmark"><option value="lower">越小越好（如耗时、内存）</option><option value="higher">越大越好（如吞吐量）</option></select></label><button class="button primary" :disabled="busy || comparingBenchmark || !benchmarkBase || !benchmarkTarget || benchmarkBase === benchmarkTarget" @click="compareBenchmarks">比较性能</button></div>
      <div v-if="benchmarkComparison" class="benchmark-result"><ul v-if="benchmarkComparison.notes?.length" class="field-help"><li v-for="note in benchmarkComparison.notes" :key="note">{{ note }}</li></ul><template v-if="!benchmarkComparison.comparable"><h3>请调整以下比较条件</h3><ul><li v-for="(reason, index) in benchmarkComparison.reasons || []" :key="index">{{ reason }}</li></ul></template><template v-else><h3>{{ benchmarkOutcomes[benchmarkComparison.outcome] || '统计对照结果' }}</h3><p>指标：{{ benchmarkBaseRecords.find(item => item.id === benchmarkBase)?.metrics?.name || '未填写' }} · 单位：{{ benchmarkBaseRecords.find(item => item.id === benchmarkBase)?.metrics?.unit || '未填写' }} · {{ benchmarkGoal === 'lower' ? '越小越好' : '越大越好' }}</p><div class="table-scroll"><table><thead><tr><th>记录</th><th>样本数</th><th>最小值</th><th>中位数</th><th>最大值</th><th>标准差</th></tr></thead><tbody><tr v-for="[key, label] in [['base', '基准'], ['target', '目标']]" :key="key"><th>{{ label }}</th><td>{{ benchmarkComparison[key]?.summary?.n }}</td><td>{{ measurement(benchmarkComparison[key]?.summary?.min) }}</td><td>{{ measurement(benchmarkComparison[key]?.summary?.median) }}</td><td>{{ measurement(benchmarkComparison[key]?.summary?.max) }}</td><td>{{ measurement(benchmarkComparison[key]?.summary?.stdev) }}</td></tr></tbody></table></div><div class="table-scroll"><table><thead><tr><th>统计量</th><th>目标减基准</th><th>变化百分比</th><th>方向</th></tr></thead><tbody><tr v-for="[key, label] in [['min', '最小值'], ['median', '中位数'], ['max', '最大值']]" :key="key"><th>{{ label }}</th><td>{{ measurement(benchmarkComparison.changes?.[key]?.delta) }}</td><td>{{ benchmarkComparison.changes?.[key]?.percent_change == null ? '—' : measurement(benchmarkComparison.changes[key].percent_change) + '%' }}</td><td>{{ benchmarkOutcomes[benchmarkComparison.changes?.[key]?.outcome] || '未比较' }}</td></tr></tbody></table></div></template></div>
    </section>
    <section class="card">
      <h2>5. 对照前后审查报告</h2><p class="field-help">按新增、持续出现、本次未再出现和已验证修复查看变化。</p><div class="production-form"><label>基准代码版本<select aria-label="基准代码版本" v-model="baseRevision" :disabled="busy || comparing"><option value="">选择版本</option><option v-for="item in revisions" :key="item.id || item.revision_id" :value="item.id || item.revision_id">{{ displayDate(item.created_at) }} · {{ String(item.id || item.revision_id).slice(0, 8) }}</option></select></label><label>基准审查报告<select aria-label="基准审查报告" v-model="baseReview" :disabled="busy || comparing"><option value="">选择已保存报告</option><option v-for="item in baseReviews" :key="item.id" :value="item.id">{{ displayDate(item.created_at) }} · {{ item.mode === 'local' ? '本地' : '模型' }}</option></select></label></div><p>目标报告：{{ review ? displayDate(review.report?.created_at) : '尚未生成，请先保存当前版本的审查报告' }}</p><button class="button" :disabled="busy || comparing || !baseReview || !review || baseReview === review.id" @click="compareReports">{{ comparing ? '正在比较…' : '比较报告意见' }}</button><template v-if="comparison"><details v-if="comparison.limitations?.length"><summary>比较记录</summary><ul class="field-help"><li v-for="(item, index) in comparison.limitations" :key="index">{{ item }}</li></ul></details><details v-for="[key, label] in reviewGroups" :key="key" open><summary>{{ label }} · {{ comparison[key]?.length || 0 }} 条</summary><ul><li v-for="(item, index) in comparison[key] || []" :key="index">{{ item.finding?.title || item.title || item.note || '核查记录' }}<span v-if="item.finding?.path"> · {{ item.finding.path }}:{{ item.finding.start_line }}</span></li></ul></details></template>
    </section>
  </div>
</template>
