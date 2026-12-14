<script setup>
import { computed, defineAsyncComponent, nextTick, onMounted, onUnmounted, ref, shallowRef, watch } from 'vue'
import CallGraph from './components/CallGraph.vue'
import SourceView from './components/SourceView.vue'
import CodeChatPanel from './components/CodeChatPanel.vue'
import IntentDialog from './components/IntentDialog.vue'
import RunPanel from './components/RunPanel.vue'
import ManualViewer from './components/ManualViewer.vue'
import FindingCard from './components/FindingCard.vue'
import JobHistory from './components/JobHistory.vue'
import ReviewJournal from './components/ReviewJournal.vue'
import ReviewPanel from './components/ReviewPanel.vue'
import KnowledgePanel from './components/KnowledgePanel.vue'
import PixelFishing from './components/PixelFishing.vue'
import ProductionPanel from './components/ProductionPanel.vue'
import WorkspaceExplorer from './components/WorkspaceExplorer.vue'
import ProjectFileMenu from './components/ProjectFileMenu.vue'
import NewProjectDialog from './components/NewProjectDialog.vue'
import WorkbenchIcon from './components/WorkbenchIcon.vue'
import { displayDate, resolveManualSource, modelProvider, providerName, parseKeyFile, streamEditorChat, isLatestRevision, readRevisionWorkspace, useRevisionLists } from './utils.js'
import { selectPythonFiles, decodePythonBytes, dimensionNames, normalizeDimensions, projectFilePayload } from './v3-utils.js'

const CodeEditor = defineAsyncComponent(() => import('./components/CodeEditor.vue'))
const GenerationPanel = defineAsyncComponent(() => import('./components/GenerationPanel.vue'))
const ProjectMemory = defineAsyncComponent(() => import('./components/ProjectMemory.vue'))
const AcceptancePanel = defineAsyncComponent(() => import('./components/AcceptancePanel.vue'))
const LabPanel = defineAsyncComponent(() => import('./components/LabPanel.vue'))
// Server snapshots are replaced as a unit. Editable buffers stay deeply reactive.
const token = ref(''), bootstrap = ref({}), projects = ref([]), revisions = shallowRef([]), revision = shallowRef(null)
const revisionLoading = ref(false)
let revisionSequence = 0
const tab = ref('code'), page = ref('workspace'), selectedId = ref(''), sourcePath = ref(''), sourceLine = ref(0), sourceEnd = ref(0)
const error = ref(''), notice = ref(''), connected = ref(false), busy = ref(false), job = ref(null), importOpen = ref(false)
const projectName = ref('我的 Python 项目'), importMode = ref('upload'), uploadFiles = ref([]), folderPath = ref(''), pastedCode = ref(''), pastedPath = ref('main.py')
const newProjectOpen = ref(false), newProjectError = ref('')
const symbolQuery = ref(''), symbolFile = ref(''), variableQuery = ref(''), variableScope = ref('')
const manuals = shallowRef([]), manual = shallowRef(null), manualFocus = ref(''), model = ref('deepseek-flash'), maxCost = ref('0.20'), budget = ref(24000), preview = ref(null)
const reviewModel = ref('deepseek-flash'), openaiMaxCost = ref('5.00'), keyProvider = ref('deepseek')
const rememberedReviewModels = ref({})
const query = ref(''), strategy = ref('hybrid'), searchResults = ref(null), searchBusy = ref(false)
const rewrite = ref(null), selectedUnits = ref([]), previewPayload = ref(null)
let searchSequence = 0
watch([query, strategy, () => revision.value?.revision_id], ([q, , rev], [previous, , oldRev]) => {
  searchSequence++
  searchBusy.value = false
  searchResults.value = null
  selectedUnits.value = []
  if (q !== previous || rev !== oldRev) rewrite.value = null
}, { flush: 'sync' })
const baseRevision = ref(''), comparison = shallowRef(null), compareBusy = ref(false), apiKey = ref(''), rememberKey = ref(true), settingsBusy = ref(false)
const confirmDelete = ref(null), alive = ref(true)
const showExplorer = ref(true), showDetails = ref(true), explorerMode = ref('files'), selectedFindingIndex = ref(0)
const navigationExpanded = ref(false), projectExpanded = ref(false), focusMode = ref(false)
const workbenchRoot = ref(null), collapseSignal = ref(0), projectToolsOpen = ref(false), layoutMenuOpen = ref(false)
const explorerVisible = computed(() => showExplorer.value && !focusMode.value)
const detailsVisible = computed(() => showDetails.value && !focusMode.value)
const leftToggle = ref(null), rightToggle = ref(null)
const editorSide = ref('review'), scratchChatOpen = ref(false), chatSessions = ref(new Map())
const settingsReturnPage = ref('workspace')
const explorerWidth = ref(228), detailsWidth = ref(360), bottomOpen = ref(false), bottomTab = ref('jobs')
const openedFiles = ref([])
const projectFileMenu = ref(null)
const pendingFileDelete = ref(null), fileDeleteDialog = ref(null)
// Drafts live only in memory; persisted review snapshots may contain redactions.
const editorDrafts = ref({}), editorSaving = ref(false), editorLoading = ref(false), editorFormatting = ref(false)
const openingDrafts = new Map()
const editorCursor = ref({ line: 1, column: 1 }), editorRef = ref(null), scratchEditorRef = ref(null)
watch(scratchEditorRef, editor => { if (editor && page.value === 'scratch') editor.focus() }, { flush: 'post' })
const scratch = ref({ path: 'main.py', content: '', savedContent: '', savedPath: 'main.py' })
const pendingEditorAction = ref(null), scratchSequence = ref(0)
const generationOpen = ref(false), generationMode = ref('ai')
const memoryOpen = ref(false), acceptanceOpen = ref(false), labOpen = ref(false)
const intentTarget = ref(null), intentError = ref(''), continueToRun = ref(false)
const runOpen = ref(false), runSettings = ref(null)
const intentBusy = computed(() => busy.value || revisionLoading.value || editorSaving.value || editorFormatting.value || editorLoading.value)
let editorLoadSequence = 0
const layoutReady = ref(false)
let layoutSaveTimer = null, layoutSaveRequest = Promise.resolve()
const viewportWidth = ref(1280)
const explorerMaximum = computed(() => viewportWidth.value <= 1050 ? 180 : viewportWidth.value <= 1250 ? 205 : 360)
const detailsMaximum = computed(() => {
  if (viewportWidth.value <= 1250) return 320
  const sidebar = explorerVisible.value ? Math.min(explorerWidth.value, explorerMaximum.value) + 4 : 0
  // Reserve the activity rail, workspace margins, splitter and 280px of readable code.
  return Math.max(300, Math.min(560, viewportWidth.value - sidebar - 60 - 26 - 4 - 280))
})
let panelDrag = null
const reportSourceRevision = shallowRef(null), exportBusy = ref(false)
const recentJobs = ref([]), jobsBusy = ref(false), jobsError = ref('')
const journalRefresh = ref(0), journalOpening = ref(false), productionPanel = ref(null)
const reviews = shallowRef([]), review = shallowRef(null), reviewBudget = ref(6000), reviewCategory = ref('all'), findingBusy = ref(false)
const reviewDimensions = ref(Object.keys(dimensionNames)), specificationId = ref(''), gitScopeId = ref(''), productionEvidence = ref([])
const reviewRequest = ref(null)
const manualDetail = ref('summary'), manualScopePath = ref(''), manualScopeSymbol = ref('')
const importProjectId = ref(''), uploadRoot = ref(''), uploadSummary = ref(''), uploading = ref(false)
const boundImportFolder = ref('')
const importLimitations = ref([])
const gitImport = ref({ repo_path: '', base_ref: 'HEAD~1', head_ref: 'HEAD' })
const previewKind = ref('manual'), preferenceBusy = ref(false), keyCheck = ref('')
let manualLocationRequest = 0
const tabs = [{ id: 'code', short: '代码', label: '源代码' }, { id: 'knowledge', short: '检索', label: '知识检索' }, { id: 'calls', short: '调用', label: '函数调用' }, { id: 'symbols', short: '函数', label: '模块与函数' }, { id: 'variables', short: '变量', label: '变量变化' }, { id: 'production', short: '验证', label: '需求与验证' }, { id: 'manual', short: '说明', label: '详细说明书' }, { id: 'history', short: '版本', label: '版本对比' }, { id: 'overview', short: '总览', label: '阅读总览' }]
const commonViews = ['code', 'calls', 'knowledge', 'production']
const primaryTabs = computed(() => tabs.filter(item => commonViews.includes(item.id) || (!navigationExpanded.value && item.id === tab.value)))
const secondaryTabs = tabs.filter(item => !commonViews.includes(item.id))
const program = computed(() => revision.value?.program || { files: [], symbols: [], calls: [], entry_points: [], limitations: [] })
const hasProjectFiles = computed(() => Boolean(revision.value?.sources?.length))
const { symbols, byId, selectedSymbol, filteredSymbols, selectedCalls, callers, variables, variableSymbols,
  visibleSymbols, symbolPage, symbolPages, visibleVariables, variablePage, variablePages,
} = useRevisionLists({ program, tab, selectedId, symbolQuery, symbolFile, variableQuery, variableScope })
const sourceRevision = computed(() => tab.value === 'manual' && manual.value
  ? (reportSourceRevision.value?.revision_id === manual.value.revision_id ? reportSourceRevision.value : revision.value?.revision_id === manual.value.revision_id ? revision.value : null)
  : revision.value)
const sourcesByPath = computed(() => new Map((sourceRevision.value?.sources || []).map(source => [source.path, source])))
const selectedSource = computed(() => sourcesByPath.value.get(sourcePath.value))
const hasSourcePanel = computed(() => ['code', 'calls', 'symbols', 'variables', 'knowledge', 'manual'].includes(tab.value))
const codeFirst = computed(() => tab.value === 'code')
const rightPane = computed(() => {
  if (page.value === 'scratch') return 'AI 对话'
  if (page.value !== 'workspace' || !revision.value || !hasSourcePanel.value) return ''
  if (codeFirst.value && !hasProjectFiles.value) return ''
  if (!codeFirst.value) return '参考源码'
  return editorSide.value === 'chat' ? 'AI 对话' : '审查与建议'
})
const rightPaneId = computed(() => {
  if (page.value === 'scratch') return 'scratch-chat'
  if (!codeFirst.value) return 'reference-source'
  return editorSide.value === 'chat' ? 'project-chat' : 'review-details'
})
const rightPaneOpen = computed(() => page.value === 'scratch' ? scratchChatOpen.value : Boolean(rightPane.value) && detailsVisible.value)
watch([page, tab], () => { if (page.value !== 'workspace' || !codeFirst.value) focusMode.value = false })
const functions = computed(() => symbols.value.filter(s => !['module', 'class'].includes(s.kind)))
const hasKey = computed(() => Boolean(bootstrap.value.has_key))
const models = computed(() => (bootstrap.value.models || ['deepseek-flash']).map(m => typeof m === 'string' ? { id: m, name: m } : { ...m, id: m.id || m.name, name: m.label || m.name || m.id }))
const reviewModels = computed(() => bootstrap.value.review_models || models.value.map(item => ({ ...item, provider: 'deepseek' })))
const reviewProvider = computed({
  get: () => reviewModels.value.find(item => item.id === reviewModel.value)?.provider || modelProvider(reviewModel.value),
  set: provider => {
    rememberedReviewModels.value[reviewProvider.value] = reviewModel.value
    const options = reviewModels.value.filter(item => item.provider === provider)
    reviewModel.value = options.find(item => item.id === rememberedReviewModels.value[provider])?.id || options[0]?.id || reviewModel.value
  },
})
const availableReviewModels = computed(() => reviewModels.value.filter(item => item.provider === reviewProvider.value))
const reviewProviderName = computed(() => providerName(reviewProvider.value))
const selectedChatModel = ref('')
const chatModel = computed(() => selectedChatModel.value || reviewModel.value)
const chatProvider = computed(() => modelProvider(chatModel.value))
const reviewMaxCost = computed({ get: () => reviewProvider.value === 'openai' ? openaiMaxCost.value : maxCost.value,
  set: value => { if (reviewProvider.value === 'openai') openaiMaxCost.value = value; else maxCost.value = value } })
function configuredKey(provider) { return Boolean(bootstrap.value.keys?.[provider] ?? (provider === 'deepseek' && bootstrap.value.has_key)) }
const hasReviewKey = computed(() => configuredKey(reviewProvider.value))
const hasSelectedKey = computed(() => configuredKey(keyProvider.value))
const selectedKeyName = computed(() => keyProvider.value === 'openai' ? 'GPT（OpenAI）' : 'DeepSeek')
const previewProviderName = computed(() => previewKind.value === 'review' ? providerName(preview.value?.provider || modelProvider(preview.value?.model || previewPayload.value?.model)) : 'DeepSeek')
watch(keyProvider, () => { apiKey.value = ''; keyCheck.value = '' }, { flush: 'sync' })
function openSettings() {
  if (page.value !== 'settings') settingsReturnPage.value = page.value
  page.value = 'settings'
}
function configureKey(provider, message) { keyProvider.value = provider; openSettings(); notice.value = message }
const activeProject = computed(() => projects.value.find(p => p.id === revision.value?.project_id))
const latestRevision = computed(() => isLatestRevision(revision.value, activeProject.value))
const editableRevision = computed(() => tab.value !== 'manual' && latestRevision.value)
const canManageFiles = computed(() => editableRevision.value && !revisionLoading.value && !busy.value && !editorSaving.value && !editorFormatting.value)
const editorKey = computed(() => draftKey(revision.value?.project_id, sourcePath.value))
const currentDraft = computed(() => latestRevision.value ? editorDrafts.value[editorKey.value] : null)
const currentDirty = computed(() => isDirty(currentDraft.value))
// Historical snapshots never collect or save the head's in-memory drafts.
const dirtyProjectKeys = computed(() => latestRevision.value ? Object.keys(editorDrafts.value).filter(key => {
  const draft = editorDrafts.value[key]
  return draft.project_id === revision.value?.project_id && isDirty(draft)
}) : [])
const hasProjectDrafts = computed(() => dirtyProjectKeys.value.length > 0)
const selectedDiagnostic = shallowRef(null)
const generationChecks = computed(() => program.value.generation?.checks)
const generationDiagnostics = computed(() => {
  const checks = generationChecks.value
  if (!checks || !editableRevision.value || hasProjectDrafts.value || revisionLoading.value) return []
  return [...(checks.new || []), ...(checks.existing || [])].filter(item =>
    sourcesByPath.value.has(item.path) && Number.isInteger(item.line) && item.line > 0)
})
const fileDiagnostics = computed(() => {
  if (!generationDiagnostics.value.length || editorLoading.value || currentDraft.value?.revision_id !== revision.value?.revision_id) return
  const items = generationDiagnostics.value.filter(item => item.path === sourcePath.value)
  return items.length ? items : undefined
})
const activeDiagnostic = computed(() => generationDiagnostics.value.includes(selectedDiagnostic.value)
  ? selectedDiagnostic.value : fileDiagnostics.value?.[0] || generationDiagnostics.value[0])
watch([generationDiagnostics, sourcePath], () => {
  if (selectedDiagnostic.value?.path !== sourcePath.value || !generationDiagnostics.value.includes(selectedDiagnostic.value)) selectedDiagnostic.value = null
})
function locateDiagnostic(item) {
  if (!generationDiagnostics.value.includes(item) || intentBusy.value) return
  selectedDiagnostic.value = item
  locate(item.path, item.line, item.end_line || item.line)
}
function selectDiagnosticLine(line) {
  const item = fileDiagnostics.value?.find(row => row.line <= line && (row.end_line || row.line) >= line)
  if (item) selectedDiagnostic.value = item
}
function draftDiagnosticRepair() {
  const item = activeDiagnostic.value
  if (!item || !fileDiagnostics.value?.includes(item) || intentBusy.value) return
  locateDiagnostic(item)
  const hint = [item.message, item.suggestion].filter(Boolean).map(text => String(text).slice(0, 500)).join('\n')
  openIntent('diagnostic', `请修复当前文件第 ${item.line} 行的 ${item.tool} ${item.code || ''} 问题，保留原有功能。\n${hint}`)
}
const generationContext = computed(() => ({
  revision_id: revision.value?.revision_id || '', active_path: sourcePath.value,
  drafts: dirtyProjectKeys.value.map(key => {
    const draft = editorDrafts.value[key]
    return { path: draft.path, content: draft.content, expected_sha256: draft.expected_sha256, disk_sha256: draft.disk_sha256 }
  }),
}))
const executionContext = computed(() => ({ ...generationContext.value,
  pendingRequirements: revision.value?.program?.generation_state?.pending || 0, runSettings: runSettings.value,
  project_id: revision.value?.project_id || '', latest_revision_id: activeProject.value?.latest_revision_id || '', files: (revision.value?.sources || []).map(source => source.path),
}))
const scratchDirty = computed(() => scratch.value.content !== scratch.value.savedContent || scratch.value.path !== scratch.value.savedPath)
const chatContext = computed(() => {
  if (page.value === 'scratch') {
    return { key: 'scratch:' + scratchSequence.value, path: scratch.value.path.trim() || 'main.py', content: scratch.value.content, dirty: scratchDirty.value }
  }
  const source = selectedSource.value
  if (!source || !revision.value || !codeFirst.value) return null
  const fileKey = draftKey(revision.value.project_id, source.path)
  if (!editableRevision.value) return { key: 'snapshot:' + fileKey + ':' + revision.value.revision_id, path: source.path, content: source.content, dirty: false }
  const draft = currentDraft.value
  if (editorLoading.value || draft?.revision_id !== revision.value.revision_id) return null
  return { key: draft.historyKey, path: source.path, content: draft.content, dirty: currentDirty.value }
})
const chatProps = computed(() => ({
  sessions: chatSessions.value, context: chatContext.value, model: chatModel.value, models: reviewModels.value,
  hasKey: configuredKey(chatProvider.value), maxCost: Number(chatProvider.value === 'openai' ? openaiMaxCost.value : maxCost.value),
  stream: (payload, options) => streamEditorChat(token.value, payload, options),
}))
const anyDirty = computed(() => scratchDirty.value || Object.values(editorDrafts.value).some(isDirty))
const localFindings = computed(() => revision.value?.findings || [])
const workspaceFindings = computed(() => review.value?.report?.findings || localFindings.value)
const currentFileName = computed(() => sourcePath.value.split('/').at(-1) || '源代码')
const activeTab = computed(() => tabs.find(t => t.id === tab.value)?.label || '阅读总览')
const jobPercent = computed(() => Math.min(100, Math.max(0, Math.round(Number(job.value?.progress) || 0))))
watch(() => sourceRevision.value?.revision_id, () => {
  const dirtyPaths = dirtyProjectKeys.value.map(key => editorDrafts.value[key].path)
  openedFiles.value = [...new Set([sourcePath.value, ...dirtyPaths].filter(Boolean))]
})
watch(sourcePath, path => {
  if (path && !openedFiles.value.includes(path)) openedFiles.value = [...openedFiles.value, path]
})
watch([editorKey, editableRevision, () => revision.value?.revision_id], async () => {
  const sequence = ++editorLoadSequence
  if (!editableRevision.value || !selectedSource.value) { editorLoading.value = false; return }
  editorLoading.value = true
  try { await ensureEditorDraft(revision.value.project_id, revision.value.revision_id, sourcePath.value) }
  catch (e) { if (sequence === editorLoadSequence) error.value = e.message }
  finally { if (sequence === editorLoadSequence) editorLoading.value = false }
})
watch(() => revision.value?.revision_id, () => { selectedFindingIndex.value = 0 })
watch(() => revision.value?.project_id, () => { generationMode.value = 'ai'; runSettings.value = null })
watch([showExplorer, showDetails, explorerWidth, detailsWidth, bottomOpen, navigationExpanded, projectExpanded], () => {
  try { localStorage.setItem('reviewdesk.workspace-layout', JSON.stringify(layoutSnapshot())) } catch { /* The database remains the persistent layout source. */ }
  if (layoutReady.value) {
    clearTimeout(layoutSaveTimer)
    layoutSaveTimer = setTimeout(() => saveWorkspaceLayout().catch(e => { notice.value = '布局保存失败：' + e.message }), 250)
  }
})
function layoutSnapshot() { return { explorer: showExplorer.value, details: showDetails.value, explorerWidth: explorerWidth.value, detailsWidth: detailsWidth.value, bottom: bottomOpen.value, navigationExpanded: navigationExpanded.value, projectExpanded: projectExpanded.value } }
function applyLayout(saved) {
  showExplorer.value = saved.explorer !== false; showDetails.value = saved.details !== false; bottomOpen.value = saved.bottom === true
  navigationExpanded.value = saved.navigationExpanded === true; projectExpanded.value = saved.projectExpanded === true
  if (Number.isFinite(saved.explorerWidth)) explorerWidth.value = Math.max(180, Math.min(360, saved.explorerWidth))
  if (Number.isFinite(saved.detailsWidth)) detailsWidth.value = Math.max(300, Math.min(560, saved.detailsWidth))
}
function loadLayout() {
  try {
    applyLayout(JSON.parse(localStorage.getItem('reviewdesk.workspace-layout') || '{}'))
  } catch { /* Use the default layout on first launch. */ }
}
async function loadWorkspaceLayout() {
  try { applyLayout(await api('/settings/layout')) }
  catch (e) { notice.value = '读取布局设置失败：' + e.message }
  await nextTick()
  layoutReady.value = true
}
function saveWorkspaceLayout() {
  clearTimeout(layoutSaveTimer)
  const snapshot = layoutSnapshot()
  layoutSaveRequest = layoutSaveRequest.catch(() => {}).then(() => post('/settings/layout', snapshot))
  return layoutSaveRequest
}
function selectView(id) {
  // Saved review reports open within the single code workspace.
  page.value = 'workspace'; tab.value = id === 'review' ? 'code' : id; focusMode.value = false
  if (id === 'calls') showDetails.value = false
  if (id === 'review') editorSide.value = 'review'
  const finding = workspaceFindings.value[selectedFindingIndex.value]
  if (id === 'review' && finding) locate(finding.path, finding.start_line, finding.end_line)
  else if (id !== 'calls' && hasSourcePanel.value && sourceRevision.value && !selectedSource.value) openSourceFile(sourceRevision.value.sources?.[0]?.path || '')
}
function toggleExplorer() {
  if (focusMode.value) { focusMode.value = false; showExplorer.value = true }
  else showExplorer.value = !showExplorer.value
}
function foldExplorer() {
  showExplorer.value = false
  nextTick(() => leftToggle.value?.focus())
}
function toggleRightPane() {
  if (page.value === 'scratch') scratchChatOpen.value = !scratchChatOpen.value
  else showDetails.value = !showDetails.value
  nextTick(() => rightToggle.value?.focus())
}
function selectEditorSide(side) {
  editorSide.value = side
  showDetails.value = true
}
function revealSource() {
  if (hasSourcePanel.value && !codeFirst.value) showDetails.value = true
}
function toggleFocus() {
  if (page.value !== 'workspace' || !revision.value || !codeFirst.value) return
  focusMode.value = !focusMode.value
  projectToolsOpen.value = false; layoutMenuOpen.value = false
}
function collapseAuxiliary() {
  navigationExpanded.value = false; projectExpanded.value = false; bottomOpen.value = false
  projectToolsOpen.value = false; layoutMenuOpen.value = false; collapseSignal.value++
  workbenchRoot.value?.querySelectorAll('.primary-content details').forEach(item => { item.open = false })
}
function closeToolbarMenus(event) {
  const menu = event.target?.closest('.toolbar-disclosure')
  if (!menu?.classList.contains('project-tools')) projectToolsOpen.value = false
  if (!menu?.classList.contains('layout-menu')) layoutMenuOpen.value = false
}
function setToolbarOpen(name, open) {
  if (name === 'project') { projectToolsOpen.value = open; if (open) layoutMenuOpen.value = false }
  else { layoutMenuOpen.value = open; if (open) projectToolsOpen.value = false }
}
function selectFinding(index) {
  const finding = workspaceFindings.value[index]
  if (!finding) return
  selectedFindingIndex.value = index; page.value = 'workspace'; tab.value = 'code'; selectEditorSide('review')
  locate(finding.path, finding.start_line, finding.end_line)
}
function openSourceFile(path) {
  if (!hasSourcePanel.value) tab.value = 'code'
  page.value = 'workspace'; locate(path, 0, 0)
  if (codeFirst.value) selectedFindingIndex.value = workspaceFindings.value.findIndex(item => item.path === path)
}
function locateLabResult({ path, line }) {
  labOpen.value = false
  tab.value = 'code'; page.value = 'workspace'
  locate(path, line)
}
function closeSourceFile(path) {
  const key = draftKey(revision.value?.project_id, path)
  if (editableRevision.value && isDirty(editorDrafts.value[key])) { pendingEditorAction.value = { kind: 'close', key, path }; return }
  closeCleanFile(path)
}
function createProjectFile(name) {
  let path = name.trim()
  if (path && !path.includes('.')) path += '.py'
  if (!/^[^\\/:]+\.py$/i.test(path)) { error.value = '请填写 Python 文件名，例如 main.py。'; return false }
  return changeProjectFiles('files', () => ({ files: [{ path, content_base64: '' }] }))
}
function attachProjectFiles(files) {
  return changeProjectFiles('files', async () => ({ files: await projectFilePayload(files) }))
}
function requestFileDeletion(path) {
  if (!canManageFiles.value) return
  pendingFileDelete.value = { path, revisionId: revision.value.revision_id }
  nextTick(() => fileDeleteDialog.value?.showModal())
}
function dismissFileDeletion() {
  fileDeleteDialog.value?.close()
  pendingFileDelete.value = null
}
function deleteProjectFile() {
  const target = pendingFileDelete.value
  dismissFileDeletion()
  if (!target || target.revisionId !== revision.value?.revision_id) return false
  return changeProjectFiles('files/delete', () => ({ path: target.path }))
}
async function changeProjectFiles(route, readBody) {
  if (!canManageFiles.value) return false
  const id = revision.value.revision_id
  const spec = specificationId.value
  let completed = false
  await runJob(async () => post(`/revisions/${encodeURIComponent(id)}/${route}`, await readBody()), async result => {
    const removed = result.removed_paths || [], added = result.added_paths || []
    for (const path of removed) delete editorDrafts.value[draftKey(result.project_id, path)]
    if (revision.value?.revision_id !== id) { await refreshProjects(); return }
    const selected = sourcePath.value
    const previousTabs = [...openedFiles.value]
    const previousIndex = revision.value.sources.findIndex(file => file.path === selected)
    await refreshProjects()
    if (revision.value?.revision_id !== id) return
    await openRevision(result.revision_id)
    if (revision.value?.revision_id !== result.revision_id) return
    specificationId.value = spec
    if (!codeFirst.value) tab.value = 'code'
    const sources = revision.value.sources.map(file => file.path)
    const available = new Set(sources)
    openedFiles.value = [...new Set([...previousTabs.filter(path => available.has(path)), ...added])]
    if (added.length) {
      openSourceFile(added[0])
      notice.value = `已添加 ${added.length} 个文件。`
    } else {
      const tabs = openedFiles.value
      const tabIndex = previousTabs.indexOf(selected)
      const neighbor = tabs[tabIndex] || tabs.at(-1) || sources[Math.min(previousIndex, sources.length - 1)]
      openSourceFile(removed.includes(selected) ? neighbor || '' : selected)
      notice.value = result.save_target === 'file' ? `${result.path} 已移到回收站。` : `已从项目中删除 ${result.path}。`
    }
    invalidateEditorPreview()
    completed = true
  })
  if (completed) {
    await nextTick()
    workbenchRoot.value?.querySelector('.editor-tab.active')?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
    if (sourcePath.value) editorRef.value?.focus()
    else workbenchRoot.value?.querySelector('.editor-add-file')?.focus()
  }
  return completed
}
function closeCleanFile(path) {
  openedFiles.value = openedFiles.value.filter(item => item !== path)
  if (sourcePath.value === path) openSourceFile(openedFiles.value.at(-1) || '')
}
function draftKey(project, path) { return `${project || ''}:${path}` }
function isDirty(draft) { return Boolean(draft && draft.content !== draft.original) }
function normalizedCode(content) { return String(content).replace(/\r\n?/g, '\n') }
function invalidateEditorPreview() { preview.value = null; previewPayload.value = null; reviewRequest.value = null }
async function ensureEditorDraft(projectId, revisionId, path, reload = false) {
  const key = draftKey(projectId, path), existing = editorDrafts.value[key]
  const pending = openingDrafts.get(key)
  if (pending?.revisionId === revisionId) return pending.request
  if (!reload && existing?.revision_id === revisionId) return existing
  const entry = { revisionId }
  openingDrafts.set(key, entry)
  try {
    entry.request = readEditorDraft(key, projectId, revisionId, path, entry)
    return await entry.request
  } finally {
    if (openingDrafts.get(key) === entry) openingDrafts.delete(key)
  }
}
async function readEditorDraft(key, projectId, revisionId, path, entry) {
  const opened = await post('/editor/open', { revision_id: revisionId, path })
  if (openingDrafts.get(key) !== entry) return null
  const original = normalizedCode(opened.content)
  const latest = editorDrafts.value[key]
  if (isDirty(latest) && latest.original !== original) throw new Error(`${path} 的文件内容已有更新。请下载草稿，或放弃修改后重新打开。`)
  const draft = { ...opened, project_id: projectId, original, content: isDirty(latest) ? latest.content : original,
    historyKey: latest?.historyKey || `${key}:${revisionId}` }
  editorDrafts.value[key] = draft
  return draft
}
function updateEditor(content) {
  if (!currentDraft.value || editorSaving.value) return
  currentDraft.value.content = content
  invalidateEditorPreview()
}
function openScratch() {
  if (!scratchDirty.value) {
    scratch.value = { path: 'main.py', content: '', savedContent: '', savedPath: 'main.py' }
    scratchSequence.value++
  }
  page.value = 'scratch'; focusMode.value = false; error.value = ''
  nextTick(() => scratchEditorRef.value?.focus())
}
function updateScratch(content) { scratch.value.content = content }
async function readScratchFile(files) {
  if (busy.value || editorSaving.value) return
  try {
    const list = Array.from(files || [])
    if (list.length !== 1 || !list[0].name.toLowerCase().endsWith('.py')) throw new Error('请选择一个 .py 文件。')
    const file = list[0]
    if (file.size > 256 * 1024) throw new Error('单个 Python 文件最多 256 KiB。')
    const candidate = { path: file.name, content: normalizedCode(decodePythonBytes(await file.arrayBuffer(), file.name)) }
    if (scratchDirty.value) pendingEditorAction.value = { kind: 'replace', candidate }
    else replaceScratch(candidate)
  } catch (e) { error.value = e.message }
}
function replaceScratch(candidate) {
  scratch.value = { ...candidate, savedContent: '', savedPath: 'main.py' }
  scratchSequence.value++; openScratch()
}
async function scratchFileInput(event) { await readScratchFile(event.target.files); event.target.value = '' }
async function saveScratch() {
  if (busy.value || editorSaving.value || editorFormatting.value) return false
  const path = scratch.value.path.trim()
  if (!path || !/\.py$/i.test(path) || /[\\/:]/.test(path) || path === '.py') { error.value = '请填写 Python 文件名，例如 main.py。'; return false }
  editorSaving.value = true
  const content = scratch.value.content
  let completed = false
  try {
    await runJob(() => post('/import', { project_name: path.replace(/\.py$/i, ''), language: 'python', new_project: true, files: [{ path, content }] }), async result => {
      await importFinished(result)
      if (revision.value?.revision_id !== result.revision_id) return
      scratch.value.savedContent = content; scratch.value.savedPath = path
      openSourceFile(path); completed = true
      notice.value = '代码已保存到工作台，可以继续编辑或审查。'
    })
  } finally { editorSaving.value = false }
  return completed
}
async function saveEditorDraft(key) {
  const current = editorDrafts.value[key]
  if (!isDirty(current)) return true
  if (!editableRevision.value || current.project_id !== revision.value.project_id) {
    error.value = '请打开项目最新版本后保存。'; return false
  }
  const draft = await ensureEditorDraft(current.project_id, revision.value.revision_id, current.path)
  const content = draft.content, path = draft.path
  const tabsBeforeSave = [...openedFiles.value], selectedBeforeSave = sourcePath.value
  const selectedSpecification = specificationId.value
  let completed = false
  await runJob(() => post('/editor/save', { revision_id: draft.revision_id, path, content, expected_sha256: draft.expected_sha256, disk_sha256: draft.disk_sha256 }), async result => {
    // Mark just this saved content clean before the new-revision watcher rebases other tabs.
    editorDrafts.value[key] = { ...draft, original: content, content }
    await refreshProjects()
    if (!await openRevision(result.revision_id, selectedBeforeSave || path)) return
    specificationId.value = selectedSpecification
    await ensureEditorDraft(draft.project_id, result.revision_id, path)
    openedFiles.value = tabsBeforeSave.filter(item => sourcesByPath.value.has(item))
    openSourceFile(selectedBeforeSave || path)
    invalidateEditorPreview()
    notice.value = result.message || (draft.save_target === 'file' ? '文件已保存，新版本已建立。' : '工作台代码已保存，新版本已建立。')
    completed = true
  })
  return completed
}
function saveCurrentEditor() {
  return page.value === 'scratch' ? saveScratch() : saveProjectDrafts([editorKey.value])
}
function continueRequirement({ path, revisionId, reference }) {
  if (!memoryOpen.value || !editableRevision.value || intentBusy.value || !reference || path !== sourcePath.value ||
      revision.value?.revision_id !== revisionId || currentDraft.value?.revision_id !== revisionId) return
  tab.value = 'code'
  openIntent('continuation', '', reference)
  if (intentTarget.value?.kind === 'continuation') memoryOpen.value = false
}
function openIntent(kind = page.value === 'scratch' ? 'scratch' : 'project', description = '', reference = '') {
  if (intentBusy.value || intentTarget.value) return
  if (kind === 'project' && !hasProjectFiles.value) kind = 'first'
  const isScratch = kind === 'scratch'
  if (kind !== 'new' && !isScratch && (!editableRevision.value ||
    (kind !== 'first' && currentDraft.value?.revision_id !== revision.value.revision_id))) return
  intentError.value = ''
  intentTarget.value = { kind, description, reference, revisionId: revision.value?.revision_id,
    path: ['new', 'first'].includes(kind) ? 'main.py' : isScratch ? scratch.value.path : sourcePath.value,
    fileKey: isScratch ? scratchSequence.value : currentDraft.value?.historyKey }
}

async function submitIntent(block) {
  const target = intentTarget.value
  if (!target || !block || intentBusy.value) return
  intentError.value = ''
  try {
    if (target.revisionId !== revision.value?.revision_id) throw new Error('项目版本已切换，请返回目标文件重新插入。')
    if (target.kind === 'new' || target.kind === 'first') {
      const content = block + '\n'
      if (target.kind === 'first') {
        if (!canManageFiles.value || hasProjectFiles.value) throw new Error('项目文件已经变化，请重新打开。')
        if (!await attachProjectFiles([new File([content], target.path)])) throw new Error(error.value || '无法添加入口文件。')
      } else {
        let created = false
        await runJob(() => post('/import', { project_name: '中文编程项目', language: 'python', new_project: true,
          files: [{ path: target.path, content }] }), async result => {
          await importFinished(result)
          created = Boolean(result.revision_id && revision.value?.revision_id === result.revision_id)
          if (created) openSourceFile(target.path)
        })
        if (!created) throw new Error(error.value || '项目暂时无法打开，请在项目列表中查看。')
      }
      intentTarget.value = null
      await previewNewProgram()
      return
    }
    const isScratch = target.kind === 'scratch'
    const editor = isScratch ? scratchEditorRef.value : editorRef.value
    if (!editor || (isScratch ? page.value !== 'scratch' || scratchSequence.value !== target.fileKey :
      !editableRevision.value || sourcePath.value !== target.path || currentDraft.value?.historyKey !== target.fileKey)) {
      throw new Error('当前文件已切换，请返回目标文件重新插入。')
    }
    editor.insertIntent(block, ['repair', 'diagnostic', 'acceptance', 'continuation'].includes(target.kind))
    intentTarget.value = null
    await nextTick()
    editor.focus()
  } catch (e) {
    if (intentTarget.value) intentError.value = e.message
    else error.value = e.message
  }
}

async function previewNewProgram() {
  const { project_id, revision_id } = revision.value
  const path = sourcePath.value
  await ensureEditorDraft(project_id, revision_id, path)
  await nextTick()
  if (revision.value?.revision_id === revision_id && sourcePath.value === path) openGeneration(true)
}
async function generateScratch() {
  if (!scratch.value.content.trim()) { openIntent('scratch'); return }
  if (!await saveScratch()) return
  try { await previewNewProgram() } catch (e) { error.value = e.message }
}
async function writeRepair({ path, description, kind = 'repair', revisionId }) {
  if (kind === 'acceptance') {
    if (revision.value?.revision_id !== revisionId || !latestRevision.value || hasProjectDrafts.value) return
    acceptanceOpen.value = false
    tab.value = 'code'
  }
  if (!editableRevision.value || intentBusy.value || !sourcesByPath.value.has(path) || hasProjectDrafts.value) return
  const { project_id, revision_id } = revision.value
  runOpen.value = false; runSettings.value = null
  openSourceFile(path)
  try {
    await ensureEditorDraft(project_id, revision_id, path)
    await nextTick()
    if (revision.value?.revision_id === revision_id && sourcePath.value === path) openIntent(kind, description)
  } catch (e) { error.value = e.message }
}
function openGeneration(guided = false, settings = null) {
  if (intentBusy.value) return
  continueToRun.value = guided === true
  runSettings.value = settings
  runOpen.value = false
  generationOpen.value = true
}
function closeGeneration() {
  generationOpen.value = false; continueToRun.value = false; runSettings.value = null
}
function openExecution() {
  if (!revision.value?.revision_id || busy.value || editorSaving.value || editorFormatting.value || editorLoading.value) return
  runSettings.value = null
  runOpen.value = true
}
async function generationApplied({ result, snapshot, openRun }) {
  const projectId = revision.value?.project_id
  const guide = openRun ?? continueToRun.value, settings = runSettings.value
  closeGeneration()
  if ((result.project_id && result.project_id !== projectId) ||
      (snapshot?.revision_id && snapshot.revision_id !== revision.value?.revision_id)) return
  const previousPath = sourcePath.value, tabsBefore = [...openedFiles.value]
  const changed = new Set(result.changed_paths || [])
  // Never discard buffers changed since the generation snapshot, or other projects.
  for (const captured of snapshot?.drafts || []) {
    const key = draftKey(projectId, captured.path), current = editorDrafts.value[key]
    if (changed.has(captured.path) && current?.content === captured.content && (current.expected_sha256 ?? null) === captured.expected_sha256 && (current.disk_sha256 ?? null) === captured.disk_sha256) delete editorDrafts.value[key]
  }
  editorSaving.value = true
  try {
    await refreshProjects()
    if (revision.value?.project_id !== projectId || (snapshot?.revision_id && snapshot.revision_id !== revision.value.revision_id)) return
    if (!await openRevision(result.revision_id, previousPath || result.changed_paths?.[0])) return
    openedFiles.value = tabsBefore.filter(path => sourcesByPath.value.has(path))
    const path = sourcesByPath.value.has(previousPath) ? previousPath : result.changed_paths?.[0]
    if (path) { openSourceFile(path); await ensureEditorDraft(result.project_id || projectId, result.revision_id, path) }
    if (revision.value?.revision_id !== result.revision_id) return
    invalidateEditorPreview()
    notice.value = result.message || '需求代码已应用，项目记事本已同步。'
    if (guide && latestRevision.value) {
      runSettings.value = settings || { entryPath: sourcesByPath.value.has('main.py') ? 'main.py' : path }
      runOpen.value = true
    }
  } catch (e) { error.value = e.message }
  finally { editorSaving.value = false }
}
async function generationDemoCreated(result) {
  generationOpen.value = false; runSettings.value = null
  await importFinished(result)
  if (revision.value?.revision_id !== result.revision_id) { closeGeneration(); return }
  tab.value = 'code'; generationMode.value = 'demo'
  openSourceFile('controller.py')
  runSettings.value = { entryPath: 'controller.py' }
  await nextTick()
  generationOpen.value = true
}
function configureGeneration(provider) { closeGeneration(); configureKey(provider, '设置密钥后，可返回代码并继续生成需求块。') }
async function saveProjectDrafts(keys = dirtyProjectKeys.value) {
  if (revisionLoading.value || busy.value || editorSaving.value || editorFormatting.value) return false
  if (!keys.length) return true
  editorSaving.value = true
  try {
    for (const key of keys) if (!await saveEditorDraft(key)) return false
    return true
  } catch (e) { error.value = e.message; return false }
  finally { editorSaving.value = false }
}
async function formatEditor(isScratch = false) {
  if (busy.value || editorSaving.value || editorFormatting.value) return
  const draft = isScratch ? scratch.value : currentDraft.value
  if (!draft) return
  const before = draft.content
  editorFormatting.value = true; error.value = ''
  try {
    const formatted = await post('/editor/format', { content: before })
    if (draft.content === before) { draft.content = normalizedCode(formatted.content); invalidateEditorPreview() }
  } catch (e) { error.value = e.message }
  finally { editorFormatting.value = false }
}
function downloadEditor(isScratch = false) {
  const draft = isScratch ? scratch.value : currentDraft.value
  if (!draft) return
  // Browser downloads use UTF-8; align a Python encoding cookie with those bytes.
  const lines = draft.content.split('\n')
  for (let index = 0; index < Math.min(2, lines.length); index++) lines[index] = lines[index].replace(/^(\s*#.*?coding[:=]\s*)[-\w.]+/, '$1utf-8')
  const url = URL.createObjectURL(new Blob([lines.join('\n')], { type: 'text/x-python;charset=utf-8' }))
  const link = document.createElement('a')
  link.href = url; link.download = draft.path.split('/').at(-1) || 'main.py'; link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}
async function resolveEditorAction(save = false) {
  const action = pendingEditorAction.value
  if (!action) return
  if (action.kind === 'replace') { replaceScratch(action.candidate); pendingEditorAction.value = null; return }
  if (action.kind === 'close') {
    if (save) {
      if (busy.value || editorSaving.value) return
      editorSaving.value = true
      try { if (!await saveEditorDraft(action.key)) return }
      catch (e) { error.value = e.message; return }
      finally { editorSaving.value = false }
    } else {
      delete editorDrafts.value[action.key]
      invalidateEditorPreview()
    }
    closeCleanFile(action.path)
  }
  pendingEditorAction.value = null
}
function beforeUnload(event) { if (anyDirty.value) { event.preventDefault(); event.returnValue = '' } }
function resizePanel(kind, delta) {
  const target = kind === 'explorer' ? explorerWidth : detailsWidth
  const maximum = kind === 'explorer' ? explorerMaximum.value : detailsMaximum.value
  target.value = Math.max(kind === 'explorer' ? 180 : 300, Math.min(maximum, Math.min(maximum, target.value) + delta))
}
function updateViewport() { viewportWidth.value = window.innerWidth }
function beginResize(event, kind) {
  if (event.button !== 0) return
  panelDrag = { kind, x: event.clientX }; event.currentTarget.setPointerCapture(event.pointerId)
}
function moveResize(event) {
  if (!panelDrag) return
  resizePanel(panelDrag.kind, (event.clientX - panelDrag.x) * (panelDrag.kind === 'explorer' ? 1 : -1)); panelDrag.x = event.clientX
}
function endResize() { panelDrag = null }
function showProblems() { showExplorer.value = true; explorerMode.value = 'problems'; selectView('review') }
function toggleBottom(name = 'jobs') { bottomOpen.value = focusMode.value || bottomTab.value !== name ? true : !bottomOpen.value; bottomTab.value = name; focusMode.value = false }
watch([reviewDimensions, specificationId, gitScopeId, reviewBudget, reviewCategory, reviewModel, reviewMaxCost, () => revision.value?.revision_id], () => {
  if (previewKind.value === 'review') { preview.value = null; previewPayload.value = null }
  reviewRequest.value = null
}, { deep: true, flush: 'sync' })

async function api(path, options = {}) {
  const response = await fetch(`/api${path}`, { ...options, headers: { 'Content-Type': 'application/json', ...(token.value ? { 'X-ReviewDesk-Token': token.value } : {}), ...options.headers } })
  let data
  try { data = await response.json() } catch { throw new Error(`后台响应无法读取（HTTP ${response.status}）。请确认本地服务已启动。`) }
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `请求失败（HTTP ${response.status}）`)
  return data
}
function post(path, body = {}) { return api(path, { method: 'POST', body: JSON.stringify(body) }) }
function fail(reason) { error.value = reason?.message || String(reason); busy.value = false; job.value = null }
async function refreshProjects() { projects.value = (await api('/projects')).projects || [] }
async function refreshJobs() {
  if (jobsBusy.value || !token.value) return
  jobsBusy.value = true; jobsError.value = ''
  try { recentJobs.value = (await api('/jobs?limit=20')).jobs || [] }
  catch (e) { jobsError.value = '读取任务记录失败：' + e.message }
  finally { jobsBusy.value = false }
}
async function start() {
  error.value = ''
  try {
    bootstrap.value = await api('/bootstrap')
    token.value = bootstrap.value.token
    connected.value = true
    if (models.value.length) model.value = models.value[0].id
    await Promise.all([refreshProjects(), refreshJobs(), loadPreferences(), loadWorkspaceLayout()])
    if (projects.value[0]?.latest_revision_id) await openRevision(projects.value[0].latest_revision_id)
    const running = recentJobs.value.find(item => ['queued', 'running'].includes(item.status))
    if (running) trackJob(running)
  } catch (e) { fail(e); connected.value = false }
}
async function openRevision(id, preferredPath = '') {
  if (!id) return false
  const sequence = ++revisionSequence
  const isCurrent = () => alive.value && sequence === revisionSequence
  error.value = ''; revisionLoading.value = true
  try {
    const view = await readRevisionWorkspace(api, id, isCurrent)
    if (!view || !isCurrent()) return false
    const next = view.revision
    // Commit in one synchronous turn so a slow request cannot mix two projects.
    revision.value = next
    specificationId.value = ''; gitScopeId.value = ''; productionEvidence.value = []
    importLimitations.value = next.program?.limitations || []
    selectedId.value = ''; sourceLine.value = 0; sourceEnd.value = 0
    const retainSelection = preferredPath && next.sources?.some(source => source.path === preferredPath)
    sourcePath.value = retainSelection ? preferredPath : next.sources?.[0]?.path || ''
    symbolFile.value = ''; variableScope.value = ''; comparison.value = null; searchResults.value = null
    preview.value = null; reportSourceRevision.value = null; manualLocationRequest++
    manualScopePath.value = ''; manualScopeSymbol.value = ''
    revisions.value = view.revisions; baseRevision.value = view.baseRevision
    manuals.value = view.manuals; manual.value = view.manual
    reviews.value = view.reviews; review.value = view.review
    if (view.manual && view.manual.revision_id !== id) sourcePath.value = ''
    if (view.review) locateReview(view.review)
    else if (!retainSelection && next.findings?.[0]) { const first = next.findings[0]; locate(first.path, first.start_line, first.end_line) }
    projectName.value = next.project_name || '我的 Python 项目'
    page.value = 'workspace'
    return true
  } catch (e) {
    if (isCurrent()) error.value = e.message
    return false
  } finally {
    if (isCurrent()) revisionLoading.value = false
  }
}
// A late secondary lookup must not replace the newly opened project, even on failure.
async function readForSelection(path) {
  const selected = revision.value, sequence = revisionSequence
  const active = () => alive.value && sequence === revisionSequence && selected === revision.value
  try {
    const result = await api(path)
    return active() ? result : null
  } catch (e) {
    if (active()) throw e
    return null
  }
}
async function runJob(request, after) {
  if (busy.value) return
  busy.value = true; error.value = ''; notice.value = ''; preview.value = null
  job.value = { progress: 0, message: '正在准备…' }
  try {
    const started = await request()
    if (!started.job_id) throw new Error('后台未返回任务编号。')
    const deadline = Date.now() + 20 * 60 * 1000
    let delay = 60
    while (alive.value && Date.now() < deadline) {
      const update = await api(`/jobs/${encodeURIComponent(started.job_id)}`)
      job.value = { ...update, id: update.id || started.job_id }
      if (['done', 'completed', 'succeeded', 'success'].includes(update.status)) {
        await after(update.result || {})
        busy.value = false; job.value = null
        return
      }
      if (['failed', 'error', 'cancelled', 'interrupted'].includes(update.status)) throw new Error(update.error?.detail || update.error?.message || update.error || update.message || (update.status === 'interrupted' ? '后台重启后任务已中断，请重新操作。' : '任务执行失败。'))
      // Small saves often finish within one frame of the first response.
      await new Promise(resolve => setTimeout(resolve, delay))
      delay = Math.min(600, delay * 2)
    }
    if (alive.value) throw new Error('等待任务超时。后台任务可能仍在运行，可稍后重新打开项目查看。')
  } catch (e) { fail(e) } finally { journalRefresh.value++; await refreshJobs() }
}
async function importFinished(result) {
  importOpen.value = false
  await refreshProjects()
  await openRevision(result.revision_id)
  if (result.git_scope_id) gitScopeId.value = result.git_scope_id
  tab.value = 'code'
  importLimitations.value = [...new Set([...importLimitations.value, ...(result.limitations || [])])]
  notice.value = result.message || '导入完成，本地检查已就绪。可以保存审查报告，或先预览再运行 AI 审查。'
}
function demo() { runJob(() => post('/demo'), importFinished) }
function openNewProject() {
  if (!connected.value || busy.value || editorSaving.value || editorFormatting.value) return
  newProjectError.value = ''; newProjectOpen.value = true
}
async function createBlankProject(name) {
  if (!connected.value || busy.value || editorSaving.value || editorFormatting.value) return
  const title = String(name || '').trim()
  if (!title || title.length > 150 || /[\u0000-\u001f\u007f]/.test(title)) {
    newProjectError.value = '请输入 1–150 个字符的项目名称，不包含控制字符。'; return
  }
  newProjectError.value = ''
  await runJob(() => post('/projects', { project_name: title }), async result => {
    // Existing project and scratch drafts stay in their independent sessions.
    newProjectOpen.value = false
    await refreshProjects()
    await openRevision(result.revision_id)
    if (revision.value?.revision_id !== result.revision_id) throw new Error('项目已创建，但暂时无法打开。请从项目列表重新打开。')
    selectView('code'); showExplorer.value = true; explorerMode.value = 'files'
    notice.value = '空白项目已创建。添加第一个 Python 文件开始编写。'
  })
  if (newProjectOpen.value && error.value) newProjectError.value = error.value
}
function openImport(existing = false) {
  importProjectId.value = existing ? revision.value?.project_id || '' : ''
  boundImportFolder.value = existing ? revision.value?.source_path || activeProject.value?.source_path || '' : ''
  projectName.value = existing ? revision.value?.project_name || '' : '我的 Python 项目'
  uploadFiles.value = []; uploadRoot.value = ''; uploadSummary.value = ''; folderPath.value = boundImportFolder.value; pastedCode.value = ''; pastedPath.value = 'main.py'
  importMode.value = boundImportFolder.value ? 'folder' : 'upload'
  error.value = ''; importOpen.value = true
}
async function readFiles(event) {
  error.value = ''; uploading.value = true; uploadFiles.value = []; uploadRoot.value = ''; uploadSummary.value = ''
  try {
    const selected = selectPythonFiles(event.target.files, event.target.hasAttribute('webkitdirectory'))
    const decoded = []
    for (const file of selected.files) decoded.push({ path: file.webkitRelativePath || file.name, content: decodePythonBytes(await file.arrayBuffer(), file.name) })
    uploadFiles.value = decoded; uploadRoot.value = selected.root
    uploadSummary.value = `将读取 ${decoded.length} 个 Python 文件，已跳过 ${selected.skipped} 个环境、构建、敏感或非 Python 文件。`
    if (selected.root && !importProjectId.value) projectName.value = selected.root
  } catch (e) { fail(e) }
  finally { uploading.value = false }
  event.target.value = ''
}
function submitImport() {
  if (boundImportFolder.value) {
    if (importProjectId.value !== revision.value?.project_id || importMode.value !== 'folder' || folderPath.value !== boundImportFolder.value) {
      error.value = '此项目只能重新扫描原目录。导入其他来源请另建项目。'; return
    }
    return refreshProject()
  }
  if (!projectName.value.trim()) { error.value = '请填写项目名称。'; return }
  if (importMode.value === 'git') {
    if (!gitImport.value.repo_path.trim() || !gitImport.value.base_ref.trim() || !gitImport.value.head_ref.trim()) { error.value = '请填写仓库目录、基准与目标提交。'; return }
    return runJob(() => post('/git/import', { name: projectName.value.trim(), ...gitImport.value, ...(importProjectId.value ? { project_id: importProjectId.value } : {}) }), importFinished)
  }
  const common = { project_name: projectName.value.trim(), language: 'python', new_project: !importProjectId.value, ...(importProjectId.value ? { project_id: importProjectId.value } : {}) }
  if (importMode.value === 'folder') {
    if (!folderPath.value.trim()) { error.value = '请填写本机目录的完整路径。'; return }
    return runJob(() => post('/import-folder', { ...common, path: folderPath.value.trim() }), importFinished)
  }
  const files = importMode.value === 'paste' ? [{ path: pastedPath.value.trim(), content: pastedCode.value }] : uploadFiles.value
  if (!files.length || (importMode.value === 'paste' && !files[0].content.trim())) { error.value = '请先选择代码文件，或粘贴需要阅读的 Python 源码。'; return }
  return runJob(() => post('/import', { ...common, files, ...(importMode.value === 'upload' && uploadRoot.value ? { root_prefix: uploadRoot.value } : {}) }), importFinished)
}
function selectSymbol(symbol, line, navigate = false) {
  if (!symbol) return
  selectedId.value = symbol.id; locate(symbol.path, line || symbol.start_line, line ? line : symbol.end_line)
  if (navigate) tab.value = 'symbols'
}
function focusCallSymbol(symbol) { if (symbol) selectedId.value = symbol.id }
function locate(path, line, endLine = line) {
  sourcePath.value = path; sourceLine.value = line; sourceEnd.value = endLine; revealSource()
  // Clicking the same call site again is a new navigation even if its props match.
  nextTick(() => {
    if (!currentDirty.value && sourcePath.value === path && sourceLine.value === line && sourceEnd.value === endLine) editorRef.value?.goToLine(line, endLine)
  })
}
function nameOf(id) {
  const symbol = byId.value.get(id)
  return symbol?.qualified_name || symbol?.name || '未确定的调用方'
}
function kindName(kind) { return ({ module: '模块', class: '类', function: '函数', method: '方法', async_function: '异步函数' })[kind] || kind || '代码单元' }
function eventName(kind) { return ({ assign: '赋值', assignment: '赋值', parameter: '接收参数', augmented_assign: '更新', augassign: '更新', loop: '循环取值', delete: '删除', return: '返回', annotated_assign: '声明与赋值' })[kind] || kind }
function manualPayload(useAi) { return { revision_id: revision.value.revision_id, use_ai: useAi, model: model.value, max_cost_cny: maxCost.value, focus: manualFocus.value.trim(), budget: Number(budget.value), detail: manualDetail.value, scope_path: manualScopePath.value, scope_symbol: manualScopeSymbol.value } }
async function loadManual(id) {
  const loaded = await readForSelection(`/manuals/${encodeURIComponent(id)}`)
  if (!loaded) return false
  manual.value = loaded
  reportSourceRevision.value = null; manualLocationRequest++
  sourceLine.value = 0; sourceEnd.value = 0
  sourcePath.value = revision.value?.revision_id === manual.value.revision_id ? revision.value.sources?.[0]?.path || '' : ''
  return true
}
async function locateManual(reference) {
  const reportId = manual.value?.id, reportRevisionId = manual.value?.revision_id, request = ++manualLocationRequest
  error.value = ''
  try {
    const resolved = await resolveManualSource(reference, reportRevisionId, reportSourceRevision.value || revision.value,
      id => api(`/revisions/${encodeURIComponent(id)}`))
    if (request !== manualLocationRequest || manual.value?.id !== reportId) return
    reportSourceRevision.value = resolved.snapshot
    locate(resolved.path, resolved.start_line, resolved.end_line)
  } catch (e) { if (request === manualLocationRequest && manual.value?.id === reportId) error.value = e.message }
}
async function retryManualExport(id) {
  if (exportBusy.value || busy.value || id !== manual.value?.id) return
  exportBusy.value = true; error.value = ''
  try {
    const updated = await post(`/manuals/${encodeURIComponent(id)}/export`)
    if (manual.value?.id === id) manual.value = updated
    if (updated.export_status === 'saved') notice.value = 'Markdown 文件已保存；本次没有调用模型。'
  } catch (e) { error.value = e.message } finally { exportBusy.value = false }
}
function generateManual(useAi = false) {
  if (!revision.value) return
  const payload = { ...(useAi ? previewPayload.value : manualPayload(false)), ...(useAi ? { preview_id: preview.value?.preview_id } : {}) }
  if (useAi && !payload.preview_id) { error.value = '请重新预览发送范围，再确认生成。'; return }
  runJob(() => post('/manual', payload), async result => {
    manuals.value = (await api(`/manuals?revision_id=${encodeURIComponent(revision.value.revision_id)}`)).manuals || []
    await loadManual(result.manual_id || result.id || manuals.value[0]?.id)
    tab.value = 'manual'
    notice.value = manual.value?.export_status === 'failed' ? '说明书已保存，自动导出文件失败。可在下方重试保存或直接下载。'
      : manual.value?.parts?.length ? `详细说明已分为 ${manual.value.parts.length} 卷保存。当前显示总览，可下载全部分卷 ZIP。`
      : payload.detail === 'summary' ? '简要说明已生成，展示主要结构与重点问题；需要展开时可选择详细说明。'
      : '详细说明已生成。所有说明都应结合右侧对应版本的源码核对。'
  })
}
async function previewAi() {
  if (!hasKey.value) { configureKey('deepseek', '请先配置 DeepSeek API Key，再预览本次发送范围。'); return }
  busy.value = true; error.value = ''
  try { previewKind.value = 'manual'; previewPayload.value = manualPayload(true); preview.value = await post('/manual/preview', previewPayload.value) } catch (e) { fail(e) } finally { busy.value = false }
}
function reviewPayload(useAi) {
  const dimensions = normalizeDimensions(reviewDimensions.value)
  if (!dimensions.length) throw new Error('请至少选择一个审查方向。')
  return { revision_id: revision.value.revision_id, use_ai: useAi, model: reviewModel.value, budget: Number(reviewBudget.value), max_cost_cny: reviewMaxCost.value,
    category: reviewCategory.value, review_dimensions: dimensions, specification_id: specificationId.value || null, git_scope_id: gitScopeId.value || null }
}
async function loadReview(id) {
  if (!id) return false
  const loaded = await readForSelection(`/reviews/${encodeURIComponent(id)}`)
  if (!loaded) return false
  if (loaded.revision_id !== revision.value?.revision_id) throw new Error('审查报告版本与当前代码不同，请从任务记录打开该报告。')
  review.value = loaded
  locateReview(loaded)
  return true
}
function locateReview(loaded) {
  const first = loaded.report?.findings?.[0]
  selectedFindingIndex.value = first ? 0 : -1
  if (first) locate(first.path, first.start_line, first.end_line)
}
async function reviewFinished(result) {
  reviewRequest.value = null
  if (result.revision_id && result.revision_id !== revision.value?.revision_id && !await openRevision(result.revision_id)) return
  const saved = await readForSelection(`/reviews?revision_id=${encodeURIComponent(revision.value.revision_id)}`)
  if (!saved) return
  reviews.value = saved.reviews || []
  if (!await loadReview(result.review_id || result.id || reviews.value[0]?.id)) return
  selectView('review'); showDetails.value = true
  notice.value = '审查报告已保存，可逐条核对、标记处理状态并导出。'
}
async function runReview(useAi = false) {
  if (!revision.value || revisionLoading.value || busy.value || editorSaving.value || editorFormatting.value) return
  if (!useAi && hasProjectDrafts.value && !await saveProjectDrafts()) return
  if (useAi && hasProjectDrafts.value) { error.value = '代码已修改，请保存并重新预览审查。'; return }
  let payload
  try { payload = { ...(useAi ? previewPayload.value : reviewPayload(false)), ...(useAi ? { preview_id: preview.value?.preview_id } : {}) } }
  catch (e) { error.value = e.message; return }
  if (useAi && (!payload.preview_id || previewKind.value !== 'review')) { error.value = '请先重新预览审查发送范围。'; return }
  const fingerprint = JSON.stringify(payload)
  if (reviewRequest.value?.fingerprint !== fingerprint) reviewRequest.value = { fingerprint, id: crypto.randomUUID() }
  payload.client_request_id = reviewRequest.value.id
  return runJob(() => post('/review', payload), reviewFinished)
}
async function previewReview() {
  if (!revision.value || revisionLoading.value || busy.value || editorSaving.value || editorFormatting.value) return
  if (!hasReviewKey.value) { configureKey(reviewProvider.value, `请先配置 ${reviewProviderName.value} API Key，再预览审查发送范围。`); return }
  if (hasProjectDrafts.value && !await saveProjectDrafts()) return
  busy.value = true; error.value = ''
  try { previewKind.value = 'review'; previewPayload.value = reviewPayload(true); preview.value = await post('/review/preview', previewPayload.value) }
  catch (e) { fail(e) } finally { busy.value = false }
}
async function setFindingStatus(index, status, judgmentNote) {
  if (!review.value || findingBusy.value) return
  findingBusy.value = true; error.value = ''
  const reportId = review.value.id
  try {
    const updated = await post(`/reviews/${encodeURIComponent(reportId)}/findings`, { index, status, judgment_note: judgmentNote })
    if (review.value?.id === reportId) review.value = updated
  } catch (e) { error.value = e.message } finally { findingBusy.value = false }
}
async function verifyFinding(index, record, onSaved) {
  if (!review.value || findingBusy.value) return
  findingBusy.value = true; error.value = ''
  const reportId = review.value.id
  try {
    const updated = await post(`/reviews/${encodeURIComponent(reportId)}/verification`, { index, ...record, fix_commit: record.fix_commit?.trim() || null })
    journalRefresh.value++
    if (review.value?.id === reportId) { review.value = updated; onSaved?.() }
    notice.value = '核查记录已保存。'
  } catch (e) {
    error.value = e.message
    try {
      const latest = await api(`/reviews/${encodeURIComponent(reportId)}`)
      if (review.value?.id === reportId) { review.value = latest; error.value += ' 已读取最新报告，请继续操作。' }
    } catch { error.value += ' 暂时无法重新读取报告，请稍后重新打开。' }
  } finally { findingBusy.value = false }
}
function refreshProject() {
  if (!revision.value) return
  const directory = revision.value.source_path
  return runJob(() => post(`/projects/${encodeURIComponent(revision.value.project_id)}/refresh`), async result => {
    await importFinished(result)
    notice.value = directory ? '已重新扫描原目录并检查最新代码。' : '已复查当前快照。更新源码请点击“导入新版本”。'
  })
}
async function openJobResult(record) {
  const result = record.result || {}
  if (result.review_id || result.manual_id) {
    const kind = result.review_id ? 'reviews' : 'manuals'
    const id = result.review_id || result.manual_id
    const revisionId = result.revision_id || (await readForSelection(`/${kind}/${encodeURIComponent(id)}`))?.revision_id
    if (!revisionId || !await openRevision(revisionId)) return
    if (result.review_id) {
      if (review.value?.id !== id && !await loadReview(id)) return
      selectView('review'); showDetails.value = true
    } else {
      if (manual.value?.id !== id && !await loadManual(id)) return
      tab.value = 'manual'
    }
  } else if (result.groups && result.query) {
    query.value = result.query; rewrite.value = result; tab.value = 'knowledge'
    if (revision.value) await searchKnowledge()
  } else if (result.revision_id && (result.added_paths?.length || result.removed_paths?.length)) {
    await openRevision(result.revision_id)
    if (revision.value?.revision_id === result.revision_id) {
      selectView('code')
      if (result.added_paths?.length) openSourceFile(result.added_paths[0])
    }
  } else if (result.revision_id) { if (await openRevision(result.revision_id)) tab.value = 'code' }
  else throw new Error('该任务没有可打开的结果；请按错误说明重新操作。')
}
async function openJournalEvent(event, projectId) {
  if (!projectId || revision.value?.project_id !== projectId || busy.value || journalOpening.value) return
  journalOpening.value = true
  try {
    if (revision.value.revision_id !== event.revision_id && !await openRevision(event.revision_id)) return
    if (revision.value?.project_id !== projectId || revision.value?.revision_id !== event.revision_id) return
    if (event.review_id) {
      if (review.value?.id !== event.review_id && !await loadReview(event.review_id)) return
      selectView('review')
      showDetails.value = true
      if (Number.isInteger(event.finding_index)) selectFinding(event.finding_index)
    } else if (event.evidence_id) {
      selectView('production')
      await nextTick()
      productionPanel.value?.openEvidence(event.revision_id, event.evidence_id)
    } else {
      selectView('code')
      if (event.path && event.kind !== 'remove') openSourceFile(event.path)
    }
  } catch (e) { error.value = e.message }
  finally { journalOpening.value = false }
}
function trackJob(record) {
  return runJob(async () => ({ job_id: record.id }), result => openJobResult({ ...record, result }))
}
async function cancelJob(record) {
  try { await post(`/jobs/${encodeURIComponent(record.id)}/cancel`); await refreshJobs(); notice.value = '已请求取消排队任务。' }
  catch (e) { error.value = e.message }
}
async function recoverJob(record) {
  return runJob(() => post(`/jobs/${encodeURIComponent(record.id)}/recover`), result => openJobResult({ ...record, result }))
}
async function loadPreferences() {
  try {
    const saved = await api('/settings/preferences'), data = saved.preferences || saved
    if (models.value.some(item => item.id === data.model)) model.value = data.model
    if (reviewModels.value.some(item => item.id === (data.review_model || data.model))) reviewModel.value = data.review_model || data.model
    if (data.openai_max_cost_cny) openaiMaxCost.value = data.openai_max_cost_cny
    if (data.max_cost_cny) maxCost.value = data.max_cost_cny
    if (data.budget) reviewBudget.value = data.budget
    if (data.manual_budget) budget.value = data.manual_budget
    if (['summary', 'detailed'].includes(data.manual_detail)) manualDetail.value = data.manual_detail
  } catch (e) { notice.value = '未能读取常用设置，当前使用默认值：' + e.message }
}
async function savePreferences() {
  preferenceBusy.value = true; error.value = ''
  try { await post('/settings/preferences', { model: model.value, review_model: reviewModel.value, openai_max_cost_cny: openaiMaxCost.value, max_cost_cny: maxCost.value, budget: Number(reviewBudget.value), manual_budget: Number(budget.value), manual_detail: manualDetail.value }); notice.value = '常用参数已保存在本机。' }
  catch (e) { error.value = e.message } finally { preferenceBusy.value = false }
}
async function checkKey() {
  const provider = keyProvider.value
  settingsBusy.value = true; error.value = ''; keyCheck.value = ''
  try { const result = await post('/settings/check-key', { provider }); if (keyProvider.value === provider) keyCheck.value = result.message || `${providerName(provider)} 连接验证成功。` }
  catch (e) { error.value = e.message } finally { settingsBusy.value = false }
}
async function searchKnowledge() {
  if (!query.value.trim() || !revision.value) return
  const seq = ++searchSequence
  const params = { revision_id: revision.value.revision_id, query: query.value.trim(), strategy: strategy.value, groups: rewrite.value?.groups || [] }
  searchBusy.value = true; error.value = ''
  try {
    const { results } = await post('/knowledge/search', params)
    if (seq !== searchSequence) return
    searchResults.value = results
    selectedUnits.value = results.map(result => result.id)
  } catch (e) { if (seq === searchSequence) error.value = e.message }
  finally { if (seq === searchSequence) searchBusy.value = false }
}
function toggleUnit(id) {
  selectedUnits.value = selectedUnits.value.includes(id) ? selectedUnits.value.filter(item => item !== id) : [...selectedUnits.value, id]
}
async function previewRewrite() {
  if (!hasKey.value) { configureKey('deepseek', '补充搜索词需要 DeepSeek 密钥；也可以直接本地检索。'); return }
  error.value = ''; busy.value = true
  try {
    previewKind.value = 'rewrite'
    preview.value = await post('/query-rewrite/preview', { query: query.value.trim(), model: model.value, max_cost_cny: maxCost.value })
  } catch (e) { error.value = e.message } finally { busy.value = false }
}
function confirmPreview() {
  if (previewKind.value === 'review') return runReview(true)
  if (previewKind.value === 'manual') return generateManual(true)
  const id = preview.value.preview_id
  return runJob(() => post('/query-rewrite', { preview_id: id }), async result => {
    query.value = result.query
    rewrite.value = result
    await searchKnowledge()
    notice.value = '搜索词已补充。本次检索结果可同时用于代码说明和定向审查。'
  })
}
async function useEvidence(kind) {
  if (!revision.value || revisionLoading.value || !selectedUnits.value.length) return
  const provider = kind === 'review' ? reviewProvider.value : 'deepseek'
  if (!configuredKey(provider)) { configureKey(provider, `已保留选中的源码。请设置 ${providerName(provider)} 密钥后返回知识检索。`); return }
  if (kind === 'review' && hasProjectDrafts.value) {
    if (await saveProjectDrafts()) { tab.value = 'knowledge'; notice.value = '修改已保存，请重新检索并选择新版本的代码片段。' }
    return
  }
  const selection = { query: query.value.trim(), strategy: strategy.value, groups: rewrite.value?.groups || [],
    unit_ids: searchResults.value.filter(hit => selectedUnits.value.includes(hit.id)).map(hit => hit.id) }
  const common = { revision_id: revision.value.revision_id, use_ai: true, model: kind === 'review' ? reviewModel.value : model.value, max_cost_cny: kind === 'review' ? reviewMaxCost.value : maxCost.value,
    budget: Math.max(2000, Number(reviewBudget.value)), evidence_selection: selection }
  busy.value = true; error.value = ''
  try {
    previewKind.value = kind
    previewPayload.value = kind === 'review' ? { ...reviewPayload(true), ...common } : { ...common, focus: selection.query, detail: manualDetail.value }
    preview.value = await post('/' + kind + '/preview', previewPayload.value)
  } catch (e) { error.value = e.message } finally { busy.value = false }
}
async function compare() {
  compareBusy.value = true; error.value = ''
  try {
    const result = await readForSelection(`/compare?base_id=${encodeURIComponent(baseRevision.value)}&target_id=${encodeURIComponent(revision.value.revision_id)}`)
    if (result) comparison.value = result
  } catch (e) { error.value = e.message } finally { compareBusy.value = false }
}
async function saveKey() {
  if (!apiKey.value.trim()) { error.value = '请填写 API Key。'; return }
  const provider = keyProvider.value
  settingsBusy.value = true; error.value = ''
  try {
    const result = await post('/settings/key', { key: apiKey.value.trim(), remember: rememberKey.value, provider })
    updateKeyStatus(provider, result.has_key)
    if (provider === keyProvider.value) { apiKey.value = ''; keyCheck.value = '' }
    notice.value = `${providerName(provider)} 密钥已配置，可以返回审查页面预览模型请求。`
  } catch (e) { fail(e) } finally { settingsBusy.value = false }
}
async function deleteKey() {
  const provider = keyProvider.value
  settingsBusy.value = true; error.value = ''
  try {
    await api(`/settings/key?provider=${provider}`, { method: 'DELETE' })
    updateKeyStatus(provider, false)
    if (provider === keyProvider.value) { apiKey.value = ''; keyCheck.value = '' }
    notice.value = `已移除 ${providerName(provider)} 密钥。`
  } catch (e) { fail(e) } finally { settingsBusy.value = false }
}
function updateKeyStatus(provider, configured) {
  bootstrap.value.keys = { ...bootstrap.value.keys, [provider]: Boolean(configured) }
  if (provider === 'deepseek') bootstrap.value.has_key = Boolean(configured)
}
async function importKey(event) {
  const file = event.target.files?.[0], provider = keyProvider.value
  if (!file) return
  settingsBusy.value = true; error.value = ''
  try {
    if (file.size > 4096) throw new Error('密钥文件过大，请选择只包含 API Key 的文本文件。')
    const key = parseKeyFile(await file.text())
    if (provider === keyProvider.value) { apiKey.value = key; keyCheck.value = ''; notice.value = '密钥已填入，点击“保存密钥”完成配置。' }
  } catch (e) { error.value = e.message } finally { event.target.value = ''; settingsBusy.value = false }
}
async function removeProject() {
  if (!confirmDelete.value) return
  const id = confirmDelete.value.id
  try {
    await api(`/projects/${encodeURIComponent(id)}`, { method: 'DELETE' })
    for (const key of Object.keys(editorDrafts.value)) if (editorDrafts.value[key].project_id === id) delete editorDrafts.value[key]
    if (revision.value?.project_id === id) { revision.value = null; manuals.value = []; manual.value = null }
    confirmDelete.value = null
    await refreshProjects()
    notice.value = '项目及其知识库记录已删除，原始代码文件不受影响。'
  } catch (e) { fail(e) }
}
function stopActiveChats() {
  for (const session of chatSessions.value.values()) session.controller?.abort()
}
async function quit() {
  if (anyDirty.value) { error.value = '还有未保存的代码，请先保存或下载，再退出。'; return }
  stopActiveChats()
  try { if (layoutReady.value) await saveWorkspaceLayout(); await post('/shutdown'); connected.value = false; notice.value = '本地后台已退出。可以关闭此窗口。' } catch (e) { fail(e) }
}
function keydown(event) {
  if (intentTarget.value || generationOpen.value || runOpen.value || memoryOpen.value || acceptanceOpen.value || labOpen.value) {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') event.preventDefault()
    return
  }
  if (event.key === 'Escape') { importOpen.value = false; preview.value = null; confirmDelete.value = null; pendingEditorAction.value = null; focusMode.value = false; projectToolsOpen.value = false; layoutMenuOpen.value = false }
  if (event.defaultPrevented) return
  if ((event.ctrlKey || event.metaKey) && event.altKey && event.key.toLowerCase() === 'i' &&
      (page.value === 'scratch' || (page.value === 'workspace' && editableRevision.value && hasSourcePanel.value))) {
    event.preventDefault(); openIntent(); return
  }
  if ((event.ctrlKey || event.metaKey) && event.altKey && event.key.toLowerCase() === 'n') { event.preventDefault(); openScratch(); return }
  if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === 's') { event.preventDefault(); if (page.value === 'scratch' || editableRevision.value) saveCurrentEditor(); return }
  const editing = event.target?.closest('input, textarea, select, [contenteditable="true"]')
  if ((event.ctrlKey || event.metaKey) && event.shiftKey && !event.altKey && event.key === 'Enter' && !editing) { event.preventDefault(); toggleFocus() }
  if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && !event.target?.closest('input, textarea, select, [contenteditable="true"]')) {
    if (event.key.toLowerCase() === 'b') { event.preventDefault(); toggleExplorer() }
    if (event.key.toLowerCase() === 'j') { event.preventDefault(); toggleBottom() }
  }
}
onMounted(() => { updateViewport(); loadLayout(); start(); window.addEventListener('keydown', keydown); window.addEventListener('resize', updateViewport); window.addEventListener('pointerdown', closeToolbarMenus); window.addEventListener('beforeunload', beforeUnload) })
onUnmounted(() => { alive.value = false; stopActiveChats(); clearTimeout(layoutSaveTimer); window.removeEventListener('keydown', keydown); window.removeEventListener('resize', updateViewport); window.removeEventListener('pointerdown', closeToolbarMenus); window.removeEventListener('beforeunload', beforeUnload) })
</script>

<template>
  <div ref="workbenchRoot" class="app-shell ide-shell" :class="{ 'explorer-hidden': !explorerVisible, 'focus-mode': focusMode }" :style="{ '--explorer-width': `${explorerWidth}px`, '--details-width': `${Math.min(detailsWidth, detailsMaximum)}px` }">
    <nav class="activity-bar" aria-label="工作区功能">
      <a class="activity-brand" href="#" title="ReviewDesk 工作台" @click.prevent="selectView('code')">R</a>
      <button v-for="item in primaryTabs" :key="item.id" class="activity-button" :class="{ active: page === 'workspace' && tab === item.id }" :aria-label="item.label" :aria-current="page === 'workspace' && tab === item.id ? 'page' : undefined" :title="item.label" @click="selectView(item.id)"><WorkbenchIcon :name="item.id"/><span class="activity-label" aria-hidden="true">{{ item.short }}</span></button>
      <button class="activity-button activity-more" :aria-expanded="navigationExpanded" aria-controls="secondary-navigation" :aria-label="navigationExpanded ? '收起更多功能' : '展开更多功能'" @click="navigationExpanded = !navigationExpanded"><WorkbenchIcon :name="navigationExpanded ? 'collapse' : 'more'"/><span class="activity-label" aria-hidden="true">{{ navigationExpanded ? '收起' : '更多' }}</span></button>
      <div v-show="navigationExpanded" id="secondary-navigation" class="activity-secondary"><button v-for="item in secondaryTabs" :key="item.id" class="activity-button" :class="{ active: page === 'workspace' && tab === item.id }" :aria-label="item.label" :aria-current="page === 'workspace' && tab === item.id ? 'page' : undefined" :title="item.label" @click="selectView(item.id)"><WorkbenchIcon :name="item.id"/><span class="activity-label" aria-hidden="true">{{ item.short }}</span></button></div>
      <button class="activity-button activity-settings" :class="{ active: page === 'settings' }" aria-label="模型与设置" title="模型与设置" @click="page === 'settings' ? (page = settingsReturnPage) : openSettings()"><WorkbenchIcon name="settings"/><span class="activity-label" aria-hidden="true">设置</span></button>
    </nav>
    <aside v-show="explorerVisible" id="workspace-explorer" class="sidebar" aria-label="资源管理器">
      <div class="explorer-title"><strong>ReviewDesk <span>工作区</span></strong><button class="icon-button" title="隐藏侧栏（Ctrl+B）" aria-label="隐藏侧栏" aria-expanded="true" aria-controls="workspace-explorer" @click="foldExplorer"><WorkbenchIcon name="panel"/></button></div>
      <details class="explorer-projects project-manager" :open="projectExpanded || !revision" @toggle="revision && layoutReady && (projectExpanded = $event.target.open)"><summary :title="revision?.project_name || '项目管理'">项目 <span>{{ projects.length }}</span><strong>{{ revision?.project_name || '导入或打开项目' }}</strong></summary>
        <div class="explorer-project-tools"><button class="button primary import-button" :disabled="!connected || busy" @click="openImport(false)">＋ 导入项目</button><button class="button" title="打开示例项目" :disabled="busy || !connected" @click="demo">示例</button></div>
        <div class="project-list" v-memo="[projects, revision?.project_id, page, busy, editorSaving, revisionLoading]">
        <div v-for="project in projects" :key="project.id" class="project-row" :class="{ active: revision?.project_id === project.id && page === 'workspace' }"><button class="project-select" :disabled="busy || editorSaving" @click="openRevision(project.latest_revision_id)"><WorkbenchIcon class="project-icon" name="folder"/><span><strong>{{ project.name }}</strong><small>{{ project.revision_count || 1 }} 个版本 · Python</small></span></button><button class="project-delete" :disabled="busy || editorSaving || revisionLoading" :aria-label="`删除项目 ${project.name}`" @click="confirmDelete = project">×</button></div>
        <p v-if="!projects.length" class="sidebar-empty">导入 Python 项目，开始阅读与审查。</p>
      </div>
      </details>
      <WorkspaceExplorer v-if="revision" :sources="sourceRevision?.sources || []" :findings="workspaceFindings" :current-path="sourcePath" :selected-index="selectedFindingIndex" :file-actions-disabled="!canManageFiles" @delete-file="requestFileDeletion" @file-menu="button => projectFileMenu?.prepare(button)" v-model:mode="explorerMode" @open="openSourceFile" @locate="(finding, index) => selectFinding(index)"/>
      <div v-else class="explorer-welcome"><strong>打开你的代码</strong><p>文件目录与审查问题将在这里显示。</p><button class="text-button" :disabled="busy || !connected" @click="demo">打开示例项目 →</button></div>
    </aside>
    <div v-if="viewportWidth > 1050" v-show="explorerVisible" class="pane-resizer explorer-resizer" role="separator" tabindex="0" aria-label="调整资源管理器宽度" aria-orientation="vertical" :aria-valuenow="Math.min(explorerWidth, explorerMaximum)" :aria-valuemin="180" :aria-valuemax="explorerMaximum" @pointerdown="beginResize($event, 'explorer')" @pointermove="moveResize" @pointerup="endResize" @lostpointercapture="endResize" @keydown.left.prevent="resizePanel('explorer', -20)" @keydown.right.prevent="resizePanel('explorer', 20)"></div>
    <main class="main-shell">
      <header class="topbar">
        <div class="breadcrumb"><button v-if="!focusMode" ref="leftToggle" class="icon-button" :aria-label="explorerVisible ? '隐藏资源管理器' : '显示资源管理器'" :aria-expanded="explorerVisible" aria-controls="workspace-explorer" title="切换资源管理器（Ctrl+B）" @click="toggleExplorer"><WorkbenchIcon name="panel"/></button><span class="workspace-caption">{{ focusMode ? '专注代码' : '项目' }}</span>{{ page === 'settings' ? '模型与设置' : revision?.project_name || '欢迎' }}</div>
        <div class="top-actions">
          <button v-if="!focusMode" class="button subtle" :disabled="!connected || busy || editorSaving || editorFormatting" @click="openNewProject">＋ 新建项目</button>
          <button v-if="!focusMode" class="button subtle new-code-button" :disabled="busy || editorSaving" title="新建代码（Ctrl+Alt+N）" @click="openScratch">＋ 新建代码<span v-if="scratchDirty" class="dirty-dot" aria-label="有未保存的草稿">●</span></button>
          <button v-if="!focusMode && revision && page === 'workspace'" class="button subtle" title="收起项目管理、更多功能、任务与所有辅助详情" @click="collapseAuxiliary"><WorkbenchIcon name="collapse"/>收起辅助信息</button>
          <button v-if="revision && page === 'workspace' && codeFirst" class="button subtle focus-toggle" :aria-pressed="focusMode" title="专注代码（Ctrl+Shift+Enter），Esc 退出" @click="toggleFocus"><WorkbenchIcon name="focus"/>{{ focusMode ? '退出专注' : '专注代码' }}</button>
          <details v-if="!focusMode" class="layout-menu toolbar-disclosure" :open="layoutMenuOpen" @toggle="setToolbarOpen('layout', $event.target.open)"><summary>布局</summary><div class="toolbar-popover"><button :aria-pressed="showExplorer" @click="showExplorer = !showExplorer">{{ showExplorer ? '收起' : '展开' }}项目侧栏 <kbd>Ctrl+B</kbd></button><button v-if="rightPane" :aria-expanded="rightPaneOpen" :aria-controls="rightPaneId" @click="toggleRightPane">{{ rightPaneOpen ? '收起' : '展开' }}{{ rightPane }}</button><button :aria-expanded="bottomOpen" @click="toggleBottom()">{{ bottomOpen ? '收起' : '展开' }}任务面板 <kbd>Ctrl+J</kbd></button></div></details>
          <button v-if="page === 'settings'" class="button subtle" @click="page = settingsReturnPage">返回工作台</button>
        </div>
      </header>
      <div v-if="error" class="notice error global-notice" role="alert"><span>{{ error }}</span><button v-if="!connected" class="text-button" @click="start">重新连接</button><button aria-label="关闭错误提示" @click="error = ''">×</button></div>
      <div v-if="notice" class="notice success global-notice" role="status"><span>{{ notice }}</span><button aria-label="关闭提示" @click="notice = ''">×</button></div>
      <div v-if="job" class="task-progress" role="status"><div><span class="spinner"></span><strong>{{ job.message || '正在分析代码…' }}</strong><small>{{ jobPercent }}%</small></div><progress :value="jobPercent" max="100"></progress></div>

      <div v-if="page === 'settings'" class="content settings-page">
        <div class="page-title"><span class="eyebrow">YOUR LOCAL WORKSPACE</span><h1>模型与设置</h1><p>本地分析帮助你读懂结构；大模型结合代码证据，把解释写得更完整。</p></div>
        <section class="card settings-card">
          <div class="card-heading"><div><h2>AI 密钥</h2><p>选择服务并粘贴密钥，也可以从文本文件导入。</p></div></div>
          <div class="segmented key-provider-tabs" aria-label="选择密钥服务"><button v-for="provider in ['deepseek', 'openai']" :key="provider" :disabled="settingsBusy" :class="{ active: keyProvider === provider }" :aria-pressed="keyProvider === provider" @click="keyProvider = provider">{{ provider === 'openai' ? 'GPT（OpenAI）' : 'DeepSeek' }}<span class="key-configured-dot" :class="{ ready: configuredKey(provider) }" :title="configuredKey(provider) ? '已配置密钥' : '尚未配置'"></span></button></div>
          <div class="key-setting-heading"><strong>{{ selectedKeyName }} API</strong><span class="badge" :class="{ green: hasSelectedKey }">{{ hasSelectedKey ? '已配置密钥' : '尚未配置' }}</span></div>
          <label>API Key<input v-model="apiKey" :disabled="settingsBusy" type="password" :placeholder="`输入 ${selectedKeyName} API Key`" autocomplete="off" spellcheck="false" maxlength="512"></label>
          <label class="checkbox-label"><input v-model="rememberKey" :disabled="settingsBusy" type="checkbox">保存到 Windows 安全凭据；取消勾选仅本次使用</label>
          <div class="button-row"><button class="button primary" :disabled="settingsBusy || !connected" @click="saveKey">保存密钥</button><label class="button file-input" :class="{ disabled: settingsBusy }">从文件导入<input type="file" accept=".txt,.key,text/plain" :disabled="settingsBusy" @change="importKey"></label><button class="button" :disabled="settingsBusy || !hasSelectedKey" @click="checkKey">验证连接</button><button v-if="hasSelectedKey" class="button" :disabled="settingsBusy" @click="deleteKey">移除密钥</button></div>
          <p class="field-help">{{ keyProvider === 'openai' ? 'GPT 用于代码审查和 AI 对话。' : 'DeepSeek 用于代码审查、AI 对话、深入讲解和搜索词补充。' }}验证连接不发送代码。</p>
          <p v-if="keyCheck" class="notice success">{{ keyCheck }}</p>
        </section>
        <section class="card settings-card"><h2>分析与存储</h2><div class="setting-fact"><span>当前支持语言</span><strong>Python</strong></div><div class="setting-fact"><span>项目知识库</span><strong>本机 SQLite · 按项目和代码版本隔离</strong></div><div class="setting-fact"><span>变量与调用关系</span><strong>Python 源码结构分析</strong></div><div class="setting-fact"><span>说明书自动文档</span><strong>超过 5000 个非空白字符，自动保存 Markdown</strong></div><div class="setting-fact"><span>前端运行方式</span><strong>本地工作台</strong></div><div class="button-row"><a class="button" :href="`/api/diagnostics/download?token=${encodeURIComponent(token)}`" download>下载诊断信息</a><button class="button" :disabled="busy || !connected" @click="quit">退出本地后台</button></div><p class="field-help">诊断信息用于排查启动、存储与任务问题。</p></section>
      </div>

      <div v-else-if="page === 'scratch'" class="workspace-content code-first scratch-grid" :class="scratchChatOpen ? 'with-source chat-active' : 'editor-only'">
        <section class="scratch-workspace" @dragover.prevent @drop.prevent="readScratchFile($event.dataTransfer.files)">
        <div class="scratch-heading"><div><strong>新建 Python 代码</strong><span>{{ scratchDirty ? '未保存' : '空白编辑器' }}</span></div><div class="scratch-actions"><button v-if="revision" class="text-button" @click="page = 'workspace'">返回项目</button><button ref="rightToggle" class="dock-choice" :aria-expanded="scratchChatOpen" aria-controls="scratch-chat" @click="toggleRightPane"><WorkbenchIcon name="chat"/>{{ scratchChatOpen ? '收起 AI 对话' : 'AI 对话' }}</button></div></div>
        <div class="editor-toolbar scratch-toolbar"><input v-model="scratch.path" :disabled="busy || editorSaving" aria-label="新建代码文件名" placeholder="main.py"><label class="button file-input">打开 .py<input type="file" accept=".py" :disabled="busy || editorSaving" @change="scratchFileInput"></label><button class="button" :disabled="busy || editorSaving || editorFormatting" @click="formatEditor(true)">格式化</button><button class="button" @click="downloadEditor(true)">下载 .py</button><button class="button intent-insert" title="写需求（Ctrl+Alt+I）" :disabled="intentBusy" @click="openIntent()">写需求</button><button class="button generate-run" :disabled="intentBusy || !connected" title="保存为新项目，预览需求和费用，确认应用后设置运行" @click="generateScratch">生成并运行</button><button class="button primary" :disabled="busy || editorSaving || !connected" @click="saveScratch">保存到工作台</button></div>
        <p class="scratch-hint">可拖入 .py 文件，或写中文需求。“生成并运行”会先保存为新项目，再预览费用和改动。<span>Ctrl+S 保存 · Ctrl+F 查找 · Ctrl+H 替换</span></p>
        <CodeEditor ref="scratchEditorRef" :model-value="scratch.content" :file-key="`scratch:${scratchSequence}`" :read-only="busy || editorSaving || editorFormatting" @update:model-value="updateScratch" @save="saveScratch" @cursor="editorCursor = $event"/>
        <div class="editor-status"><span>Python · UTF-8</span><span>行 {{ editorCursor.line }}，列 {{ editorCursor.column }}</span></div>
        </section>
        <aside v-show="scratchChatOpen" id="scratch-chat" class="chat-dock" aria-label="AI 对话栏">
          <CodeChatPanel v-bind="chatProps" @update:model="selectedChatModel = $event" @collapse="toggleRightPane" @configure="configureKey(chatProvider, '')"/>
        </aside>
      </div>
      <div v-else-if="!revision" class="welcome content">
        <span class="eyebrow">YOUR PYTHON WORKSPACE</span><h1>从一份代码，<br>开始你的项目<span>。</span></h1><p class="welcome-subtitle">本地检查无需密钥；模型审查先预览范围与费用。<br>核对代码、标记建议，最后带走审查报告。</p><div class="button-row"><button class="button primary large welcome-intent" :disabled="intentBusy || !connected" @click="openIntent('new')">用中文创建程序</button><button class="button large" :disabled="busy || !connected" @click="openNewProject">新建空白项目</button><button class="button large" :disabled="busy || !connected" @click="openImport(false)">导入你的 Python 代码</button><button class="button large" :disabled="busy || !connected" @click="demo">先用示例体验 →</button><button class="button large" :disabled="busy || !connected" @click="openGeneration">体验需求块生成</button></div>
        <div class="welcome-flow"><div><span>01</span><strong>看见全貌</strong><p>每个文件做什么，程序从哪里开始。</p></div><i>→</i><div><span>02</span><strong>跟随调用</strong><p>谁调用谁，输入怎样成为输出。</p></div><i>→</i><div><span>03</span><strong>读懂变化</strong><p>变量何时赋值，哪些条件改变结果。</p></div><i>→</i><div><span>04</span><strong>带走说明书</strong><p>可定位、可检索、可下载的中文解释。</p></div></div>
        <div class="welcome-foot"><span>✓ 源码保存在本机</span><span>✓ 本地分析与源码定位</span><span>✓ 开箱即用的本地检查</span></div>
      </div>

      <template v-else>
        <div v-show="!focusMode" class="project-heading"><div class="project-context"><strong>{{ activeTab }}</strong><span>{{ program.files?.length || 0 }} 个文件</span><span>{{ functions.length }} 个函数</span></div>
          <button class="button project-memory-entry" :disabled="busy || revisionLoading || editorSaving" aria-haspopup="dialog" title="查看已应用需求、设置业务要求和开发约定" @click="memoryOpen = true">项目记忆</button>
          <button class="button acceptance-entry" :disabled="intentBusy" aria-haspopup="dialog" title="确认输入与预期结果，在本机执行验收用例" @click="acceptanceOpen = true">验收测试</button>
          <button class="button lab-entry" :disabled="intentBusy" aria-haspopup="dialog" title="架构图、语义检索、性能热点和生成评价" @click="labOpen = true">项目实验室</button>
          <div v-if="codeFirst && hasProjectFiles" class="editor-side-choices" role="group" aria-label="右栏视图">
            <button class="dock-choice" :aria-pressed="rightPaneOpen && editorSide === 'review'" aria-controls="review-details" @click="selectEditorSide('review')"><WorkbenchIcon name="review"/>审查与建议</button>
            <button class="dock-choice" :aria-pressed="rightPaneOpen && editorSide === 'chat'" aria-controls="project-chat" @click="selectEditorSide('chat')"><WorkbenchIcon name="chat"/>AI 对话</button>
          </div>
          <button v-if="rightPane" ref="rightToggle" class="right-pane-toggle" :aria-controls="rightPaneId" :aria-expanded="rightPaneOpen" :aria-label="(rightPaneOpen ? '收起' : '展开') + '右侧面板'" :title="(rightPaneOpen ? '收起' : '展开') + rightPane" @click="toggleRightPane"><WorkbenchIcon name="panel" class="right-pane-icon"/><span v-if="!rightPaneOpen && !codeFirst">展开{{ rightPane }}</span></button>
          <details class="project-tools toolbar-disclosure" :open="projectToolsOpen" @toggle="setToolbarOpen('project', $event.target.open)"><summary>项目操作</summary><div class="toolbar-popover"><select v-memo="[revisions, revision.revision_id, busy, editorSaving]" :value="revision.revision_id" :disabled="busy || editorSaving" aria-label="切换代码版本" @change="projectToolsOpen = false; openRevision($event.target.value)"><option v-for="(item, index) in revisions" :key="item.id || item.revision_id" :value="item.id || item.revision_id">{{ index === 0 ? '最新版本' : '历史版本' }} · {{ displayDate(item.created_at || item.created) }}</option></select><button class="button" :disabled="busy || editorSaving || revisionLoading" @click="projectToolsOpen = false; refreshProject()">{{ revision.source_path ? '重新扫描目录' : '重新检查快照' }}</button><button class="button" :disabled="busy || editorSaving || revisionLoading" @click="projectToolsOpen = false; openImport(true)">导入新版本</button></div></details></div>
        <div class="workspace-content" :class="{ 'with-source': rightPaneOpen, 'code-first': codeFirst, 'editor-only': codeFirst && !rightPaneOpen, 'chat-active': codeFirst && rightPaneOpen && editorSide === 'chat' }">
          <div v-show="!codeFirst || (rightPaneOpen && editorSide === 'review')" id="review-details" class="primary-content" :aria-label="codeFirst ? '审查与建议' : activeTab">
            <template v-if="codeFirst">

              <ReviewPanel compact :provider="reviewProvider" @update:provider="reviewProvider = $event" v-model:model="reviewModel" :models="availableReviewModels" :dirty="hasProjectDrafts" :collapse-signal="collapseSignal" :selected-index="selectedFindingIndex" :review="review" :reviews="reviews" :findings="localFindings" :token="token" :evidence="productionEvidence" :busy="busy || findingBusy || editorSaving || revisionLoading" @select="selectFinding" @local="runReview(false)" @preview="previewReview" @locate="locate" @status="setFindingStatus" @verify="verifyFinding" @production="tab = 'production'" @load="id => loadReview(id).catch(fail)">
                <template #panel-action><button class="icon-button pane-heading-toggle" aria-label="收起审查与建议" title="收起审查与建议" aria-expanded="true" aria-controls="review-details" @click="toggleRightPane"><WorkbenchIcon name="panel" class="right-pane-icon"/></button></template>
                <template #settings>
              <details class="card review-dimensions"><summary>审查方向与范围 <span>{{ reviewDimensions.map(value => dimensionNames[value]).join(' · ') }}</span></summary><div class="button-row"><label v-for="(label, value) in dimensionNames" :key="value" class="checkbox-label"><input v-model="reviewDimensions" type="checkbox" :value="value" :disabled="busy">{{ label }}</label></div><p v-if="!reviewDimensions.length" class="notice error">请至少选择一个审查方向。</p><div class="button-row"><span class="badge">{{ specificationId ? '已选需求快照' : '当前代码快照' }}</span><span v-if="gitScopeId" class="badge">Git 变更范围</span><button class="text-button" @click="tab = 'production'">设置需求与验证证据 →</button></div></details>
              <details class="card review-options"><summary>审查参数</summary><div class="manual-options"><label>费用上限（元）<input aria-label="审查费用上限" v-model="reviewMaxCost" :disabled="busy" type="number" min="0.01" max="100" step="0.01"></label><label>上下文预算<input v-model="reviewBudget" :disabled="busy" type="number" min="256" max="32000" step="1000"></label><label>审查重点<select v-model="reviewCategory" :disabled="busy"><option value="all">全部问题</option><option value="correctness">错误风险</option><option value="redundancy">冗余</option><option value="optimization">优化</option></select></label></div><button class="text-button" :disabled="preferenceBusy" @click="savePreferences">保存为常用参数</button></details>
                </template>
              </ReviewPanel>
            </template>
            <ProductionPanel ref="productionPanel" v-show="tab === 'production'" :api="api" :revision="revision" :revisions="revisions" :review="review" :busy="busy || findingBusy" v-model:specification-id="specificationId" v-model:git-scope-id="gitScopeId" @evidence="productionEvidence = $event" @evidence-saved="journalRefresh++" @import="request => runJob(request, importFinished)" @open-review="id => loadReview(id).catch(fail)" @error="error = $event" @notice="notice = $event"/>
            <div v-if="tab === 'overview'" class="overview-page">
              <section class="overview-hero"><div><span class="eyebrow">先用一分钟，建立阅读地图</span><h2>先找到入口，再沿着调用读下去。</h2><p>查看模块分工、程序入口和调用关系，快速掌握当前版本。</p><button class="button primary" @click="tab = 'manual'; if (!manual && !busy) generateManual(false)">生成中文代码说明 <span>→</span></button></div><div class="hero-illustration" aria-hidden="true"><div class="mini-code">main.py <span>入口</span></div><div class="mini-connector"></div><div class="mini-branches"><div>读取输入</div><div>处理逻辑</div></div><div class="mini-connector"></div><div class="mini-code end">返回结果 <span>输出</span></div></div></section>
              <div class="metric-grid"><div class="metric-card"><span>代码文件</span><strong>{{ program.files?.length || 0 }}<small>个模块</small></strong><p>按职责理解项目组成</p></div><div class="metric-card"><span>函数与方法</span><strong>{{ functions.length }}<small>个代码单元</small></strong><p>输入、过程与返回结果</p></div><div class="metric-card"><span>项目内调用</span><strong>{{ program.calls?.filter(c => c.resolved).length || 0 }}<small>条关系</small></strong><p>可追溯到具体源码位置</p></div><div class="metric-card"><span>审查发现</span><strong>{{ localFindings.length }}<small>项本地发现</small></strong><p>点击建议定位源码</p></div></div>
              <div class="overview-columns"><section class="card"><div class="card-heading"><div><span class="eyebrow">START HERE</span><h2>程序从哪里开始？</h2></div><button class="text-button" @click="selectView('calls')">查看调用图 →</button></div><div v-if="!program.entry_points?.length" class="empty-small">从文件顶层与公开函数开始阅读。</div><button v-for="(entry, index) in program.entry_points" :key="`${entry.path}:${entry.line}`" class="entry-item" @click="selectSymbol(byId.get(entry.symbol_id), entry.line, true)"><span class="step-number">{{ String(index + 1).padStart(2, '0') }}</span><span><strong>{{ entry.path }} <small>L{{ entry.line }}</small></strong><p>{{ entry.description }}</p></span><span>↗</span></button></section><section class="card"><div class="card-heading"><div><span class="eyebrow">A GOOD READING ORDER</span><h2>建议这样读</h2></div></div><div class="reading-step"><span>1</span><div><strong>先知道每个模块的用途</strong><p>把文件名和职责对应起来，建立项目地图。</p></div></div><div class="reading-step"><span>2</span><div><strong>再看函数如何交接</strong><p>沿箭头查看调用关系，对照输入和返回值。</p></div></div><div class="reading-step"><span>3</span><div><strong>最后核对变量和分支</strong><p>查看赋值位置、分支条件和数据流向。</p></div></div></section></div>
              <section class="card"><div class="card-heading"><div><span class="eyebrow">PROJECT MAP</span><h2>每个模块，负责哪件事？</h2></div><button class="text-button" @click="tab = 'symbols'">深入阅读 →</button></div><div class="module-grid"><button v-for="file in program.files" :key="file.path" class="module-card" @click="symbolFile = file.path; tab = 'symbols'; selectSymbol(symbols.find(s => s.path === file.path && s.kind === 'module'))"><span class="file-dot">py</span><strong>{{ file.path }}</strong><p>{{ file.purpose || '请结合模块内的函数、导入和顶层步骤理解用途。' }}</p><small>{{ file.line_count }} 行源码 <span>打开模块 →</span></small></button></div></section>
              <section v-if="localFindings.length" class="card"><div class="card-heading"><h2>阅读时需要留意的地方</h2><span class="badge amber">本地审查建议</span></div><FindingCard v-for="(finding, index) in localFindings" :key="index" :finding="finding" @locate="(path, start, end) => { tab = 'symbols'; locate(path, start, end) }"/></section>

            </div>

            <CallGraph v-if="tab === 'calls'" :program="program" :selected="selectedId" @select="focusCallSymbol" @locate="locate" />

            <template v-if="tab === 'symbols'">
              <div class="section-intro"><h2>把一个函数，拆开来读</h2><p>先看它要解决什么，再看接收什么、经过哪些步骤、最终交出什么。</p></div><div class="filter-row"><input v-model="symbolQuery" type="search" placeholder="搜索函数、名称或用途" aria-label="搜索模块与函数"><select v-memo="[program, symbolFile]" v-model="symbolFile" aria-label="筛选函数文件"><option value="">全部文件</option><option v-for="file in program.files" :key="file.path">{{ file.path }}</option></select></div>
              <div v-if="symbolPages > 1" class="button-row">
                <button class="button" aria-label="函数上一页" :disabled="symbolPage <= 1" @click="symbolPage--">上一页</button>
                <span class="badge">{{ symbolPage }} / {{ symbolPages }} 页 · {{ filteredSymbols.length }} 个代码单元</span>
                <button class="button" aria-label="函数下一页" :disabled="symbolPage >= symbolPages" @click="symbolPage++">下一页</button>
              </div>
              <div class="symbol-picker" :key="symbolPage"><button v-for="symbol in visibleSymbols" :key="symbol.id" :class="{ active: selectedId === symbol.id }" @click="selectSymbol(symbol)"><span class="symbol-kind">{{ symbol.kind === 'module' ? 'M' : symbol.kind === 'class' ? 'C' : 'ƒ' }}</span><span>{{ symbol.qualified_name || symbol.name }}<small>{{ symbol.path }} · L{{ symbol.start_line }}</small></span></button><p v-if="!filteredSymbols.length" class="empty-small">没有符合条件的代码单元。试试文件名或更短的关键词。</p></div>
              <section v-if="selectedSymbol" class="card symbol-details"><div class="card-heading"><div><span class="eyebrow">{{ kindName(selectedSymbol.kind) }} · {{ selectedSymbol.path }}</span><h2>{{ selectedSymbol.qualified_name || selectedSymbol.name }}</h2></div><button class="text-button" @click="locate(selectedSymbol.path, selectedSymbol.start_line, selectedSymbol.end_line)">L{{ selectedSymbol.start_line }}–{{ selectedSymbol.end_line }} ↗</button></div><p class="purpose-text">{{ selectedSymbol.purpose }}</p><pre class="signature">{{ selectedSymbol.signature }}</pre><blockquote v-if="selectedSymbol.docstring">{{ selectedSymbol.docstring }}</blockquote>
                <h3><span class="section-number">01</span> 接收什么输入</h3><div v-if="selectedSymbol.parameters?.length" class="table-scroll"><table><thead><tr><th>参数</th><th>类型 / 默认值</th><th>如何理解</th></tr></thead><tbody><tr v-for="parameter in selectedSymbol.parameters" :key="parameter.name"><td><code>{{ parameter.name }}</code></td><td>{{ parameter.annotation || '未注明类型' }}<small v-if="parameter.default != null">默认：{{ parameter.default }}</small></td><td>{{ parameter.description }}</td></tr></tbody></table></div><p v-else class="muted">没有显式形参。</p>
                <h3><span class="section-number">02</span> 内部怎样一步步处理</h3><ol class="step-timeline"><li v-for="(step, index) in selectedSymbol.steps" :key="index"><button class="line-link" @click="locate(selectedSymbol.path, step.line)">L{{ step.line }}</button><div><p>{{ step.text }}</p><span v-if="step.condition" class="condition">条件：{{ step.condition }}</span></div></li></ol><p v-if="!selectedSymbol.steps?.length" class="muted">没有可展开的处理步骤。</p>
                <h3><span class="section-number">03</span> 调用了谁，又由谁调用</h3><div class="calls-table"><div v-for="call in selectedCalls" :key="call.id"><span class="badge" :class="{ green: call.resolved }">{{ call.resolved ? '项目内' : '目标未确定' }}</span><button v-if="call.resolved" class="text-button" @click="selectSymbol(byId.get(call.target))">{{ call.callee }} →</button><code v-else>{{ call.callee }}</code><button class="line-link" @click="locate(call.path, call.line)">L{{ call.line }}</button><p>{{ call.description }}</p></div><p v-if="!selectedCalls.length" class="muted">当前代码单元没有发现直接函数调用。</p></div><div v-if="callers.length" class="caller-list"><span>调用它的地方：</span><button v-for="call in callers" :key="call.id" class="text-button" @click="selectSymbol(byId.get(call.source), call.line)">{{ nameOf(call.source) }} · L{{ call.line }}</button></div>
                <h3><span class="section-number">04</span> 最后返回什么</h3><div v-for="(item, index) in selectedSymbol.returns" :key="index" class="return-item"><button class="line-link" @click="locate(selectedSymbol.path, item.line)">L{{ item.line }}</button><div><code>{{ item.expression || 'None' }}</code><p>{{ item.description }}</p><span v-if="item.condition" class="condition">条件：{{ item.condition }}</span></div></div><p v-if="!selectedSymbol.returns?.length" class="muted">没有显式 return。</p>
                <button class="button" @click="variableScope = selectedSymbol.id; tab = 'variables'">继续看这个代码单元的变量变化 →</button>
              </section><div v-else class="card empty-large"><span>ƒ</span><h3>选择一个模块或函数</h3><p>它的用途、输入、处理步骤、调用关系和返回值会在这里展开。</p></div>
            </template>

            <template v-if="tab === 'variables'"><div class="section-intro"><h2>变量，是怎样一步步改变的？</h2><p>按源码位置查看变量赋值、读取和分支条件。</p></div><div class="filter-row"><input v-model="variableQuery" type="search" placeholder="搜索变量名或所属函数" aria-label="搜索变量"><select v-memo="[variableSymbols, variableScope]" v-model="variableScope" aria-label="筛选变量作用域"><option value="">全部作用域</option><option v-for="symbol in variableSymbols" :key="symbol.id" :value="symbol.id">{{ symbol.qualified_name || symbol.name }} · {{ symbol.path }}</option></select></div>
              <div v-if="variablePages > 1" class="button-row">
                <button class="button" aria-label="变量上一页" :disabled="variablePage <= 1" @click="variablePage--">上一页</button>
                <span class="badge">{{ variablePage }} / {{ variablePages }} 页 · {{ variables.length }} 个变量</span>
                <button class="button" aria-label="变量下一页" :disabled="variablePage >= variablePages" @click="variablePage++">下一页</button>
              </div>
              <section v-for="(variable, index) in visibleVariables" :key="`${variable.symbol.id}:${variable.name}:${index}`" class="card variable-card"><div class="card-heading"><div><span class="eyebrow">{{ variable.symbol.path }} · {{ variable.scope || variable.symbol.qualified_name }}</span><h2><span class="variable-mark">x</span>{{ variable.name }}</h2></div><button class="text-button" @click="selectSymbol(variable.symbol, null, true)">所在{{ kindName(variable.symbol.kind) }} ↗</button></div><ol class="variable-timeline"><li v-for="(event, eventIndex) in variable.events" :key="eventIndex"><span class="timeline-dot"></span><div class="event-heading"><span class="badge">{{ eventName(event.kind) }}</span><button class="line-link" @click="selectSymbol(variable.symbol, event.line)">L{{ event.line }}</button></div><code>{{ event.expression }}</code><p>{{ event.explanation }}</p><span v-if="event.condition" class="condition">只在此条件下：{{ event.condition }}</span></li></ol></section><p v-if="!variables.length" class="card empty-large">没有符合条件的变量记录。可以清空筛选，或选择包含赋值语句的函数。</p></template>

            <template v-if="tab === 'manual'">
              <div class="section-intro"><h2>按需要生成代码说明</h2><p>默认生成简要说明。需要深入时，可以指定文件或函数；详细长文按分卷保存。</p></div>
              <section class="card manual-controls">
                <div class="manual-options"><label>说明深度<select v-model="manualDetail" :disabled="busy" aria-label="说明深度"><option value="summary">简要说明（推荐）</option><option value="detailed">详细说明</option></select></label><label>文件范围<select v-memo="[program, manualScopePath, busy]" v-model="manualScopePath" :disabled="busy" aria-label="文件范围" @change="manualScopeSymbol = ''"><option value="">整个项目</option><option v-for="file in program.files" :key="file.path" :value="file.path">{{ file.path }}</option></select></label><label>函数范围<select v-memo="[functions, manualScopePath, manualScopeSymbol, busy]" v-model="manualScopeSymbol" :disabled="busy" aria-label="函数范围"><option value="">所选范围内全部</option><option v-for="symbol in functions.filter(item => !manualScopePath || item.path === manualScopePath)" :key="symbol.id" :value="symbol.id">{{ symbol.qualified_name || symbol.name }}</option></select></label></div>
                <label class="focus-label">本次重点关注什么？<input v-model="manualFocus" :disabled="busy" placeholder="例如：从 main 开始讲清订单总价如何计算，说明异常分支"></label>
                <details class="manual-advanced"><summary>模型与费用参数</summary><div class="manual-options"><label>模型<select v-model="model" :disabled="busy"><option v-for="item in models" :key="item.id" :value="item.id">{{ item.name }}</option></select></label><label>费用上限（元）<input v-model="maxCost" :disabled="busy" type="number" min="0.01" max="5" step="0.01"></label><label>上下文预算<input v-model="budget" :disabled="busy" type="number" min="2000" max="64000" step="1000"></label></div><button class="text-button" :disabled="preferenceBusy" @click="savePreferences">保存为常用参数</button></details>
                <div class="button-row"><button class="button primary" :disabled="busy" @click="generateManual(false)">生成本地说明 <small>免费</small></button><button class="button" :disabled="busy" @click="previewAi">DeepSeek 深入讲解 · 先预览</button><select v-if="manuals.length" :value="manual?.id" :disabled="busy" aria-label="切换已生成的说明书" @change="loadManual($event.target.value).catch(fail)"><option v-for="item in manuals" :key="item.id" :value="item.id">{{ item.mode === 'ai' || item.mode === 'deepseek' ? '模型说明' : '本地说明' }} · {{ displayDate(item.created_at || item.created) }}</option></select></div><p class="field-help">选择本地说明或 DeepSeek 讲解，生成后可阅读、定位源码和下载。</p>
              </section><ManualViewer v-if="manual" :manual="manual" :token="token" :export-busy="exportBusy || busy" @locate="locateManual" @retry-export="retryManualExport"/><div v-else class="card empty-large"><span>▤</span><h3>需要交接时，再生成说明书</h3><p>先选范围与深度，再生成本地说明。无需配置密钥。</p></div>
            </template>

            <KnowledgePanel v-if="tab === 'knowledge'" v-model:query="query" v-model:strategy="strategy"
              :results="searchResults" :groups="rewrite?.groups" :usage="rewrite?.usage" :selected="selectedUnits" :ready="Boolean(revision)" :busy="busy" :searching="searchBusy"
              @search="searchKnowledge" @rewrite="previewRewrite" @toggle="toggleUnit" @locate="locate" @use="useEvidence"/>

            <template v-if="tab === 'history'"><div class="section-intro"><h2>同一个项目，不同版本发生了什么？</h2><p>选择两个代码版本，查看新增、修改和删除的内容。</p></div><section class="card"><div class="compare-controls"><label>之前的版本<select v-model="baseRevision"><option value="">选择对比基准</option><option v-for="item in revisions.filter(r => (r.id || r.revision_id) !== revision.revision_id)" :key="item.id || item.revision_id" :value="item.id || item.revision_id">{{ displayDate(item.created_at || item.created) }} · {{ String(item.id || item.revision_id).slice(0, 8) }}</option></select></label><span>→</span><div><label>当前查看版本</label><strong>{{ String(revision.revision_id).slice(0, 8) }}</strong></div><button class="button primary" :disabled="!baseRevision || compareBusy" @click="compare">{{ compareBusy ? '对比中…' : '查看代码变化' }}</button></div><p v-if="revisions.length < 2" class="field-help">这个项目还只有一个版本。点击“导入新版本”并选择修改后的代码，就可以在这里比较。</p></section><div v-if="comparison" class="results-heading">{{ comparison.files?.length || 0 }} 个文件记录</div><section v-for="file in comparison?.files || []" :key="file.path" class="card diff-card"><div class="card-heading"><h3>{{ file.path }}</h3><span class="badge" :class="{ green: ['added', '新增'].includes(file.status), amber: ['modified', '修改'].includes(file.status) }">{{ ({ added: '新增', deleted: '删除', removed: '删除', modified: '修改', unchanged: '未变化' })[file.status] || file.status }}</span></div><pre class="diff-code"><span v-for="(line, index) in (file.diff || '').split('\n')" :key="index" :class="{ addition: line.startsWith('+'), deletion: line.startsWith('-'), hunk: line.startsWith('@@') }">{{ line || ' ' }}
</span></pre></section><div v-if="comparison && !comparison.files?.length" class="card empty-large">这两个版本没有文件差异。</div></template>
          </div>
          <aside v-if="codeFirst" v-show="rightPaneOpen && editorSide === 'chat'" id="project-chat" class="chat-dock" aria-label="AI 对话栏">
            <CodeChatPanel v-bind="chatProps" @update:model="selectedChatModel = $event" @collapse="toggleRightPane" @configure="configureKey(chatProvider, '')"/>
          </aside>
          <div v-if="rightPaneOpen && viewportWidth > (codeFirst ? 880 : 1050)" class="pane-resizer detail-resizer" role="separator" tabindex="0" aria-label="调整右侧面板宽度" aria-orientation="vertical" :aria-valuenow="Math.min(detailsWidth, detailsMaximum)" :aria-valuemin="300" :aria-valuemax="detailsMaximum" @pointerdown="beginResize($event, 'details')" @pointermove="moveResize" @pointerup="endResize" @lostpointercapture="endResize" @keydown.left.prevent="resizePanel('details', 20)" @keydown.right.prevent="resizePanel('details', -20)"></div>
          <aside v-if="hasSourcePanel" v-show="codeFirst || rightPaneOpen" id="reference-source" class="source-panel" :class="{ 'editor-panel': codeFirst }" aria-label="源码编辑区">
            <div class="source-panel-top"><strong>{{ tab === 'manual' ? '说明书对应源码' : '源代码' }}</strong><button v-if="!codeFirst" class="icon-button pane-heading-toggle" aria-label="收起参考源码" title="收起参考源码" aria-expanded="true" aria-controls="reference-source" @click="toggleRightPane"><WorkbenchIcon name="panel" class="right-pane-icon"/></button><span v-else class="editor-readonly">{{ editableRevision ? (currentDirty ? '未保存 ●' : '已保存') : '历史快照 · 只读' }}</span></div>
            <div class="editor-tabs" aria-label="已打开的文件">
                <div class="editor-tab-list"><div v-for="path in openedFiles" :key="path" class="editor-tab" :class="{ active: sourcePath === path }"><button :title="path" :aria-pressed="sourcePath === path" @click="openSourceFile(path)"><span class="editor-file-icon">py</span>{{ path.split('/').at(-1) }}<span v-if="editableRevision && isDirty(editorDrafts[draftKey(revision?.project_id, path)])" class="dirty-dot" aria-label="未保存">●</span></button><button class="editor-tab-close" :disabled="busy || editorSaving" :aria-label="`关闭文件标签 ${path}`" @click="closeSourceFile(path)">×</button></div></div>
                <button type="button" class="editor-add-file" aria-label="新建或添加文件" aria-haspopup="dialog" popovertarget="project-file-menu" :title="editableRevision ? '新建或添加文件' : '打开最新版本可添加文件'" :disabled="!canManageFiles" @click="projectFileMenu?.prepare($event.currentTarget)">＋</button>
                <span v-if="!openedFiles.length" class="editor-empty-tab">{{ sourceRevision?.sources?.length ? '从资源管理器打开文件' : '项目中还没有文件' }}</span>
              </div>
            <p v-if="tab === 'manual' && manual" class="source-version">报告版本 {{ String(manual.revision_id || '未知').slice(0, 8) }}<span v-if="manual.revision_id !== revision.revision_id"> · 与当前项目版本不同</span></p>
            <label class="source-file-picker" v-memo="[sourceRevision, sourcePath]"><span class="sr-only">选择源码文件</span><select :value="sourcePath" aria-label="选择源码文件" @change="openSourceFile($event.target.value)"><option value="" disabled>选择源码文件</option><option v-for="source in sourceRevision?.sources || []" :key="source.path" :value="source.path">{{ source.path }}</option></select></label>
            <div v-if="editableRevision" class="editable-source">
              <div class="editor-toolbar"><span class="editor-save-target">{{ currentDraft?.save_target === 'file' ? '本机文件' : '工作台代码' }}</span><button class="button primary" :disabled="!currentDirty || busy || revisionLoading || editorSaving || editorLoading" title="保存（Ctrl+S）" @click="saveCurrentEditor">{{ editorSaving ? '保存中…' : '保存' }}</button><button class="button intent-insert" :disabled="intentBusy || !currentDraft" title="写需求（Ctrl+Alt+I）" @click="openIntent()">写需求</button><button class="button generation-entry" :disabled="!hasProjectFiles || busy || revisionLoading || editorLoading || editorFormatting || editorSaving" title="扫描整个项目中的 ## 需求块和所有未保存草稿，无需选中文字" @click="openGeneration">生成需求块</button><button class="button generate-run" :disabled="!hasProjectFiles || intentBusy" title="预览需求与费用，确认生成和应用后再设置运行" @click="openGeneration(true)">生成并运行</button><button class="button" :disabled="!hasProjectFiles || busy || revisionLoading || editorLoading || editorFormatting || editorSaving" @click="openExecution">编译 / 运行</button><button class="button" :disabled="!currentDraft || busy || revisionLoading || editorLoading || editorFormatting || editorSaving" @click="formatEditor(false)">格式化</button><details class="editor-more"><summary>更多</summary><div><button @click="editorRef?.find()">查找 / 替换</button><button :disabled="!currentDraft" @click="downloadEditor(false)">下载 .py</button><button :disabled="!currentDirty || busy || revisionLoading || editorSaving" @click="pendingEditorAction = { kind: 'close', key: editorKey, path: sourcePath }">放弃修改…</button></div></details></div>
              <div v-if="activeDiagnostic" class="diagnostic-strip">
                <span>自动审查 · {{ generationDiagnostics.length }}</span>
                <select aria-label="选择生成诊断" :value="generationDiagnostics.indexOf(activeDiagnostic)" :title="activeDiagnostic.message" :disabled="intentBusy" @change="locateDiagnostic(generationDiagnostics[Number($event.target.value)])">
                  <option v-for="(item, index) in generationDiagnostics" :key="index" :value="index">{{ item.path }}:{{ item.line }} · {{ item.tool }} {{ item.code }} · {{ item.message }}</option>
                </select>
                <button class="text-button diagnostic-locate" :disabled="intentBusy" @click="locateDiagnostic(activeDiagnostic)">定位</button>
                <button class="text-button diagnostic-repair" :disabled="intentBusy || activeDiagnostic.path !== sourcePath || !fileDiagnostics" @click="draftDiagnosticRepair">写修复需求</button>
              </div>
              <div class="editor-document"><CodeEditor ref="editorRef" :diagnostics="fileDiagnostics" @line-click="selectDiagnosticLine" :model-value="currentDraft?.content || ''" :file-key="currentDraft?.historyKey || 'editor:loading'" :read-only="busy || revisionLoading || editorSaving || editorFormatting || editorLoading || !currentDraft" :line="currentDirty ? 0 : sourceLine" :end-line="currentDirty ? 0 : sourceEnd" @update:model-value="updateEditor" @save="saveCurrentEditor" @cursor="editorCursor = $event"/><div v-if="editorLoading" class="editor-loading">正在打开源码…</div><div v-else-if="!selectedSource" class="editor-loading empty-project-editor"><template v-if="!revision.sources.length"><h3>这个项目还没有文件</h3><p>添加一个 Python 文件，就可以开始编写、生成和运行代码。</p><button type="button" class="button primary" :disabled="!canManageFiles" popovertarget="project-file-menu" @click="projectFileMenu?.prepare($event.currentTarget)">新建或添加第一个文件</button><button class="button first-intent" :disabled="!canManageFiles" @click="openIntent('first')">用中文创建程序</button></template><span v-else>从资源管理器打开一个文件</span></div></div>
              <div class="editor-status"><span>{{ currentDirty ? '未保存 · 审查时会先保存' : 'Python' }}</span><span>行 {{ editorCursor.line }}，列 {{ editorCursor.column }}</span></div>
            </div>
            <template v-else><button v-if="activeProject?.latest_revision_id !== revision?.revision_id" class="text-button latest-editor-link" @click="openRevision(activeProject.latest_revision_id)">打开最新版本编辑 →</button><SourceView :source="selectedSource" :line="sourceLine" :end-line="sourceEnd" :editor="codeFirst" @line-click="line => { sourceLine = line; sourceEnd = line }"/></template>
          </aside>
        </div>
      </template>
      <section v-if="connected" v-show="!focusMode" class="output-panel" :class="{ open: bottomOpen }" aria-label="底部面板">
        <div class="output-tabs"><button :class="{ active: explorerMode === 'problems' && showExplorer }" @click="showProblems">问题 <span>{{ workspaceFindings.length }}</span></button><button :class="{ active: bottomOpen && bottomTab === 'jobs' }" :aria-expanded="bottomOpen && bottomTab === 'jobs'" @click="toggleBottom('jobs')">任务记录 <span>{{ recentJobs.length }}</span></button><button :class="{ active: bottomOpen && bottomTab === 'journal' }" :aria-expanded="bottomOpen && bottomTab === 'journal'" @click="toggleBottom('journal')">审查日记</button><button :class="{ active: bottomOpen && bottomTab === 'output' }" :aria-expanded="bottomOpen && bottomTab === 'output'" @click="toggleBottom('output')">读取记录 <span v-if="importLimitations.length">{{ importLimitations.length }}</span></button><button class="output-toggle" :aria-label="bottomOpen ? '收起底部面板' : '展开底部面板'" @click="bottomOpen = !bottomOpen">{{ bottomOpen ? '⌄' : '⌃' }}</button></div>
        <div v-if="bottomOpen" class="output-body" :class="{ 'journal-output': bottomTab === 'journal' }"><JobHistory v-if="bottomTab === 'jobs'" embedded :jobs="recentJobs" :busy="jobsBusy" :working="busy" :error="jobsError" @refresh="refreshJobs" @open="record => openJobResult(record).catch(fail)" @track="trackJob" @cancel="cancelJob" @recover="recoverJob"/><ReviewJournal v-else-if="bottomTab === 'journal'" :project-id="revision?.project_id" :refresh-key="journalRefresh" :busy="busy || editorSaving || findingBusy || journalOpening" :api="api" @open="openJournalEvent"/><div v-else class="read-output"><p v-if="revision?.source_path">来源：{{ revision.source_path }}</p><p>已读取 {{ program.files?.length || 0 }} 个 Python 文件。</p><p v-for="(item, index) in importLimitations" :key="index">{{ item }}</p><p v-if="!importLimitations.length">读取完成。</p></div></div>
      </section>
    </main>
    <footer class="workbench-status"><span class="status-connection"><span class="status-dot" :class="{ ready: connected }"></span>{{ connected ? '本地已连接' : '未连接' }}</span><button @click="showProblems">✓ {{ workspaceFindings.length }} 条问题</button><span v-if="busy" class="status-job">{{ job?.message || '处理中' }} {{ job ? `${jobPercent}%` : '' }}</span><span class="status-spacer"></span><span v-if="page === 'scratch' || sourcePath" class="status-path" :title="page === 'scratch' ? scratch.path : sourcePath">{{ page === 'scratch' ? scratch.path : currentFileName }}</span><span v-if="page === 'scratch' || sourceLine">行 {{ page === 'scratch' ? editorCursor.line : sourceLine }}<template v-if="page !== 'scratch' && sourceEnd > sourceLine">–{{ sourceEnd }}</template></span><span>Python</span><span>v{{ bootstrap.version || '0.5.13' }}</span></footer>
    <PixelFishing v-if="connected" v-show="!focusMode && !importOpen && !preview && !confirmDelete && !pendingEditorAction && !generationOpen && !runOpen && !intentTarget && !memoryOpen && !acceptanceOpen && !labOpen" :api="api" />
    <LabPanel v-if="labOpen && revision" :context="executionContext" :api="api" :run-job="runJob" :job-error="error" :busy="busy || editorSaving" @close="labOpen = false" @locate="locateLabResult"/>
    <AcceptancePanel v-if="acceptanceOpen && revision" :context="executionContext" :api="api" :run-job="runJob" :job-error="error" :busy="busy || editorSaving" @close="acceptanceOpen = false" @repair="writeRepair"/>
    <ProjectMemory v-if="memoryOpen && revision" :revision-id="revision.revision_id" :api="api" :read-only="!latestRevision"
      :target-path="editableRevision && !intentBusy && currentDraft?.revision_id === revision.revision_id ? sourcePath : ''"
      @continue="continueRequirement" @close="memoryOpen = false" @saved="notice = '项目记忆已更新。'"/>

    <IntentDialog v-if="intentTarget" :target="intentTarget" :busy="intentBusy" :error="intentError" @submit="submitIntent" @close="intentTarget = null"/>
    <GenerationPanel v-if="generationOpen" :continue-to-run="continueToRun" :local-folder="Boolean(revision?.source_path)" @continue-to-run="continueToRun = true" :context="generationContext" :model="reviewModel" :models="reviewModels" :initial-mode="generationMode" :configured-key="configuredKey" :api="api" :run-job="runJob" :busy="busy || editorSaving || editorFormatting" :job-error="error" @close="closeGeneration" @configure="configureGeneration" @applied="generationApplied" @demo-created="generationDemoCreated" @locate="item => { openSourceFile(item.path); sourceLine = item.line; sourceEnd = item.endLine }"/>
    <RunPanel v-if="runOpen" :context="executionContext" :api="api" :busy="busy || editorSaving || editorFormatting" @close="runOpen = false; runSettings = null" @generate="openGeneration(true, $event)" @repair="writeRepair" @locate="item => { openSourceFile(item.path); sourceLine = item.line; sourceEnd = item.line }"/>

    <ProjectFileMenu v-if="revision" :key="revision.revision_id" ref="projectFileMenu" :sources="revision.sources" :create-file="createProjectFile" :attach-files="attachProjectFiles" :busy="busy" :error="error"/>
    <dialog v-if="pendingFileDelete" ref="fileDeleteDialog" class="modal small-modal file-delete-dialog" aria-labelledby="file-delete-title" @cancel.prevent="dismissFileDeletion" @keydown.esc.stop.prevent="dismissFileDeletion">
      <h2 id="file-delete-title">删除 {{ pendingFileDelete.path }}？</h2>
      <p>{{ revision?.source_path ? '本机文件将移到回收站。' : '文件将从项目的当前版本移除。' }}历史版本仍可查看。</p>
      <p v-if="isDirty(editorDrafts[draftKey(revision?.project_id, pendingFileDelete.path)])">这个文件有未保存的修改，删除时会一并放弃。</p>
      <div class="modal-footer"><button type="button" class="button" autofocus @click="dismissFileDeletion">取消</button><button type="button" class="button danger" @click="deleteProjectFile">删除文件</button></div>
    </dialog>
    <NewProjectDialog v-if="newProjectOpen" :busy="busy" :error="newProjectError" @create="createBlankProject" @cancel="!busy && (newProjectOpen = false)" />
    <div v-if="pendingEditorAction" class="modal-backdrop" @click.self="!editorSaving && (pendingEditorAction = null)"><section class="modal small-modal" role="dialog" aria-modal="true" aria-labelledby="editor-confirm-title"><h2 id="editor-confirm-title">{{ pendingEditorAction.kind === 'replace' ? '替换当前代码草稿？' : '保存文件修改？' }}</h2><p>{{ pendingEditorAction.kind === 'replace' ? '打开的文件将替换新建页里的内容。' : `${pendingEditorAction.path} 有未保存的修改。` }}</p><div class="modal-footer"><button class="button" :disabled="editorSaving" @click="pendingEditorAction = null">继续编辑</button><button class="button" :disabled="editorSaving" @click="resolveEditorAction(false)">{{ pendingEditorAction.kind === 'replace' ? '替换草稿' : '放弃修改' }}</button><button v-if="pendingEditorAction.kind === 'close'" class="button primary" :disabled="busy || editorSaving" @click="resolveEditorAction(true)">保存并关闭</button></div></section></div>

    <div v-if="importOpen" class="modal-backdrop" @click.self="!busy && (importOpen = false)"><section class="modal import-modal" role="dialog" aria-modal="true" aria-labelledby="import-title"><div class="modal-header"><div><span class="eyebrow">START WITH YOUR CODE</span><h2 id="import-title">导入 Python 项目</h2></div><button class="icon-button" aria-label="关闭导入窗口" :disabled="busy" @click="importOpen = false">×</button></div>
        <template v-if="boundImportFolder">
          <p>此项目已绑定本机目录，只能重新扫描原目录来导入新版本。上传、粘贴或导入 Git 变更请另建项目。</p>
          <label>已绑定目录<input :value="boundImportFolder" readonly></label>
        </template>
        <template v-else>
          <p>{{ importProjectId ? '为当前项目添加新版本。' : '创建项目并保存代码快照。' }}</p><label>项目名称<input v-model="projectName" placeholder="为这个项目取一个名字"></label>
          <div class="segmented"><button :class="{ active: importMode === 'upload' }" @click="importMode = 'upload'">选择文件 / 文件夹</button><button :class="{ active: importMode === 'folder' }" @click="importMode = 'folder'">本机目录路径</button><button :class="{ active: importMode === 'paste' }" @click="importMode = 'paste'">粘贴源码</button><button :class="{ active: importMode === 'git' }" @click="importMode = 'git'">Git 变更</button></div>
          <template v-if="importMode === 'upload'"><div class="upload-zone"><span>↥</span><strong>选择需要读懂的 Python 代码</strong><p>支持多个 .py 文件，或选择整个项目文件夹</p><div class="button-row"><label class="button primary file-input">选择文件<input type="file" accept=".py" multiple @change="readFiles"></label><label class="button file-input">选择文件夹<input type="file" webkitdirectory multiple @change="readFiles"></label></div></div><p v-if="uploading" class="field-help">正在检查文件与编码…</p><p v-if="uploadSummary" class="field-help">{{ uploadSummary }}</p><div v-if="uploadFiles.length" class="upload-list"><strong>已选择 {{ uploadFiles.length }} 个 Python 文件</strong><p v-for="file in uploadFiles.slice(0, 20)" :key="file.path">{{ file.path }}</p><small v-if="uploadFiles.length > 20">以及另外 {{ uploadFiles.length - 20 }} 个文件</small></div></template>
          <template v-if="importMode === 'folder'"><label>本机目录的完整路径<input v-model="folderPath" placeholder="例如 D:\我的项目\订单计算"></label><p class="field-help">填写项目目录，自动读取其中的 Python 文件。</p><p v-if="importProjectId" class="field-help">导入后，当前项目将绑定此目录。今后编辑保存会写回本机文件，只能通过重新扫描原目录更新版本。</p></template>
          <template v-if="importMode === 'git'"><label>本地 Git 仓库目录<input v-model="gitImport.repo_path" placeholder="例如 D:\项目\订单服务"></label><div class="production-form"><label>基准分支或提交<input v-model="gitImport.base_ref" placeholder="main"></label><label>目标分支或提交<input v-model="gitImport.head_ref" placeholder="HEAD"></label></div><p class="field-help">导入已提交的 Python 代码，展示双侧差异和工作区状态。</p></template>
          <template v-if="importMode === 'paste'"><label>文件名<input v-model="pastedPath" placeholder="main.py"></label><label>Python 源码<textarea v-model="pastedCode" class="code-textarea" rows="12" placeholder="在这里粘贴需要分析的 Python 代码" spellcheck="false"></textarea></label></template>
        </template>
        <p v-if="error" class="notice error" role="alert">{{ error }}</p>
        <div class="modal-footer">
          <button v-if="boundImportFolder" class="button" :disabled="busy" @click="openImport(false)">另建项目</button>
          <small v-else>支持 Python 文件与项目目录</small>
          <button class="button primary" :disabled="busy || uploading" @click="submitImport">{{ busy ? '正在导入…' : boundImportFolder ? '重新扫描原目录' : '导入并建立阅读地图 →' }}</button>
        </div>
      </section>
    </div>

    <div v-if="preview" class="modal-backdrop" @click.self="preview = null"><section class="modal preview-modal" role="dialog" aria-modal="true" aria-labelledby="preview-title"><div class="modal-header"><div><span class="eyebrow">REVIEW BEFORE SENDING</span><h2 id="preview-title">{{ previewKind === 'rewrite' ? '确认发送检索问题' : '确认本次发送范围' }}</h2></div><button class="icon-button" aria-label="关闭发送预览" @click="preview = null">×</button></div><p v-if="previewKind === 'rewrite'">本次仅发送下方的问题文本，请 DeepSeek 补充英文检索词，单独记录费用。</p><p v-else>确认后，下面的代码上下文会发送到 {{ previewProviderName }}，用于{{ previewKind === 'review' ? '按所选方向核查错误、冗余与优化建议' : '生成中文代码说明' }}。</p><p class="preview-model">{{ previewProviderName }} · {{ preview.model || previewPayload?.model || model }}</p><div class="preview-metrics"><div><span>本次费用估算</span><strong>¥{{ preview.estimated_cost_cny ?? '未知' }}</strong></div><div><span>预计 token</span><strong>{{ typeof preview.estimated_tokens === 'object' ? JSON.stringify(preview.estimated_tokens) : preview.estimated_tokens ?? '未知' }}</strong></div><div><span>费用上限</span><strong>¥{{ previewKind === 'review' ? previewPayload?.max_cost_cny : maxCost }}</strong></div></div><p class="field-help">{{ preview.pricing_note || '预估费用；完成后记录实际用量。' }}</p><h3 v-if="previewKind !== 'rewrite'">涉及文件</h3><div class="preview-files"><span v-for="(file, index) in preview.files || []" :key="index">{{ typeof file === 'string' ? file : file.path || file.name }}</span></div><ul v-if="previewPayload?.evidence_selection && previewKind !== 'rewrite'"><li v-for="item in preview.evidence" :key="item.id">{{ item.path }} L{{ item.start_line }}–{{ item.end_line }} · {{ item.reason }}</li></ul><details open><summary>{{ previewKind === 'rewrite' ? '实际发送的问题' : '查看实际发送的代码上下文' }}</summary><pre class="preview-context">{{ typeof preview.context === 'string' ? preview.context : JSON.stringify(preview.context, null, 2) }}</pre></details><ul v-if="preview.limitations?.length" class="preview-limits"><li v-for="(limit, index) in preview.limitations" :key="index">{{ limit }}</li></ul><div class="modal-footer"><button class="button" @click="preview = null">返回调整</button><button class="button primary" :disabled="busy" @click="confirmPreview">确认范围并发送给 {{ previewProviderName }}</button></div></section></div>

    <div v-if="confirmDelete" class="modal-backdrop" @click.self="confirmDelete = null"><section class="modal small-modal" role="dialog" aria-modal="true" aria-labelledby="delete-title"><h2 id="delete-title">删除“{{ confirmDelete.name }}”？</h2><p>会删除本地知识库中这个项目的版本、代码快照和说明书。原始项目目录里的文件不会修改。</p><div class="modal-footer"><button class="button" @click="confirmDelete = null">保留项目</button><button class="button danger" @click="removeProject">删除本地记录</button></div></section></div>
  </div>
</template>

<style scoped>
.project-heading { flex-wrap: wrap; }
.project-heading .project-context { flex-shrink: 0; }
.editor-toolbar { flex-wrap: wrap; }
.editor-toolbar .generate-run { color: #325935; background: #edf5e7; border-color: #cedfc5; }
.first-intent { margin-top: 8px; }
.diagnostic-strip { flex: none; display: flex; gap: 8px; align-items: center; padding: 5px 12px; background: #fbf8ef; border-bottom: 1px solid #ede7d7; color: #846536; white-space: nowrap; font-size: 12px; }
.diagnostic-strip select { flex: 1; min-width: 0; min-height: 26px; font-size: 12px; color: inherit; border: 1px solid #ece4d1; border-radius: 5px; text-overflow: ellipsis; }
.diagnostic-strip .text-button { flex: none; font-size: 12px; }
</style>
