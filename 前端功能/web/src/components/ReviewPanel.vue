<script setup>
import { computed, ref, watch } from 'vue'
import { describeUsage, displayDate, providerName, reviewReportLabel } from '../utils.js'
import { filterFindings, reviewDownloadUrl, dimensionNames, verificationNames, normalizeDimensions, summarizeDimensions } from '../v3-utils.js'
const props = defineProps({ review: { type: Object, default: null }, reviews: { type: Array, default: () => [] }, findings: { type: Array, default: () => [] }, token: { type: String, required: true }, busy: Boolean, evidence: { type: Array, default: () => [] }, compact: Boolean, selectedIndex: { type: Number, default: 0 }, collapseSignal: { type: Number, default: 0 }, provider: { type: String, default: 'deepseek' }, model: { type: String, default: '' }, models: { type: Array, default: () => [] }, dirty: Boolean })
const emit = defineEmits(['local', 'preview', 'locate', 'status', 'load', 'verify', 'production', 'select', 'update:provider', 'update:model'])
const engineName = computed(() => providerName(props.provider))
const reportLabel = computed(() => reviewReportLabel(props.review?.report))
const panelRoot = ref(null)
const severity = ref(''), path = ref(''), status = ref(''), query = ref(''), page = ref(0)
const dimensions = ref([]), dimensionMode = ref('any'), unclassified = ref(false), verification = ref(''), groupByPrimary = ref(false)
const all = computed(() => props.review?.report?.findings || props.findings)
const summary = computed(() => summarizeDimensions(all.value))
const origins = computed(() => Object.fromEntries((props.review?.report?.coverage?.finding_origins || []).map(item => [item.index, item])))
const filtered = computed(() => filterFindings(all.value, { severity: severity.value, path: path.value, status: status.value, query: query.value, dimensions: dimensions.value, dimensionMode: dimensionMode.value, unclassified: unclassified.value, verification: verification.value, groupByPrimary: groupByPrimary.value }))
const hasActiveFilters = computed(() => Boolean(query.value.trim() || severity.value || path.value || status.value || normalizeDimensions(dimensions.value).length || unclassified.value || verification.value))
const selectedEntry = computed(() => props.selectedIndex === -1 ? null : filtered.value.find(item => item.index === props.selectedIndex) || filtered.value[0] || null)
const selectedPosition = computed(() => filtered.value.findIndex(item => item.index === selectedEntry.value?.index))
const visible = computed(() => props.compact ? selectedEntry.value ? [selectedEntry.value] : [] : filtered.value.slice(page.value * 50, (page.value + 1) * 50))
const paths = computed(() => [...new Set(all.value.map(finding => finding.path))].sort())
const severityNames = { critical: '严重', high: '高', medium: '中', low: '低', info: '提示' }
const statusNames = { new: '待处理', accepted: '已确认', ignored: '已忽略' }
const methodNames = { human_review: '人工对照代码与需求', user_test: '外部测试记录', user_benchmark: '外部性能记录', static_reasoning: '静态推理' }
const roleNames = { cause: '原因', trigger: '触发位置', consequence: '后果', counterevidence: '反证', definition: '定义', call: '调用', support: '支持依据' }
const specificationSources = { user_requirement: '业务需求', interface_contract: '接口契约', test_expectation: '测试预期', readme: 'README 约定', comment: '源码注释' }
const coverageNames = { not_selected: '未选择', not_covered: '可用 AI 检查', static_partial: '本地规则检查', model_requested: '模型审查', model_failed: '模型审查失败' }
const checkedTasks = computed(() => (props.review?.report?.coverage?.tasks || []).filter(item => !['not_selected', 'not_covered'].includes(item.status)))
const noteDrafts = ref({})
const verificationDrafts = ref({})
watch(() => props.review?.id, () => { noteDrafts.value = {}; verificationDrafts.value = {} })
watch(() => props.collapseSignal, () => {
  panelRoot.value?.querySelectorAll('details').forEach(section => { section.open = false })
}, { flush: 'post' })
function noteFor(index, finding) {
  return noteDrafts.value[index] ?? finding.judgment_note ?? ''
}
function verificationDraft(index, finding) {
  return verificationDrafts.value[index] || { verification_status: finding.verification_status || 'unverified', method: 'human_review', note: '', evidence_ids: [], fix_commit: '', expected_event_id: finding.verification_record?.id || null }
}
function hasVerificationConflict(index, finding) { return verificationDraft(index, finding).expected_event_id !== (finding.verification_record?.id || null) }
function setVerification(index, finding, field, value) {
  verificationDrafts.value[index] = { ...verificationDraft(index, finding), [field]: value }
}
function toggleEvidence(index, finding, id) {
  const ids = verificationDraft(index, finding).evidence_ids
  setVerification(index, finding, 'evidence_ids', ids.includes(id) ? ids.filter(value => value !== id) : [...ids, id])
}
function selectFinding(index) {
  const finding = all.value[index]
  if (!finding) return
  emit('select', index)
  emit('locate', finding.path, finding.start_line, finding.end_line)
}
function moveSelection(offset) {
  const item = filtered.value[selectedPosition.value + offset]
  if (item) selectFinding(item.index)
}
function clearFilters() {
  severity.value = ''; path.value = ''; status.value = ''; query.value = ''; dimensions.value = []
  dimensionMode.value = 'any'; unclassified.value = false; verification.value = ''; groupByPrimary.value = false
}
// Selecting from the explorer should always reveal that issue, even after a local filter.
watch(() => props.selectedIndex, index => {
  if (props.compact && all.value[index] && !filtered.value.some(item => item.index === index)) clearFilters()
}, { flush: 'sync' })
watch(filtered, items => {
  if (props.compact && props.selectedIndex !== -1 && items.length && !items.some(item => item.index === props.selectedIndex)) selectFinding(items[0].index)
})
watch([severity, path, status, query, dimensions, dimensionMode, unclassified, verification, groupByPrimary, () => props.review?.id], () => { page.value = 0 }, { deep: true })
watch(() => filtered.value.length, length => { page.value = Math.min(page.value, Math.max(0, Math.ceil(length / 50) - 1)) })
</script>

<template>
  <div ref="panelRoot" class="review-panel" :class="{ 'review-panel-compact': compact }">
  <section class="card review-actions">
    <div class="card-heading"><div><h2>审查与建议</h2><p v-if="!compact">查看本地发现，或选择 AI 继续审查。</p></div><span v-if="!compact" class="badge" :class="{ green: !review || review.report?.mode === 'local' }">{{ reportLabel }}</span><slot name="panel-action"/></div>
    <div class="button-row review-primary-actions"><div class="review-model-choice"><select class="review-provider" :value="provider" :disabled="busy" aria-label="AI 审查服务" @change="emit('update:provider', $event.target.value)"><option value="deepseek">DeepSeek</option><option value="openai">GPT · OpenAI</option></select><select class="review-model" :value="model" :disabled="busy" aria-label="审查模型" :title="model" @change="emit('update:model', $event.target.value)"><option v-for="item in models" :key="item.id" :value="item.id">{{ item.name || item.id }}</option></select></div><button v-if="!compact" class="button" :disabled="busy" @click="emit('local')">{{ dirty ? '保存并本地复查' : '本地复查并保存' }}</button><button class="button primary" :disabled="busy" :title="`${engineName} 审查 · 先预览`" :aria-label="`${dirty ? '保存并使用 ' : ''}${engineName} 审查 · 先预览`" @click="emit('preview')">{{ dirty ? '保存并审查' : `${engineName} 审查` }}{{ compact ? '' : ' · 先预览' }}</button></div>
    <p v-if="!review && !compact" class="field-help">以下是当前版本的本地发现；点击“本地复查并保存”后可以管理状态和导出报告。</p>
  </section>
  <component :is="compact ? 'details' : 'div'" class="review-tools">
  <summary v-if="compact">审查工具<span v-if="hasActiveFilters"> · 筛选中</span></summary>
  <div v-if="compact" class="review-local-tools"><button class="button" :disabled="busy" @click="emit('local')">本地复查并保存</button><span class="badge">{{ reportLabel }}</span></div>
  <details class="review-report-details" :open="!compact"><summary>报告与导出<span v-if="review"> · {{ displayDate(review.created_at || review.report?.created_at) }}</span></summary>
    <select v-if="reviews.length" :value="review?.id || ''" :disabled="busy" aria-label="切换审查报告" @change="emit('load', $event.target.value)"><option v-for="item in reviews" :key="item.id" :value="item.id">{{ displayDate(item.created_at || item.report?.created_at) }} · {{ (item.mode || item.report?.mode) === 'local' ? '本地' : '模型' }}</option></select>
    <p v-if="!review" class="field-help">本地复查并保存后，可管理处理状态和导出报告。</p>
    <div v-if="review" class="review-export button-row"><a class="button" :href="reviewDownloadUrl(review.id, 'md', token)" download>下载审查 Markdown</a><a class="button" :href="reviewDownloadUrl(review.id, 'json', token)" download>下载审查 JSON</a><small>处理状态与备注会随报告保存。</small></div>
    <p v-if="review?.report?.usage" class="usage-line">{{ describeUsage(review.report.usage) }}</p>
  <details v-if="review?.report?.limitations?.length" class="card boundaries"><summary>处理记录</summary><ul><li v-for="(item, index) in review.report.limitations" :key="index">{{ item }}</li></ul></details>
  <details v-if="review?.report?.specification?.text" class="card boundaries"><summary>生成这份报告时采用的需求：{{ review.report.specification.title || '项目需求' }}</summary><p>{{ specificationSources[review.report.specification.source] || '需求来源未标明' }} · {{ review.report.specification.version || '未填写版本' }} · {{ review.report.specification.confirmed_by || '未填写确认人' }}</p><pre class="finding-evidence">{{ review.report.specification.text }}</pre></details>
  <details v-if="checkedTasks.length" class="card boundaries"><summary>本次检查项目 · {{ checkedTasks.length }} 项</summary><ul class="coverage-tasks"><li v-for="item in checkedTasks" :key="item.id"><span class="badge">{{ dimensionNames[item.dimension] || '其他方向' }}</span><strong>{{ coverageNames[item.status] || item.status }}</strong><p>{{ item.instruction }}</p></li></ul></details>
  </details>
  <details class="review-filter-details" :open="!compact"><summary>筛选问题<span> · {{ filtered.length }} / {{ all.length }}</span></summary>
  <section class="card dimension-filters">
    <div class="dimension-summary"><strong>按审查方向筛选</strong><span v-for="(label, value) in dimensionNames" :key="value">{{ label }} {{ summary.counts[value] }}</span><span>未归类 {{ summary.unclassified }}</span></div>
    <div class="button-row"><label v-for="(label, value) in dimensionNames" :key="value" class="checkbox-label"><input v-model="dimensions" type="checkbox" :value="value">{{ label }}</label><select v-model="dimensionMode" aria-label="方向匹配方式"><option value="any">符合任一所选方向</option><option value="all">同时符合所选方向</option></select><label class="checkbox-label"><input v-model="unclassified" type="checkbox">只看未归类</label><label class="checkbox-label"><input v-model="groupByPrimary" type="checkbox">按主方向排列</label></div>
    <p class="field-help">共 {{ summary.total }} 条独立建议，可按多个方向筛选。</p>
  </section>
  <div class="review-filters"><input v-model="query" type="search" placeholder="搜索问题或建议" aria-label="搜索审查问题"><select v-model="severity" aria-label="筛选严重度"><option value="">全部严重度</option><option v-for="(label, key) in severityNames" :key="key" :value="key">{{ label }}</option></select><select v-model="path" aria-label="筛选问题文件"><option value="">全部文件</option><option v-for="item in paths" :key="item">{{ item }}</option></select><select v-model="status" aria-label="筛选处理状态"><option value="">全部状态</option><option v-for="(label, key) in statusNames" :key="key" :value="key">{{ label }}</option></select></div>
  <label class="verification-filter">核查结论<select v-model="verification" aria-label="筛选核查结论"><option value="">全部核查结论</option><option v-for="(label, value) in verificationNames" :key="value" :value="value">{{ label }}</option></select></label>
  <button class="text-button" type="button" @click="clearFilters">清空筛选</button>
  </details>
  <slot name="settings"/>
  </component>
  <div v-if="compact && filtered.length" class="review-selection">
    <button class="button" :disabled="selectedPosition <= 0" @click="moveSelection(-1)" aria-label="上一条审查问题">上一条</button>
    <select :value="selectedEntry?.index ?? -1" aria-label="选择审查问题" @change="selectFinding(Number($event.target.value))"><option v-if="!selectedEntry" :value="-1" disabled>选择一个问题</option><option v-for="({ finding, index }, position) in filtered" :key="index" :value="index">{{ position + 1 }} / {{ filtered.length }} · {{ finding.title }}</option></select>
    <button class="button" :disabled="selectedPosition >= filtered.length - 1" @click="moveSelection(1)" aria-label="下一条审查问题">下一条</button>
  </div>
  <p v-if="!compact" class="results-heading">显示 {{ filtered.length }} / {{ all.length }} 条建议 · 待处理 {{ all.filter(item => (item.status || 'new') === 'new').length }} 条</p>
  <section v-for="{ finding, index } in visible" :key="`${review?.id || 'local'}:${index}`" class="card review-finding">
    <h3 v-if="compact" class="compact-finding-title">{{ finding.title }}</h3>
    <button v-if="compact" class="text-button finding-source-link" @click="emit('locate', finding.path, finding.start_line, finding.end_line)">{{ finding.path }}:{{ finding.start_line }}<template v-if="finding.end_line > finding.start_line">–{{ finding.end_line }}</template> · 定位源码 ↗</button>
    <div v-if="compact" class="review-answer"><h4>修改建议</h4><p class="review-recommendation">{{ finding.recommendation }}</p></div>
    <div v-if="compact && review" class="button-row finding-disposition"><button v-for="(label, value) in statusNames" :key="value" class="button" :class="{ primary: (finding.status || 'new') === value }" :disabled="busy || (finding.status || 'new') === value" @click="emit('status', index, value, noteFor(index, finding))">{{ label }}</button>
      <button v-if="noteFor(index, finding).trim() !== (finding.judgment_note || '')" class="button" :disabled="busy" @click="emit('status', index, finding.status || 'new', noteFor(index, finding))">保存依据</button>
    </div>
    <component :is="compact ? 'details' : 'div'" class="finding-details">
    <summary v-if="compact">问题详情</summary>
    <div class="card-heading"><div><span class="badge" :class="{ amber: ['critical', 'high', 'medium'].includes(finding.severity) }">{{ severityNames[finding.severity] || finding.severity }}</span><span class="badge">{{ finding.source === 'ruff' ? 'Ruff 本地规则' : finding.source === 'static' ? '本地规则' : ['deepseek', 'openai', 'ai', 'llm'].includes(finding.source) ? '模型建议' : finding.source || '来源未标明' }}</span><h3 v-if="!compact">{{ finding.title }}</h3></div><span class="badge" :class="{ green: finding.status === 'accepted' }">{{ statusNames[finding.status || 'new'] || finding.status }}</span></div>
    <div class="finding-tags"><span v-for="value in normalizeDimensions(finding.review_dimensions)" :key="value" class="badge">{{ dimensionNames[value] }}{{ finding.primary_dimension === value ? ' · 主方向' : '' }}</span><span v-if="!normalizeDimensions(finding.review_dimensions).length" class="badge">未归类</span><span v-if="finding.verification_record" class="badge" :class="{ green: finding.verification_status === 'supported', amber: finding.verification_status === 'refuted' }">{{ verificationNames[finding.verification_status || 'unverified'] || '核查状态未知' }}</span><span v-if="finding.category" class="badge">{{ ({ correctness: '错误风险', redundancy: '冗余', optimization: '优化' })[finding.category] || finding.category }}</span></div>
    <p v-if="origins[index]" class="field-help">位置归属：{{ ({ changed: '本次变更行', impact: '相关影响范围', outside: '所选影响范围之外' })[origins[index].origin] || '尚未确定' }}</p>
    <button v-if="!compact" class="text-button finding-source-link" @click="emit('locate', finding.path, finding.start_line, finding.end_line)">{{ finding.path }}:{{ finding.start_line }}<template v-if="finding.end_line > finding.start_line">–{{ finding.end_line }}</template> · 定位源码 ↗</button>
    <p v-if="compact && finding.condition" class="finding-condition">触发条件：{{ finding.condition }}</p>
    <div v-if="finding.evidence || finding.related_evidence || finding.evidence_locations?.length" class="finding-code-evidence">
    <h4 v-if="compact" class="finding-detail-label">代码与关联证据</h4>
    <pre v-if="finding.evidence" class="finding-evidence">{{ finding.evidence }}</pre>
    <template v-if="finding.related_evidence">
      <button class="text-button" @click="emit('locate', finding.related_evidence.path, finding.related_evidence.start_line, finding.related_evidence.end_line)">第二处证据 · {{ finding.related_evidence.path }}:{{ finding.related_evidence.start_line }}–{{ finding.related_evidence.end_line }} ↗</button>
      <pre class="finding-evidence">{{ finding.related_evidence.evidence }}</pre>
    </template>
    <details v-if="finding.evidence_locations?.length"><summary>查看完整证据链（{{ finding.evidence_locations.length }} 处）</summary><div v-for="(location, locationIndex) in finding.evidence_locations" :key="locationIndex"><button class="text-button" @click="emit('locate', location.path, location.start_line, location.end_line)">{{ roleNames[location.role] || '关联证据' }} · {{ location.path }}:{{ location.start_line }}–{{ location.end_line }} ↗</button><pre class="finding-evidence">{{ location.evidence }}</pre></div></details>
    </div>
    <p v-if="!compact && finding.condition">触发条件：{{ finding.condition }}</p>
    <details v-if="finding.assumptions?.length"><summary>相关前提（{{ finding.assumptions.length }}）</summary><ul><li v-for="(item, position) in finding.assumptions" :key="position">{{ item }}</li></ul></details>
    <details v-if="finding.spec_refs?.length"><summary>引用的需求依据</summary><p v-for="id in finding.spec_refs" :key="id">{{ review?.report?.specification?.id === id ? review.report.specification.title || '项目需求' : id }}</p><pre v-if="review?.report?.specification" class="finding-evidence">{{ review.report.specification.text }}</pre><p v-else class="field-help">需求正文未随此报告提供，请查看原始报告来源。</p></details>
    <p v-if="!compact" class="review-recommendation">建议：{{ finding.recommendation }}</p>
    <template v-if="review">
      <div class="finding-judgment">
      <label class="judgment-field">人工判断依据（选填）
        <textarea rows="2" :value="noteFor(index, finding)" @input="noteDrafts[index] = $event.target.value" placeholder="记录哪行代码支持或推翻了这条建议"/>
      </label>
      </div>
      <div v-if="!compact" class="button-row finding-disposition"><button v-for="(label, value) in statusNames" :key="value" class="button" :class="{ primary: (finding.status || 'new') === value }" :disabled="busy || (finding.status || 'new') === value" @click="emit('status', index, value, noteFor(index, finding))">{{ label }}</button>
        <button v-if="noteFor(index, finding).trim() !== (finding.judgment_note || '')" class="button" :disabled="busy" @click="emit('status', index, finding.status || 'new', noteFor(index, finding))">保存依据</button>
      </div>
      <details class="verification-editor"><summary>记录核查结论与修复证据</summary>
        <p class="field-help">记录核查结论，可关联测试结果和修复提交。</p>
        <div v-if="finding.verification_record" class="notice neutral"><strong>{{ finding.verification_record.fix_verified ? '已登记修复验证' : '已有核查记录' }}</strong><p>{{ methodNames[finding.verification_record.method] || '人工核查' }} · {{ displayDate(finding.verification_record.created_at || finding.verification_record.recorded_at) }}</p><p>{{ finding.verification_record.note }}</p><p v-if="finding.verification_record.fix_commit">修复提交：{{ finding.verification_record.fix_commit }}</p><p v-if="finding.verification_record.evidence_ids?.length">已关联 {{ finding.verification_record.evidence_ids.length }} 份外部记录。</p></div>
        <div v-if="hasVerificationConflict(index, finding)" class="notice error" role="alert"><p>这条意见已有更新的核查记录。原草稿未提交，请先核对上方最新记录，再重新填写。</p><button class="button" :disabled="busy" @click="delete verificationDrafts[index]">按最新记录重新填写</button></div>
        <div class="manual-options"><label>核查结论<select aria-label="核查结论" :value="verificationDraft(index, finding).verification_status" :disabled="busy" @change="setVerification(index, finding, 'verification_status', $event.target.value)"><option v-for="(label, value) in verificationNames" :key="value" :value="value">{{ label }}</option></select></label><label>依据类型<select aria-label="依据类型" :value="verificationDraft(index, finding).method" :disabled="busy" @change="setVerification(index, finding, 'method', $event.target.value)"><option value="human_review">人工对照代码与需求</option><option value="user_test">外部测试记录</option><option value="user_benchmark">外部性能记录</option></select></label></div>
        <label class="judgment-field">核查理由<textarea rows="3" :value="verificationDraft(index, finding).note" :disabled="busy" @input="setVerification(index, finding, 'note', $event.target.value)" placeholder="填写核查过程和结果"/></label>
        <label class="judgment-field">修复提交（选填）<input :value="verificationDraft(index, finding).fix_commit" :disabled="busy" @input="setVerification(index, finding, 'fix_commit', $event.target.value)" placeholder="填写修复后的完整提交标识"/></label><p class="field-help">登记修复时，关联修复提交和对应的测试或性能记录。</p>
        <fieldset class="evidence-choices"><legend>关联外部证据</legend><label v-for="item in evidence" :key="item.id" class="checkbox-label"><input type="checkbox" :checked="verificationDraft(index, finding).evidence_ids.includes(item.id)" :disabled="busy" @change="toggleEvidence(index, finding, item.id)">{{ item.summary || item.title || '外部记录' }} · {{ ({ benchmark: '性能记录', test: '测试记录', profile: '热点摘要' })[item.kind] || '外部记录' }} · {{ item.match_status === 'matched' ? '版本匹配' : '版本不匹配' }} · {{ ({ passed: '外部通过', failed: '外部失败', not_run: '未运行' })[item.status] || '执行状态未知' }}</label><p v-if="!evidence.length" class="field-help">尚无外部记录。可在“需求与验证”导入。</p></fieldset>
        <div class="button-row"><button class="button primary" :disabled="busy || !verificationDraft(index, finding).note.trim() || hasVerificationConflict(index, finding)" @click="emit('verify', index, verificationDraft(index, finding), () => { delete verificationDrafts[index] })">保存核查记录</button><button class="text-button" @click="emit('production')">管理需求与验证证据 →</button></div>
      </details>
    </template>
    </component>
  </section>
  <div v-if="compact && filtered.length && !selectedEntry" class="empty-small">当前文件没有选中的审查问题，可从左侧问题列表选择。</div>
  <div v-if="!filtered.length" class="card empty-small">{{ all.length ? '没有符合筛选条件的建议，可清空筛选。' : '本次检查未发现问题。' }}</div>
  <div v-if="!compact && filtered.length > 50" class="button-row"><button class="button" :disabled="page === 0" @click="page--">上一页</button><span>第 {{ page + 1 }} / {{ Math.ceil(filtered.length / 50) }} 页</span><button class="button" :disabled="(page + 1) * 50 >= filtered.length" @click="page++">下一页</button></div>
  </div>
</template>

<style scoped>
.judgment-field { display: grid; gap: .35rem; margin: .75rem 0; }
.judgment-field textarea { padding: .5rem; font: inherit; resize: vertical; }
.review-report-details, .review-filter-details { margin-bottom: 16px; }
.review-report-details > summary, .review-filter-details > summary { cursor: pointer; color: var(--muted); padding: 9px 0; font-size: 12px; }
.review-selection { display: grid; grid-template-columns: auto minmax(0, 1fr) auto; align-items: center; gap: 6px; margin-bottom: 16px; }
.review-selection select { min-width: 0; width: 100%; }
.review-panel-compact { color: var(--ink); }
.review-panel-compact .card { padding: 16px 0; margin: 0; border: 0; border-radius: 0; box-shadow: none; background: transparent; }
.review-panel-compact .review-actions { display: flex; flex-direction: column; align-items: stretch; gap: 10px; padding-top: 0; padding-bottom: 8px; }
.review-panel-compact .review-actions .card-heading { align-items: center; margin: 0; gap: 8px; flex-wrap: wrap; }
.review-panel-compact .review-actions h2 { font-size: 15px; font-weight: 600; letter-spacing: 0; }
.review-panel-compact .review-primary-actions { display: flex; flex-wrap: wrap; width: 100%; min-width: 0; margin: 0; }
.review-panel-compact .review-primary-actions .button { min-width: 0; justify-content: center; padding: 7px 10px; border-radius: 8px; font-size: 12px; font-weight: 500; line-height: 1.5; white-space: nowrap; }
.review-panel-compact .review-tools > summary { padding: 5px 0; color: var(--muted); cursor: pointer; font-size: 12px; font-weight: 400; }
.review-panel-compact .review-tools[open] > summary { color: var(--ink); margin-bottom: 8px; }
.review-panel-compact .review-local-tools { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin-bottom: 5px; }
.review-panel-compact .review-local-tools .button { font-size: 12px; padding: 6px 10px; }
.review-panel-compact .review-report-details, .review-panel-compact .review-filter-details { margin-bottom: 0; border: 0; }
.review-panel-compact .review-report-details > summary, .review-panel-compact .review-filter-details > summary { padding: 7px 0; color: var(--muted); font-weight: 400; }
.review-panel-compact summary::marker { color: var(--muted); font-size: 10px; }
.review-panel-compact .review-report-details > select { width: 100%; margin-bottom: 8px; }
.review-panel-compact .review-filter-details > .text-button { margin: 8px 0; }
.review-panel-compact .review-selection { padding: 10px 0 13px; margin-bottom: 0; border-bottom: 1px solid var(--line); }
.review-panel-compact .review-selection .button { padding: 5px 4px; border-color: transparent; background: transparent; color: var(--muted); font-size: 12px; font-weight: 400; white-space: nowrap; }
.review-panel-compact .review-selection .button:hover:not(:disabled) { color: var(--ink); background: var(--soft); }
.review-panel-compact .review-selection select { padding: 6px 7px; border-color: transparent; background-color: var(--soft); font-size: 12px; color: var(--ink); }
.review-panel-compact .review-filters, .review-panel-compact .manual-options { grid-template-columns: minmax(0, 1fr); }
.review-panel-compact .review-filters > *, .review-panel-compact .verification-filter > select { min-width: 0; width: 100%; }
.review-panel-compact .verification-filter { display: grid; gap: 5px; }
.review-panel-compact .dimension-summary { gap: 6px; flex-wrap: wrap; }
.review-panel-compact .review-finding h3 { color: var(--ink); font-size: 18px; font-weight: 600; line-height: 1.55; letter-spacing: -.01em; }
.review-panel-compact .compact-finding-title { margin: 0 0 11px; }
.review-panel-compact .review-finding .card-heading { display: flex; flex-wrap: wrap; align-items: center; gap: 5px; margin-bottom: 6px; }
.review-panel-compact .review-finding .card-heading > div { display: flex; flex-wrap: wrap; gap: 5px; }
.review-panel-compact .review-finding .finding-tags { margin: 0 0 8px; gap: 5px; }
.review-panel-compact .badge { padding: 2px 7px; border: 0; border-radius: 5px; background: var(--soft); color: var(--muted); font-size: 11px; font-weight: 400; line-height: 1.7; }
.review-panel-compact .badge + .badge { margin-left: 0; }
.review-panel-compact .badge.amber { background: #f4efe6; color: #896d42; }
.review-panel-compact .badge.green { background: #edf2ee; color: #557260; }
.review-panel-compact .review-finding .text-button { text-align: left; overflow-wrap: anywhere; }
.review-panel-compact .finding-source-link { display: block; padding: 0; color: var(--blue); font-size: 12px; font-weight: 400; line-height: 1.7; }
.review-panel-compact .review-finding pre { padding: 12px 14px; background: var(--soft); border: 0; border-radius: 8px; white-space: pre-wrap; overflow-wrap: anywhere; }
.review-panel-compact .review-answer { margin: 18px 0 16px; }
.review-panel-compact .review-answer h4 { margin: 0 0 7px; color: var(--ink); font-size: 12px; line-height: 1.5; font-weight: 500; }
.review-panel-compact .review-recommendation { margin: 0; color: var(--ink); font-size: 14px; font-weight: 400; line-height: 1.85; white-space: pre-line; overflow-wrap: anywhere; }
.review-panel-compact .finding-condition { font-size: 12px; color: var(--muted); line-height: 1.8; margin: 0 0 14px; }
.review-panel-compact .finding-detail-label { margin: 14px 0 6px; font-size: 12px; font-weight: 500; color: var(--muted); }
.review-panel-compact .evidence-choices { min-width: 0; }
.review-panel-compact .review-finding > details { margin: 7px 0; }
.review-panel-compact .review-finding > details > summary { padding: 3px 0; color: var(--muted); font-size: 12px; line-height: 1.7; font-weight: 400; }
.review-panel-compact .review-finding > details[open] > summary { color: var(--ink); margin-bottom: 8px; }
.review-panel-compact .finding-disposition { gap: 7px; margin: 13px 0 16px; }
.review-panel-compact .finding-disposition .button { padding: 5px 10px; border-radius: 7px; color: var(--muted); font-size: 12px; font-weight: 400; }
.review-panel-compact .finding-disposition .button.primary { color: var(--ink); background: var(--soft); border-color: var(--line); opacity: 1; }
</style>
