<script setup>
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { layoutGraph, modelProvider, providerName } from '../utils.js'
import { captureIntentContext, intentFingerprint, intentPreviewPayload, intentCostError, intentDiffLines, intentChangeName, intentCallKey, intentCallKeys, intentUsageText } from '../intent-workflow.js'

const checkGroup = ref('new')
const checkGroups = [{ id: 'new', name: '本次新增' }, { id: 'existing', name: '原有问题' }, { id: 'resolved', name: '已解决' }]
const checks = computed(() => proposal.value?.checks)
const checkRows = computed(() => checks.value?.[checkGroup.value] || [])
function showEditFor(row) {
  const index = changedFiles.value.findIndex(edit => edit.path === row.path)
  if (index < 0) return
  selectedFile.value = index
  detailTab.value = 'diff'
}
const splitView = ref(typeof window !== 'undefined')
const ProjectMemory = defineAsyncComponent(() => import('./ProjectMemory.vue'))
const memoryOpen = ref(false), includePaths = ref([]), planNote = ref(''), fileQuery = ref('')
const mergeError = ref(false)
const ProposalMerge = defineAsyncComponent({
  loader: () => import('./ProposalMerge.vue'),
  onError(error, retry, fail) { mergeError.value = true; fail() },
})
const props = defineProps({
  continueToRun: Boolean,
  localFolder: Boolean,
  context: { type: Object, default: () => ({}) },
  model: { type: String, default: 'deepseek-flash' },
  models: { type: Array, default: () => [] },
  maxCostUsd: { type: [String, Number], default: '10' },
  configuredKey: { type: Function, default: () => false },
  api: { type: Function, required: true },
  runJob: { type: Function, required: true },
  busy: Boolean,
  jobError: { type: String, default: '' },
  initialMode: { type: String, default: 'ai' },
})
const emit = defineEmits(['close', 'configure', 'applied', 'demo-created', 'locate', 'continue-to-run'])
const dialog = ref(null), localError = ref(''), working = ref(false), stage = ref('requirements')
const prepared = ref(null), proposal = ref(null), snapshot = ref(null), baseline = ref('')
const scanning = ref(false), preparedFingerprint = ref('')
const savedNotebook = ref(null), notebookError = ref(''), notebookLoading = ref(false)
const unusable = ref(false)
const failureStage = ref('')
const localModel = ref(''), localModels = ref([]), discovering = ref(false), discoveryError = ref('')
const selectedModel = ref(props.model), maxCostUsd = ref(String(props.maxCostUsd)), mode = ref(props.initialMode)
const detailTab = ref('diff'), selectedFile = ref(0), graphQuery = ref(''), graphPath = ref('')
const stateText = ref(''), selectedRequirement = ref(null)
let sequence = 0, notebookSequence = 0, mounted = false, previousFocus = null, refreshTimer = null
const currentFingerprint = computed(() => intentFingerprint(props.context))
const stale = computed(() => Boolean(baseline.value && baseline.value !== currentFingerprint.value))
const invalidNotice = computed(() => {
  if (failureStage.value || localError.value) return ''
  if (stale.value) return '代码或项目版本已经变化，请重新扫描。未保存内容不会被覆盖。'
  return unusable.value ? '当前预览已失效，请重新扫描。未保存内容不会被覆盖。' : ''
})
const retryLabel = computed(() => failureStage.value ? '重新预览' : '重新扫描')
const locked = computed(() => working.value || props.busy)
const currentPreviewFingerprint = computed(() => JSON.stringify([currentFingerprint.value, selectedModel.value, localModel.value, mode.value, String(maxCostUsd.value), includePaths.value, planNote.value]))
const rankedFiles = computed(() => {
  const search = fileQuery.value.trim().toLowerCase()
  return (prepared.value?.context_map || []).filter(item => item.path.toLowerCase().includes(search))
})
const tokenComparison = computed(() => {
  const { full_estimated_tokens: full, estimated_tokens: picked } = prepared.value?.context_stats || {}
  if (!previewFresh.value || !Number.isFinite(full) || !Number.isFinite(picked) || full <= 0) return ''
  const delta = full - picked
  return `输入估算 · 全部源码 ${full} → 当前 ${picked} Token · ${delta === 0 ? '相同' : (delta > 0 ? '减少 ' : '增加 ') + Math.abs(delta) + ' (' + Math.abs(delta / full * 100).toFixed(1) + '%)'}`
})
const previewFresh = computed(() => Boolean(prepared.value && preparedFingerprint.value === currentPreviewFingerprint.value && !stale.value && !unusable.value))
const costError = computed(() => intentCostError(maxCostUsd.value, mode.value))
const budgetError = computed(() => costError.value || (previewFresh.value && (prepared.value.generation_allowed === false || prepared.value.budget_error)
  ? prepared.value.budget_error || '当前费用上限不足，请调整后重试。' : ''))
const hasKey = computed(() => props.configuredKey(modelProvider(selectedModel.value)))
const changedFiles = computed(() => proposal.value?.edits || [])
const createdFileCount = computed(() => changedFiles.value.filter(edit => edit.action === 'create').length)
const activeEdit = computed(() => changedFiles.value[selectedFile.value] || changedFiles.value[0])
const canSplit = computed(() => !mergeError.value && typeof activeEdit.value?.before === 'string' &&
  typeof activeEdit.value?.after === 'string' && activeEdit.value.before.length + activeEdit.value.after.length <= 180000)
const draftPaths = computed(() => (snapshot.value?.drafts || []).map(draft => draft.path))
const fileActionName = edit => edit?.action === 'create' ? '新建文件' : '修改文件'
const diffLines = computed(() => intentDiffLines(activeEdit.value?.diff))
const requirements = computed(() => proposal.value?.requirements || prepared.value?.requirements || [])
const generationBlockReason = computed(() => {
  if (stale.value || unusable.value) return failureStage.value ? '请重新预览后再次确认生成。' : '当前预览已失效，请重新扫描需求块。'
  if (mode.value === 'ollama' && (!localModel.value || discovering.value)) return '请先读取并选择本地模型。'
  if (budgetError.value) return budgetError.value
  if (localError.value) return localError.value
  if (scanning.value) return '正在更新本地预览，请稍候。'
  if (!previewFresh.value) return '请重新扫描需求块，确认当前模型和费用。'
  if (!requirements.value.length) return '没有可生成的需求块。'
  return ''
})
const canGenerate = computed(() => !locked.value && !generationBlockReason.value)
const limits = computed(() => [...new Set([...(prepared.value?.warnings || []), ...(proposal.value?.warnings || [])])])
const graphs = computed(() => {
  const before = proposal.value?.program_before || {}, after = proposal.value?.program_after || {}
  const beforeKeys = intentCallKeys(before), afterKeys = intentCallKeys(after)
  return [{ id: 'before', title: '修改前', program: before, other: afterKeys }, { id: 'after', title: '修改后', program: after, other: beforeKeys }]
    .map(item => {
      const calls = item.program.calls || [], connected = new Set(calls.flatMap(call => [call.source, call.target]))
      const functions = (item.program.symbols || []).filter(symbol => symbol.kind !== 'module' && (symbol.kind !== 'class' || connected.has(symbol.id)))
      const graph = layoutGraph(functions, calls, graphQuery.value, graphPath.value)
      return { ...item, graph }
    })
})
const graphFiles = computed(() => [...new Set(graphs.value.flatMap(item => (item.program.files || []).map(file => file.path)))])
const usageText = computed(() => intentUsageText(proposal.value?.usage, mode.value))
const post = (path, body) => props.api(path, { method: 'POST', body: JSON.stringify(body) })

async function loadNotebook() {
  const revisionId = props.context.revision_id, request = ++notebookSequence
  if (!revisionId) return
  notebookLoading.value = true; notebookError.value = ''
  try {
    const result = await props.api(`/generation/notebook/${encodeURIComponent(revisionId)}`)
    if (!mounted || request !== notebookSequence || props.context.revision_id !== revisionId) return
    savedNotebook.value = { revision_id: revisionId, memory: result.memory || '' }
  } catch (error) {
    if (mounted && request === notebookSequence) notebookError.value = error?.message || '读取已保存记事本失败。'
  } finally { if (request === notebookSequence) notebookLoading.value = false }
}

function dismiss() {
  if (locked.value) return
  dialog.value?.close()
  emit('close')
}

function fail(error) { localError.value = error?.message || String(error) }

function cancelRefresh() { if (refreshTimer !== null) { clearTimeout(refreshTimer); refreshTimer = null } }

function resetOptions(delay = 0) {
  cancelRefresh()
  const request = ++sequence
  preparedFingerprint.value = ''; scanning.value = false
  proposal.value = null
  stage.value = 'requirements'; localError.value = ''; unusable.value = false; failureStage.value = ''
  if (!working.value) stateText.value = ''
  // Keep recognized requirements visible. Only the local sending estimate is
  // replaced, and a previous preview ID becomes unusable synchronously.
  if (!mounted || locked.value) return
  scanning.value = true; stateText.value = '正在按当前设置更新本地预览，已识别需求保留…'
  const refresh = () => { if (mounted && request === sequence && !locked.value) { refreshTimer = null; prepare() } }
  if (delay) refreshTimer = setTimeout(refresh, delay)
  else nextTick(refresh)
}
async function discoverModels() {
  if (locked.value || discovering.value) return
  discovering.value = true; discoveryError.value = ''
  try {
    const { models } = await props.api('/ollama/models')
    if (!mounted || mode.value !== 'ollama') return
    localModels.value = models
    if (!models.includes(localModel.value)) localModel.value = ''
    if (!models.length) discoveryError.value = '没有可用的本地模型，请先在 Ollama 中准备代码模型。'
  } catch (e) {
    localModel.value = ''; localModels.value = []; discoveryError.value = e.message
  } finally { discovering.value = false }
}
watch([selectedModel, localModel, mode], () => resetOptions(), { flush: 'sync' })
watch(maxCostUsd, () => resetOptions(250), { flush: 'sync' })
watch(includePaths, () => resetOptions(150), { flush: 'sync' })
watch(planNote, () => resetOptions(400), { flush: 'sync' })
watch(() => props.context.revision_id, () => {
  ++notebookSequence; savedNotebook.value = null; notebookError.value = ''; notebookLoading.value = false
  includePaths.value = []; planNote.value = ''; fileQuery.value = ''; memoryOpen.value = false
}, { flush: 'sync' })
watch(currentFingerprint, () => {
  cancelRefresh()
  ++sequence; preparedFingerprint.value = ''; scanning.value = false
  unusable.value = true
  failureStage.value = ''
  localError.value = '代码或项目版本已经变化，请重新扫描需求块。'
  if (!working.value) stateText.value = ''
}, { flush: 'sync' })

async function prepare() {
  if (locked.value) return
  cancelRefresh()
  const request = ++sequence
  if (mode.value === 'ollama' && !localModel.value) {
    scanning.value = false; preparedFingerprint.value = ''; stateText.value = ''
    return
  }
  const fingerprint = currentPreviewFingerprint.value
  scanning.value = true; localError.value = ''; stateText.value = prepared.value ? '正在按当前设置更新本地预览，已识别需求保留…' : '正在扫描项目中的需求块…'
  proposal.value = null; preparedFingerprint.value = ''; stage.value = 'requirements'; unusable.value = false; failureStage.value = ''
  snapshot.value = captureIntentContext(props.context)
  baseline.value = intentFingerprint(snapshot.value)
  try {
    const payload = intentPreviewPayload(snapshot.value, { model: mode.value === 'ollama' ? localModel.value : selectedModel.value, maxCostUsd: maxCostUsd.value, mode: mode.value })
    if (includePaths.value.length) payload.include_paths = [...includePaths.value]
    if (planNote.value.trim()) payload.plan_note = planNote.value.trim()
    const result = await post('/generation/preview', payload)
    if (request !== sequence || !mounted || fingerprint !== currentPreviewFingerprint.value) return
    if (!result.preview_id) throw new Error('后台没有返回可用的需求预览，请重新扫描。')
    prepared.value = result
    preparedFingerprint.value = fingerprint
    if (!result.requirements?.some(item => item.id === selectedRequirement.value)) selectedRequirement.value = result.requirements?.[0]?.id || null
  } catch (error) { if (request === sequence && mounted) { fail(error); loadNotebook() } }
  finally { if (request === sequence) { scanning.value = false; stateText.value = '' } }
}

async function generate() {
  if (locked.value) return
  if (generationBlockReason.value) {
    if (!scanning.value && !costError.value && previewFresh.value) localError.value = generationBlockReason.value
    return
  }
  if (mode.value === 'ai' && !hasKey.value) { emit('configure', modelProvider(selectedModel.value)); return }
  working.value = true; localError.value = ''; failureStage.value = ''; stateText.value = '正在生成并核对代码改动…'
  const request = ++sequence, previewId = prepared.value.preview_id
  const fingerprint = currentPreviewFingerprint.value
  preparedFingerprint.value = '' // Server previews are consumed by one generation attempt.
  let completed = false
  try {
    await props.runJob(() => {
      if (request !== sequence || fingerprint !== currentPreviewFingerprint.value) throw new Error('代码或生成设置已变化，请重新扫描需求块。')
      return post('/generation/generate', { preview_id: previewId })
    }, result => {
      if (request !== sequence || !mounted) return
      if (!result.proposal_id) throw new Error('后台未返回可应用的代码方案。')
      proposal.value = result; checkGroup.value = 'new'; stage.value = 'proposal'; detailTab.value = 'diff'; selectedFile.value = 0
      completed = true
    })
    if (!completed && mounted && request === sequence) localError.value = props.jobError || '后台没有返回可用的代码方案。'
  } catch (error) { if (mounted && request === sequence) fail(error) }
  finally {
    working.value = false; stateText.value = ''
    if (!completed) { unusable.value = true; if (mounted && request === sequence) failureStage.value = 'generate' }
  }
}

async function apply(goToRun = false) {
  if (locked.value || !proposal.value) return
  if (stale.value || unusable.value) { localError.value = '代码或项目版本已变化，或当前方案已失效。请重新预览，当前方案不会应用。'; return }
  const capture = snapshot.value, current = proposal.value
  working.value = true; localError.value = ''; failureStage.value = ''; stateText.value = '正在应用全部改动…'
  let completed = false
  try {
    await props.runJob(() => {
      if (intentFingerprint(props.context) !== baseline.value) throw new Error('编辑内容已变化，请重新生成。')
      return post('/generation/apply', { proposal_id: current.proposal_id, revision_id: current.revision_id })
    }, async result => {
      if (!result.revision_id) throw new Error('后台没有返回应用后的项目版本。')
      completed = true
      // App reconciles only captured, unchanged buffers after the backend commit.
      if (goToRun === true) emit('continue-to-run')
      emit('applied', { result, snapshot: capture, openRun: goToRun === true })
    })
    if (!completed && mounted) localError.value = props.jobError || '改动未应用，请核对提示后重试。'
  } catch (error) { fail(error) }
  finally { working.value = false; stateText.value = ''; if (!completed) { unusable.value = true; failureStage.value = 'apply' } }
}

async function createDemo() {
  if (locked.value) return
  ++sequence; cancelRefresh(); scanning.value = false; preparedFingerprint.value = ''
  working.value = true; localError.value = ''; failureStage.value = ''; stateText.value = '正在创建独立示例项目…'
  let completed = false
  try {
    await props.runJob(() => post('/generation/demo', {}), result => { completed = true; emit('demo-created', result) })
    if (!completed && mounted) localError.value = props.jobError || '示例创建未完成。'
  } catch (error) { fail(error) }
  finally { working.value = false; stateText.value = '' }
}

function locateRequirement(requirement) {
  selectedRequirement.value = requirement.id
}
const selectedBlock = computed(() => requirements.value.find(item => item.id === selectedRequirement.value) || requirements.value[0])
const plan = computed(() => prepared.value?.plan)
const selectedPlan = computed(() => plan.value?.items?.find(item => item.id === selectedBlock.value?.id))
function curve(edge) {
  if (edge.from.id === edge.to.id) return `M ${edge.from.x + 258} ${edge.from.y + 20} C ${edge.from.x + 300} ${edge.from.y - 22}, ${edge.from.x + 300} ${edge.from.y + 92}, ${edge.from.x + 258} ${edge.from.y + 50}`
  if (edge.from.x === edge.to.x) {
    const x = edge.from.x + 258, y1 = edge.from.y + 33, y2 = edge.to.y + 33
    const bend = x + 50 + Math.min(50, Math.abs(y2 - y1) / 5)
    return `M ${x} ${y1} C ${bend} ${y1}, ${bend} ${y2}, ${x} ${y2}`
  }
  const x1 = edge.from.x + 258, y1 = edge.from.y + 33, x2 = edge.to.x, y2 = edge.to.y + 33
  const delta = x2 > x1 ? Math.max(35, (x2 - x1) / 2) : 45
  return `M ${x1} ${y1} C ${x1 + delta} ${y1}, ${x2 - delta} ${y2}, ${x2} ${y2}`
}
function edgeColor(edge, graph) {
  return graph.other.has(intentCallKey(edge, graph.program)) ? '#8d9da8' : graph.id === 'after' ? '#37785a' : '#bc6662'
}
function focusRequirement() {
  if (locked.value || !selectedBlock.value) return
  emit('locate', { path: selectedBlock.value.path, line: selectedBlock.value.start_line, endLine: selectedBlock.value.end_line })
  dismiss()
}

onMounted(async () => {
  mounted = true; previousFocus = document.activeElement
  await nextTick()
  dialog.value?.showModal()
  if (props.context.revision_id) prepare()
})
onBeforeUnmount(() => { mounted = false; ++sequence; ++notebookSequence; cancelRefresh(); dialog.value?.close(); previousFocus?.focus?.({ preventScroll: true }) })
</script>

<template>
  <dialog ref="dialog" class="generation-dialog" aria-labelledby="generation-title" @cancel.prevent="dismiss" @keydown.esc.stop.prevent="dismiss">
    <header class="generation-heading">
      <div><span class="generation-eyebrow">从需求到可检查的代码</span><h2 id="generation-title">{{ stage === 'proposal' ? '检查这次代码改动' : '生成需求块' }}</h2><p>{{ stage === 'proposal' ? '逐项查看新建与修改的文件、函数、参数和调用关系，确认后一次应用。' : '自动读取整个项目的 ## 需求块，包含所有未保存的编辑，无需选中文字。' }}</p></div>
      <button type="button" class="generation-close" aria-label="关闭需求生成" :disabled="locked" @click="dismiss">×</button>
    </header>
    <div class="generation-steps" aria-label="生成进度"><span class="active">01 识别需求</span><i>→</i><span :class="{ active: stage === 'proposal' || working }">02 生成改动</span><i>→</i><span :class="{ active: stage === 'proposal' }">03 确认应用</span><strong v-if="mode === 'demo'">本地固定演示 · 不调用模型</strong></div>
    <div v-if="invalidNotice" class="generation-alert" role="alert">{{ invalidNotice }}</div>
    <div v-if="localError" class="generation-error" role="alert"><strong v-if="failureStage">{{ failureStage === 'generate' ? '生成未完成' : '应用未完成' }}</strong><span>{{ localError }}</span><p v-if="failureStage === 'generate'">已识别需求和草稿仍然保留。“重新预览”只在本机刷新，之后需再次确认生成。</p><p v-else-if="failureStage === 'apply'">当前方案不可再次应用，草稿仍然保留。请重新预览并检查新的改动。</p></div>
    <div v-if="working || scanning" class="generation-working" role="status"><span></span>{{ stateText }}</div>

    <div v-if="stage === 'requirements'" class="generation-content">
      <div class="generation-options">
        <label>生成方式<select v-model="mode" :disabled="locked" aria-label="需求生成方式"><option value="ai">使用云端 AI 模型</option><option value="ollama">本地生成 · Ollama</option><option value="demo">本地固定示例</option></select></label>
        <label v-if="mode === 'ollama'">本地代码模型<select v-model="localModel" class="ollama-model" :disabled="locked || discovering">
          <option value="">选择已安装的模型</option><option v-for="name in localModels" :key="name" :value="name">{{ name }}</option>
        </select></label>
        <button v-if="mode === 'ollama'" type="button" class="button ollama-load" :disabled="locked || discovering" @click="discoverModels">{{ discovering ? '读取中…' : '读取本机模型' }}</button>
        <label v-if="mode === 'ai'">模型<select v-model="selectedModel" :disabled="locked" aria-label="需求生成模型"><option v-for="item in models" :key="item.id" :value="item.id">{{ item.name || item.label || item.id }}</option></select></label>
        <label v-if="mode === 'ai'">单次费用上限（美元）<input v-model="maxCostUsd" type="number" min="0.01" max="10" step="0.10" :disabled="locked" aria-label="需求生成费用上限（美元）"></label>
        <button type="button" class="button" :disabled="locked || !context.revision_id" @click="prepare">{{ prepared ? retryLabel : '扫描需求块' }}</button>
      </div>
      <p v-if="mode === 'ollama'" class="generation-small generation-retained">请先启动本机 Ollama 并准备支持 JSON 的代码模型。点击读取仅查询本机模型列表，确认生成才发送选中内容。软件不会自动下载模型或转用云端。</p>
      <p v-if="mode === 'ollama' && discoveryError" role="alert" class="generation-error">{{ discoveryError }}</p>
      <p v-if="mode === 'ai'" class="generation-small generation-retained">默认上限 $10，可调低；预算按固定 $1 = ¥7.20 换算，实际费用以服务商账单为准。</p>
      <p v-if="budgetError" class="generation-error" role="alert">{{ budgetError }} 已识别的需求仍然保留，调整费用上限后会自动更新预览。</p>
      <p v-if="prepared && !previewFresh && !failureStage && (mode !== 'ollama' || localModel)" class="generation-small generation-retained" role="status">{{ scanning ? '需求列表保留上次识别结果，当前模型的发送范围和费用正在更新。' : '以下为上次识别结果；当前预览尚未通过检查，请重新扫描后生成。' }}</p>
      <div class="generation-overview">
        <section class="generation-requirements">
          <h3>待实现的需求 <span>{{ requirements.length }}</span></h3>
          <p class="generation-small">可以新建 Python 文件（如存放商品数据的 <code>items.py</code>）、新增函数，也可以修改已有代码。生成后先检查，确认应用才会保存。</p>
          <div v-if="requirements.length" class="generation-block-list">
            <button v-for="(item, index) in requirements" :key="item.id" type="button" :class="{ selected: selectedBlock?.id === item.id }" @click="locateRequirement(item)"><span class="block-number">{{ String(index + 1).padStart(2, '0') }}</span><span><strong>{{ item.path }} <small>L{{ item.start_line }}–{{ item.end_line }}</small></strong><em>{{ item.text }}</em></span></button>
          </div>
          <div v-else class="generation-empty"><h4>{{ scanning ? '正在读取需求…' : '把要实现的需求写在代码里' }}</h4><p>一行需求以 <code>##</code> 开始并以 <code>##</code> 结束：</p><pre>## 根据风险等级筛选结果，未指定时显示全部。 ##</pre><p>多行描述放在两个独占行 <code>##</code> 之间，正文每行写为注释：</p><pre>##
# 增加风险筛选参数。
# 更新调用方。
##</pre><p>标记允许缩进。没有结尾标记的普通 <code>## 标题</code> 不会当作需求。</p></div>
          <section v-if="plan && selectedPlan" class="generation-plan" aria-label="本地实现计划">
            <h3>需求理解与实现计划 <span>本地推断</span></h3>
            <p><b>{{ selectedPlan.intent }}</b> · {{ selectedBlock.path }}</p>
            <p v-if="selectedPlan.targets.length">相关函数　{{ selectedPlan.targets.join('、') }}</p>
            <p v-if="selectedPlan.constraints.length">约束　{{ selectedPlan.constraints.join('；') }}</p>
            <p v-if="selectedPlan.acceptance.length">验收　{{ selectedPlan.acceptance.join('；') }}</p>
            <ol><li v-for="(step, i) in plan.steps" :key="i">{{ step }}</li></ol>
            <p v-for="(risk, i) in plan.risks" :key="i" class="plan-risk">{{ risk }}</p>
            <details v-if="plan.files.length"><summary>查看可能涉及的 {{ plan.files.length }} 个文件</summary>
              <p v-for="file in plan.files" :key="file.path">{{ file.path }} · {{ file.reason }}{{ file.in_context ? '' : ' · 未含正文' }}</p>
            </details>
            <small>切换条目仅查看详情。将一起处理全部 {{ requirements.length }} 条需求，修改要求请回到代码编辑。</small>
            <label v-if="mode !== 'demo'" class="plan-extra">补充本次计划
              <textarea v-model="planNote" :disabled="locked" rows="2" maxlength="1000" placeholder="例如，保留原有参数名。只用于本次生成，不保存到项目约定。"></textarea>
            </label>
          </section>
          <div v-if="selectedBlock" class="generation-block-detail"><div><strong>需求原文</strong><button type="button" class="text-button" :disabled="locked" @click="focusRequirement">回到代码</button></div><pre>{{ selectedBlock.text }}</pre></div>
        </section>
        <aside class="generation-context">
          <h3>本次生成范围</h3>
          <button type="button" class="text-button" :disabled="locked || !context.revision_id" @click="memoryOpen = true">管理项目记忆与约定</button>
          <p class="generation-small">确认应用后{{ localFolder ? '会写回本机目录' : '会保存为工作台新版本' }}。{{ continueToRun ? '下一步将打开运行设置，由你确认启动。' : '' }}</p>
          <details v-if="draftPaths.length" class="plan-risk"><summary>同时保存 {{ draftPaths.length }} 份手写草稿</summary><p>{{ draftPaths.join('、') }}</p></details>
          <template v-if="prepared">
            <div class="generation-metrics"><div><span>需求块</span><strong>{{ requirements.length }}</strong></div><div><span>上下文文件</span><strong>{{ prepared.files?.length || 0 }}</strong></div><div><span>预计费用</span><strong>{{ !previewFresh ? (scanning ? '更新中…' : '待更新') : mode === 'demo' ? '未调用 API' : mode === 'ollama' ? '无云端费用' : `$${prepared.estimated_cost_usd ?? '未知'}` }}</strong></div></div>
            <p class="generation-small">{{ !previewFresh ? '完成当前设置的本地预览后，才可确认发送。' : mode === 'demo' ? '只对专用风险筛选示例生成固定改动。其他项目请选择 AI 模式。' : mode === 'ollama' ? '仅发送至本机 127.0.0.1:11434，由本地服务处理。' : `确认后发送到 ${providerName(modelProvider(selectedModel))}。估算不等于实际账单。` }}</p>
            <div class="generation-file-chips"><span v-for="file in prepared.files || []" :key="file.path" :title="`${file.chars ?? '未知'} 字符`">{{ file.path }}</span></div>
            <p class="generation-small">上下文 {{ prepared.context_stats?.context_chars ?? '未知' }} 字符 · 预计 {{ prepared.context_stats?.estimated_tokens ?? '未知' }} token</p>
            <p v-if="tokenComparison && mode !== 'demo'" class="context-comparison">{{ tokenComparison }}</p>
            <details v-if="prepared.context_map?.length" class="context-map">
              <summary>仓库地图与选择原因 · 手动补充 {{ includePaths.length }} 个文件</summary>
              <p>完整源码允许修改，其他文件仅提供路径和可用摘要。勾选可固定携带，取消后恢复自动排序。</p>
              <input v-model="fileQuery" type="search" aria-label="查找上下文文件" placeholder="按文件路径查找" />
              <div class="context-map-scroll">
                <label v-for="item in rankedFiles" :key="item.path">
                  <input v-if="!item.required || item.manual || includePaths.includes(item.path)" type="checkbox" v-model="includePaths" :value="item.path" :disabled="locked" :aria-label="'固定携带 ' + item.path" />
                  <span>{{ item.path }}<small>{{ item.selected ? '完整源码' : '未含正文' }} · {{ item.reason }}</small></span>
                </label>
                <p v-if="!rankedFiles.length">未找到匹配路径。</p>
              </div>
            </details>
            <details v-if="prepared.omitted_files?.length"><summary>{{ prepared.omitted_files.length }} 个文件未包含在本次上下文</summary><p v-for="file in prepared.omitted_files" :key="typeof file === 'string' ? file : file.path">{{ typeof file === 'string' ? file : file.path }}</p></details>
            <details v-if="previewFresh" open class="generation-notebook"><summary>最小项目记事本</summary><p>保留项目结构和必要约定，减少重复携带上下文。</p><pre>{{ prepared.memory || '此项目尚无记事本内容。' }}</pre></details>
          </template>
          <p v-else class="generation-small">扫描只在本机整理需求和上下文。点击“生成代码”后才会请求所选模型。</p>
          <template v-if="!previewFresh && !scanning">
            <p v-if="notebookLoading" class="generation-small" role="status">正在读取当前版本的已保存记事本…</p>
            <details v-else-if="savedNotebook" open class="generation-notebook"><summary>已保存的最小项目记事本</summary><p>来自项目版本 {{ savedNotebook.revision_id }}，未包含本次未保存草稿的扫描结果。</p><pre>{{ savedNotebook.memory || '此项目版本尚无已保存的记事本。' }}</pre></details>
            <p v-else-if="notebookError" class="generation-small" role="alert">{{ notebookError }} <button type="button" class="text-button" @click="loadNotebook">重试读取记事本</button></p>
          </template>
          <button type="button" class="button generation-demo" :disabled="locked" @click="createDemo">体验生成示例</button><p class="generation-small">创建一个独立的三文件示例项目，现有项目和草稿会保留。</p>
        </aside>
      </div>
    </div>

    <div v-else class="generation-proposal">
      <nav class="generation-tabs" aria-label="改动检查视图"><button v-for="item in [{ id: 'diff', name: '代码差异' }, ...(checks ? [{ id: 'checks', name: '自动审查 · 新增 ' + checks.new.length + (checks.complete ? '' : ' · 未完成') }] : []), { id: 'symbols', name: '函数与参数' }, { id: 'calls', name: '调用关系' }, { id: 'memory', name: '最小记事本' }]" :key="item.id" :class="{ active: detailTab === item.id }" :aria-pressed="detailTab === item.id" @click="detailTab = item.id">{{ item.name }}</button><span>新建 {{ createdFileCount }} 个文件 · 修改 {{ changedFiles.length - createdFileCount }} 个文件 · {{ proposal.symbol_changes?.length || 0 }} 处结构变化</span></nav>
      <div v-if="detailTab === 'diff'" class="generation-diff-layout">
        <nav class="generation-diff-files" aria-label="改动文件"><button v-for="(edit, index) in changedFiles" :key="edit.path" :class="{ active: selectedFile === index }" @click="selectedFile = index"><span>{{ edit.path }}</span><small>{{ fileActionName(edit) }}</small></button></nav>
        <section class="generation-diff-content"><div class="generation-diff-title"><h3>{{ activeEdit?.path || '暂无代码差异' }} <span v-if="activeEdit" class="generation-file-action">{{ fileActionName(activeEdit) }}</span></h3><p v-if="activeEdit?.action === 'create'">这是新文件，原先不存在；以下展示将创建的完整内容。</p><p v-if="activeEdit?.reason"><strong>{{ mode === 'demo' ? '演示说明' : 'AI 修改理由' }}：</strong>{{ activeEdit.reason }}</p></div>
          <div class="merge-toolbar">
            <span>{{ localFolder ? '写回本机目录' : '保存到工作台' }}{{ draftPaths.includes(activeEdit?.path) ? ' · 含手写草稿' : '' }}</span>
            <button v-if="canSplit" type="button" :aria-pressed="splitView" @click="splitView = !splitView">{{ splitView ? '逐行差异' : '双栏对照' }}</button>
            <span v-else>逐行差异</span>
          </div>
          <ProposalMerge v-if="splitView && canSplit" :key="activeEdit.path" :edit="activeEdit" @fallback="mergeError = true" />
          <pre v-show="!splitView || !canSplit" class="generation-diff" aria-label="逐行代码差异"><code v-for="line in diffLines" :key="line.key" :class="line.kind">{{ line.text || ' ' }}</code></pre><p class="generation-small">绿色 + 新增 · 红色 − 删除。生成理由需要结合实际代码核对。</p></section>
      </div>
      <section v-else-if="detailTab === 'checks' && checks" class="generation-checks">
        <div class="check-summary">
          <h3>生成前后检查</h3>
          <p>Python 编译已通过 · Ruff 规则 · ty 类型检查 · 接口兼容性</p>
          <p>检查基于本次草稿和生成结果。未执行程序，动态调用和第三方依赖可能影响判断。</p>
          <p v-if="!checks.complete" role="alert" class="plan-risk">部分检查未完成，结果可能不完整。</p>
          <p v-for="(notice, index) in checks.warnings" :key="index" class="plan-risk">{{ notice }}</p>
          <nav aria-label="检查结果分类">
            <button v-for="group in checkGroups" :key="group.id" type="button" class="button" :aria-pressed="checkGroup === group.id"
              @click="checkGroup = group.id">{{ group.name }} · {{ checks[group.id].length }}</button>
          </nav>
        </div>
        <p v-if="!checkRows.length">{{ checks.complete ? '本次静态检查未在该分类发现问题。' : '当前分类暂无可用记录，请先核对检查状态。' }}</p>
        <article v-for="(item, i) in checkRows" :key="i" :class="'check-' + item.severity">
          <header><strong>{{ item.tool }} · {{ item.code }}</strong>
            <span>{{ item.path }} · 第 {{ item.line }} 行</span>
            <button v-if="changedFiles.some(file => file.path === item.path)" type="button" class="text-button" @click="showEditFor(item)">核对差异</button>
          </header>
          <p>{{ item.message }}</p>
          <p v-if="item.suggestion && checkGroup !== 'resolved'"><b>建议</b>　{{ item.suggestion }}</p>
        </article>
        <p v-if="checkRows.length && checkGroup !== 'resolved'">可取消应用并调整需求，也可应用后在编辑器选择诊断，确认修复需求，再看新的差异。</p>
      </section>
      <div v-else-if="detailTab === 'symbols'" class="generation-symbols"><p class="generation-small">从修改前后的代码提取函数签名与参数，点击“代码差异”查看完整实现。</p><div class="generation-table-wrap"><table><thead><tr><th>变化</th><th>文件 / 函数</th><th>修改前</th><th>修改后</th><th>参数变化</th></tr></thead><tbody><tr v-for="(change, index) in proposal.symbol_changes || []" :key="index"><td><span class="generation-kind">{{ intentChangeName(change.kind) }}</span></td><td><small>{{ change.path }}</small><strong>{{ change.name }}</strong></td><td><code>{{ change.before_signature || (change.kind === 'added' ? '原先不存在' : '—') }}</code></td><td><code>{{ change.after_signature || '—' }}</code></td><td><p v-for="(param, i) in change.parameters || []" :key="i">{{ param }}</p><span v-if="!change.parameters?.length">{{ change.kind === 'added' ? '无参数。' : change.kind === 'removed' ? '已删除。' : '参数未变，检查实现差异。' }}</span></td></tr><tr v-if="!proposal.symbol_changes?.length"><td colspan="5">未检测到函数或类结构变化。请查看具体代码差异。</td></tr></tbody></table></div></div>
      <div v-else-if="detailTab === 'calls'" class="generation-graphs"><div class="generation-graph-controls"><p>箭头表示已解析的静态调用；不代表实际运行顺序。</p><input v-model="graphQuery" type="search" placeholder="查找函数" aria-label="查找变化调用图"><select v-model="graphPath" aria-label="筛选变化调用图文件"><option value="">全部文件</option><option v-for="path in graphFiles" :key="path">{{ path }}</option></select></div><div class="generation-graph-pair"><section v-for="item in graphs" :key="item.id"><h3>{{ item.title }} <small>{{ item.graph.edges.length }} 条可见调用</small></h3><div class="generation-graph-scroll" tabindex="0" :aria-label="`${item.title}静态调用图`"><svg :width="item.graph.width" :height="item.graph.height" :viewBox="`0 0 ${item.graph.width} ${item.graph.height}`" role="img" :aria-label="`${item.title}函数关系`"><defs><marker :id="`generation-${item.id}-arrow`" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto"><path d="M0,0 L8,4 L0,8" fill="#8d9da8"/></marker></defs><path v-for="(edge, index) in item.graph.edges" :key="edge.id || index" :d="curve(edge)" fill="none" :stroke="edgeColor(edge, item)" :stroke-width="item.other.has(intentCallKey(edge, item.program)) ? 1.5 : 2.7" :marker-end="`url(#generation-${item.id}-arrow)`"><title>{{ edge.callee }} · {{ edge.path }}:{{ edge.line }}</title></path><g v-for="node in item.graph.nodes" :key="node.id"><rect :x="node.x" :y="node.y" width="258" height="66" rx="9"/><text :x="node.x + 13" :y="node.y + 28" class="generation-node-name">{{ (node.qualified_name || node.name || '').slice(0, 30) }}</text><text :x="node.x + 13" :y="node.y + 49" class="generation-node-line">{{ node.path }} · L{{ node.start_line }}–{{ node.end_line }}</text><title>{{ node.qualified_name || node.name }} · {{ node.path }}</title></g><text v-if="!item.graph.nodes.length" x="25" y="100" class="generation-column">没有可显示的静态节点。</text></svg></div><p v-if="item.graph.hidden" class="generation-small">另有 {{ item.graph.hidden }} 个节点，请使用筛选查看。</p></section></div><p class="generation-small">绿色：新增关系 · 红色：删除关系 · 灰色：保留关系。动态调用及外部依赖可能无法解析。</p></div>
      <div v-else class="generation-memory-pair"><section><h3>修改前</h3><pre>{{ proposal.memory_before || '无记事本内容' }}</pre></section><section><h3>应用后</h3><pre>{{ proposal.memory_after || '无记事本内容' }}</pre></section></div>
    </div>

    <details v-if="limits.length" class="generation-limits"><summary>本次需要留意的 {{ limits.length }} 项说明</summary><ul><li v-for="(item, index) in limits" :key="index">{{ item }}</li></ul></details>
    <footer class="generation-footer"><p>{{ stage === 'proposal' ? usageText : '扫描和预览不写入源文件。' }}<small v-if="stage === 'proposal'">代码已通过生成端的基础校验，业务行为仍需运行测试确认。</small></p><div><button type="button" class="button" :disabled="locked" @click="dismiss">{{ stage === 'proposal' ? '取消应用' : '继续编辑' }}</button><button v-if="stale || unusable || (stage === 'requirements' && !prepared)" type="button" class="button primary" :disabled="locked || scanning || !context.revision_id" @click="prepare">{{ retryLabel }}</button><button v-else-if="stage === 'requirements' && mode === 'ai' && !hasKey" type="button" class="button primary" :disabled="locked" @click="emit('configure', modelProvider(selectedModel))">设置模型密钥</button><button v-else-if="stage === 'requirements'" type="button" class="button primary" :disabled="!canGenerate" :title="generationBlockReason" @click="generate">{{ mode === 'demo' ? '生成示例代码' : '生成代码' }}</button><template v-else>
        <button type="button" class="button" :class="{primary: !continueToRun}" :disabled="locked || stale || !changedFiles.length" @click="apply()">应用全部改动</button>
        <button type="button" class="button" :class="{ primary: continueToRun }" :disabled="locked || stale || !changedFiles.length" title="应用本次全部改动，打开运行设置。确认后才执行程序。" @click="apply(true)">应用并去运行</button>
      </template></div></footer>
  </dialog>
  <ProjectMemory v-if="memoryOpen" :revision-id="context.revision_id" :api="api" @saved="resetOptions()" @close="memoryOpen = false" />
</template>

<style scoped>
.generation-plan { margin-top:14px; padding:14px 16px; font-size:12px; line-height:1.7; color:#405645; background:#f5f8f3; border-radius:9px; border-left:3px solid #7f9d81; overflow-wrap:anywhere; }
.generation-checks { min-height:0; overflow:auto; padding:18px 24px; font-size:13px; line-height:1.6; color:#41594b; overflow-wrap:anywhere; }
.generation-checks nav,.generation-checks header { display:flex; align-items:center; gap:14px; flex-wrap:wrap; }
.generation-checks nav button[aria-pressed=true] { color:white; background:#32664e; }
.generation-checks article { margin:13px 0; padding:14px; background:#f5f8f6; border-left:3px solid #709883; border-radius:6px; }
.generation-checks .check-error { border-color:#bf5d45; }
.generation-checks .check-warning { border-color:#c79654; }
.generation-checks header button { margin-left:auto; }
.generation-plan h3 { display:flex; align-items:center; justify-content:space-between; }
.plan-extra { display:grid; gap:5px; margin-top:10px; font-weight:600; }
.plan-extra textarea,.context-map input[type=search] { box-sizing:border-box; width:100%; border:1px solid #c3d4ca; border-radius:6px; padding:8px; font-family:inherit; font-size:13px; font-weight:400; line-height:1.5; color:#273e36; background:white; }
.context-comparison { color:#2d6d55; font-size:12px; line-height:1.6; }
.context-map-scroll { max-height:220px; overflow:auto; }
.context-map label { display:flex; flex-direction:row; gap:6px; align-items:flex-start; padding:7px; border-bottom:1px solid #e7ece9; overflow-wrap:anywhere; }
.context-map label input { width:15px; height:15px; min-height:0; flex-shrink:0; accent-color:#28634e; }
.context-map small { display:block; color:#65776d; margin-top:3px; }
.generation-plan p { margin:5px 0; }
.generation-plan ol { margin:8px 0; padding-left:20px; }
.generation-plan small { display:block; color:#627067; font-size:11px; margin-top:8px; }
.plan-risk { color:#89571e; background:#fff6e7; border-radius:6px; padding:7px 10px; font-size:12px; overflow-wrap:anywhere; }
.merge-toolbar { display:flex; justify-content:space-between; align-items:center; margin-bottom:7px; color:#657263; font-size:12px; }
.merge-toolbar button { color:#315e49; background:#edf4ec; padding:5px 9px; border-radius:6px; }
.generation-dialog .generation-footer > div { flex-wrap:wrap; justify-content:end; max-width:100%; }
@media(max-width:760px) { .generation-dialog .generation-footer { flex-wrap:wrap; gap:6px; padding:10px; } }

.generation-dialog { position: fixed; inset: 0; width: min(1320px, calc(100vw - 48px)); max-width: none; height: min(850px, calc(100vh - 48px)); max-height: none; margin: auto; padding: 0; border: 1px solid #d7dfd7; border-radius: 16px; background: #fff; color: #26342e; box-shadow: 0 24px 90px #152a3340; overflow: hidden; }
.generation-dialog[open] { display: flex; flex-direction: column; }
.generation-dialog::backdrop { background: #182b3c60; backdrop-filter: blur(3px); }
.generation-heading { display: flex; flex: none; justify-content: space-between; gap: 20px; padding: 21px 25px 15px; }
.generation-eyebrow { color: #627e6e; font-size: 11px; letter-spacing: 1px; }
.generation-heading h2 { margin: 4px 0 6px; font-size: 23px; font-weight: 650; }
.generation-heading p { margin: 0; font-size: 13px; color: #6e7a73; }
.generation-close { align-self: flex-start; border: 0; background: #f1f4f0; border-radius: 7px; width: 32px; height: 32px; font-size: 23px; color: #66756c; }
.generation-steps { display: flex; flex: none; align-items: center; gap: 13px; padding: 11px 25px; background: #f6f8f4; border-block: 1px solid #e3e8df; font-size: 12px; color: #9aa39b; }
.generation-steps span.active { color: #315e49; font-weight: 600; }.generation-steps i { font-style: normal; color: #aab5ad; }.generation-steps strong { margin-left: auto; color: #7b6137; font-weight: 500; }
.generation-content, .generation-proposal { flex: 1; min-height: 0; display: flex; flex-direction: column; overflow: auto; }
.generation-content > .generation-retained { margin: 8px 23px 0; flex: none; }
.generation-error > strong { display: block; margin-bottom: 3px; }.generation-error > p { margin: 4px 0 0; }
.generation-options { display: flex; align-items: flex-end; flex-wrap: wrap; gap: 12px; padding: 15px 23px; border-bottom: 1px solid #e7ece5; }
.generation-options label { display: flex; flex-direction: column; gap: 4px; margin: 0; color: #6b786e; font-size: 11px; }
.generation-options select, .generation-options input, .generation-graph-controls input, .generation-graph-controls select { width: auto; min-height: 33px; max-width: 265px; border: 1px solid #dbe3d9; border-radius: 6px; padding: 5px 9px; background: #fff; font-size: 12px; }.generation-options input { width: 120px; }
.generation-overview { display: grid; grid-template-columns: minmax(280px, 1.25fr) minmax(280px, 1fr); gap: 22px; padding: 20px 23px; }
.generation-dialog h3 { margin: 0 0 13px; font-size: 14px; }.generation-dialog h3 span { font-size: 12px; color: #718776; margin-left: 7px; }.generation-context { border-left: 1px solid #e5eae2; padding-left: 22px; min-width: 0; }
.generation-block-list { display: flex; flex-direction: column; gap: 8px; max-height: 270px; overflow: auto; }.generation-block-list > button { display: flex; text-align: left; gap: 12px; padding: 12px; border: 1px solid #e0e6dc; background: #fbfcfa; border-radius: 9px; color: #334c3d; }.generation-block-list > button.selected { border-color: #94b29b; background: #f0f5ec; }.block-number { font: 12px Consolas, monospace; color: #829b87; padding-top: 2px; }.generation-block-list strong { display: block; font-size: 12px; overflow-wrap: anywhere; }.generation-block-list small { font-size: 11px; font-weight: 400; color: #849184; margin-left: 5px; }.generation-block-list em { display: block; font-size: 13px; line-height: 1.6; margin-top: 5px; font-style: normal; white-space: pre-wrap; }
.generation-block-detail { margin-top: 18px; }.generation-block-detail > div { display: flex; justify-content: space-between; align-items: center; font-size: 12px; }.generation-block-detail pre, .generation-empty pre, .generation-notebook pre { padding: 12px; border: 1px solid #e3e8df; background: #f8faf6; border-radius: 8px; font: 12px/1.7 'Cascadia Code', Consolas, 'Microsoft YaHei', monospace; white-space: pre-wrap; overflow-wrap: anywhere; }
.generation-empty { padding: 19px; border: 1px dashed #ccd8c8; border-radius: 10px; background: #fbfcf9; }.generation-empty h4 { margin: 0 0 10px; font-size: 14px; }.generation-empty p { font-size: 12px; line-height: 1.7; color: #778273; }
.generation-metrics { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; }.generation-metrics > div { border: 1px solid #e5eadf; border-radius: 8px; padding: 10px; }.generation-metrics span, .generation-metrics strong { display: block; }.generation-metrics span { font-size: 11px; color: #7c8879; }.generation-metrics strong { font-size: 18px; margin-top: 6px; font-weight: 600; }.generation-small { color: #788474; font-size: 11px; line-height: 1.7; margin: 10px 0; }.generation-file-chips { display: flex; flex-wrap: wrap; gap: 5px; }.generation-file-chips span { padding: 3px 6px; background: #f0f3ed; border-radius: 4px; font: 11px/1.5 Consolas, monospace; overflow-wrap: anywhere; }.generation-context details { font-size: 12px; color: #667763; margin: 14px 0; }.generation-context summary { cursor: pointer; font-weight: 600; }.generation-context details p { font-size: 11px; }.generation-notebook pre { max-height: 200px; overflow-y: auto; color: #53624e; }.generation-demo { margin-top: 9px; }
.generation-tabs { display: flex; flex: none; align-items: center; gap: 4px; padding: 0 22px; border-bottom: 1px solid #dfe7db; }.generation-tabs button { border: 0; border-bottom: 2px solid transparent; background: none; padding: 15px 14px 12px; color: #7a8676; font-size: 13px; }.generation-tabs button.active { border-bottom-color: #527c57; color: #35573c; font-weight: 600; }.generation-tabs > span { margin-left: auto; color: #899381; font-size: 11px; }
.generation-diff-layout { display: grid; flex: 1; min-height: 0; grid-template-columns: 210px minmax(0, 1fr); }.generation-diff-files { display: flex; flex-direction: column; overflow-y: auto; padding: 12px; border-right: 1px solid #e5eadf; background: #fafbf8; }.generation-diff-files button { display: flex; flex-direction: column; text-align: left; border: 0; border-radius: 6px; padding: 12px 10px; background: none; color: #6f7c67; }.generation-diff-files button.active { background: #e9f0e2; color: #36543c; }.generation-diff-files span { font: 12px Consolas, monospace; overflow-wrap: anywhere; }.generation-diff-files small { margin-top: 5px; font-size: 10px; opacity: .65; }.generation-diff-content { display: flex; flex-direction: column; min-height: 0; min-width: 0; padding: 14px 18px 5px; }.generation-diff-title h3 { margin: 0 0 6px; font: 13px Consolas, monospace; }.generation-diff-title p { color: #7d8877; font-size: 12px; line-height: 1.6; max-height: 65px; overflow: auto; }.generation-diff-title strong { font-weight: 500; }.generation-diff { flex: 1; min-height: 180px; margin: 5px 0; padding: 10px 0; overflow: auto; background: #fbfcfa; border: 1px solid #e4eadf; border-radius: 6px; font: 12px/1.8 'Cascadia Code', Consolas, 'Microsoft YaHei', monospace; }.generation-diff code { display: block; padding: 0 12px; width: max-content; min-width: 100%; font: inherit; white-space: pre; }.generation-diff .added { background: #e9f5e9; color: #35693e; }.generation-diff .removed { background: #fbeceb; color: #9a5149; }.generation-diff .range { background: #edf2f7; color: #57778f; }.generation-diff .file { font-weight: 600; color: #576b4f; }
.generation-symbols { padding: 10px 22px 20px; overflow: auto; }.generation-table-wrap { overflow: auto; border: 1px solid #e1e7dc; border-radius: 8px; }.generation-symbols table { width: 100%; border-collapse: collapse; font-size: 12px; }.generation-symbols th { text-align: left; background: #f5f7f1; padding: 12px; white-space: nowrap; }.generation-symbols td { vertical-align: top; padding: 13px 12px; border-top: 1px solid #e4eadd; min-width: 95px; max-width: 340px; overflow-wrap: anywhere; }.generation-symbols td small { display: block; margin-bottom: 7px; color: #8a9581; }.generation-symbols td strong { font-weight: 500; }.generation-symbols code { font: 11px/1.7 Consolas, 'Microsoft YaHei', monospace; white-space: pre-wrap; }.generation-symbols td p { font-size: 11px; line-height: 1.7; margin: 0 0 6px; }.generation-kind { color: #57734d; font-size: 11px; }
.generation-graphs { display: flex; flex-direction: column; flex: 1; min-height: 0; padding: 12px 18px 0; }.generation-graph-controls { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }.generation-graph-controls p { flex: 1; font-size: 11px; color: #85907b; }.generation-graph-controls input { width: 140px; }.generation-graph-pair { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; flex: 1; min-height: 0; margin-top: 10px; }.generation-graph-pair > section { display: flex; flex-direction: column; min-width: 0; min-height: 0; }.generation-graph-pair h3 { margin: 4px 0 9px; }.generation-graph-pair h3 small { margin-left: 8px; font-weight: 400; font-size: 11px; color: #8a947f; }.generation-graph-scroll { flex: 1; overflow: auto; min-height: 200px; border: 1px solid #e1e8db; border-radius: 8px; background: #fafcf7; }.generation-graph-scroll svg { display: block; margin-inline: auto; }.generation-graph-scroll rect { fill: #fff; stroke: #c8d7c4; }.generation-column { fill: #7c8c73; font: 11px Consolas, monospace; }.generation-node-name { fill: #435b3c; font: 12px Consolas, monospace; }.generation-node-line { fill: #91a085; font: 10px Consolas, monospace; }
.generation-memory-pair { display: grid; grid-template-columns: 1fr 1fr; gap: 18px; padding: 19px 22px; flex: 1; min-height: 0; }.generation-memory-pair section { display: flex; flex-direction: column; min-width: 0; min-height: 0; }.generation-memory-pair pre { flex: 1; overflow: auto; padding: 15px; margin: 0; border: 1px solid #e0e8d9; border-radius: 8px; background: #f9fbf6; font: 12px/1.8 Consolas, 'Microsoft YaHei', monospace; white-space: pre-wrap; overflow-wrap: anywhere; color: #617257; }
.generation-alert, .generation-error { flex: none; margin: 10px 22px 0; padding: 9px 12px; border-radius: 6px; font-size: 12px; line-height: 1.6; }.generation-alert { background: #fff7e6; color: #8d713e; }.generation-error { background: #fff0ee; color: #a15d52; white-space: pre-wrap; max-height: 110px; overflow: auto; }.generation-working { display: flex; align-items: center; gap: 9px; padding: 11px 24px; font-size: 12px; color: #56764f; background: #f4f8ee; }.generation-working > span { width: 8px; height: 8px; border-radius: 50%; background: #7a9a64; animation: generation-pulse 1.4s ease-in-out infinite; }@keyframes generation-pulse { 50% { opacity: .3; } }
.generation-limits { flex: none; margin: 7px 23px; max-height: 110px; overflow: auto; color: #8b835d; font-size: 11px; }.generation-limits summary { cursor: pointer; }.generation-limits ul { padding-left: 20px; line-height: 1.7; }
.generation-footer { display: flex; flex: none; align-items: center; justify-content: space-between; gap: 18px; padding: 14px 23px; border-top: 1px solid #dfe7d9; background: #fafcf7; }.generation-footer > p { margin: 0; font-size: 11px; color: #7a8970; }.generation-footer small { display: block; margin-top: 4px; font-size: 10px; }.generation-footer > div { display: flex; gap: 9px; flex: none; }.generation-dialog .button { font-size: 12px; min-height: 34px; padding: 7px 12px; }.generation-dialog .button.primary { background: #426749; color: #fff; border-color: #426749; }.generation-dialog button:disabled { opacity: .5; cursor: not-allowed; }.generation-dialog button:focus-visible, .generation-dialog summary:focus-visible { outline: 2px solid #7c9a6b; outline-offset: 3px; }
@media (max-width: 850px) { .generation-dialog { width: calc(100vw - 16px); height: calc(100vh - 16px); }.generation-overview { grid-template-columns: 1fr; }.generation-context { border-left: 0; border-top: 1px solid #e5eae2; padding: 17px 0 0; }.generation-tabs > span { display: none; }.generation-tabs button { padding-inline: 9px; }.generation-diff-layout { grid-template-columns: 155px minmax(0, 1fr); }.generation-footer { gap: 8px; }.generation-steps strong { font-size: 10px; }.generation-memory-pair, .generation-graph-pair { grid-template-columns: 1fr; overflow: auto; }.generation-memory-pair pre { min-height: 230px; } }
@media (prefers-reduced-motion: reduce) { .generation-working > span { animation: none; } }
</style>
