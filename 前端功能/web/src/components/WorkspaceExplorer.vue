<script setup>
import { computed, nextTick, ref, watch } from 'vue'
import { buildExplorerTree, explorerRows, explorerFindings, sourceAncestors, fileWindow, fileRowHeight } from '../explorer-utils.js'

const props = defineProps({
  sources: { type: Array, default: () => [] },
  findings: { type: Array, default: () => [] },
  currentPath: { type: String, default: '' },
  selectedIndex: { type: Number, default: 0 },
  mode: { type: String, default: 'files' },
  fileActionsDisabled: Boolean,
})
const emit = defineEmits(['open', 'locate', 'update:mode', 'file-menu', 'delete-file'])
const fileQuery = ref(''), problemQuery = ref(''), expanded = ref(new Set())
const tree = computed(() => buildExplorerTree(props.sources))
const rows = computed(() => explorerRows(tree.value, expanded.value, fileQuery.value))
const fileList = ref(null), scrollTop = ref(0), height = ref(700)
const visible = computed(() => fileWindow(rows.value, scrollTop.value, height.value))
const problems = computed(() => explorerFindings(props.findings, problemQuery.value))
const search = computed({ get: () => props.mode === 'files' ? fileQuery.value : problemQuery.value,
  set: value => { if (props.mode === 'files') fileQuery.value = value; else problemQuery.value = value } })
const severityNames = { critical: '严重', high: '高', medium: '中', low: '低', info: '提示' }
const counts = computed(() => {
  const result = new Map()
  for (const finding of props.findings) result.set(finding.path, (result.get(finding.path) || 0) + 1)
  return result
})

function scrollToRow(index) {
  const list = fileList.value
  if (!list || index < 0) return
  const top = index * fileRowHeight
  if (top < list.scrollTop) list.scrollTop = top
  else if (top + fileRowHeight > list.scrollTop + height.value) list.scrollTop = top + fileRowHeight - height.value
  scrollTop.value = list.scrollTop
}

function revealCurrent() {
  if (fileList.value && props.currentPath) {
    scrollToRow(rows.value.findIndex(row => !row.directory && row.path === props.currentPath))
  }
}

watch(fileList, (list, _, cleanup) => {
  if (!list) return
  height.value = list.clientHeight || 700
  scrollTop.value = list.scrollTop
  revealCurrent()
  const observer = new ResizeObserver(() => { height.value = list.clientHeight || 700 })
  observer.observe(list)
  cleanup(() => observer.disconnect())
}, { flush: 'post' })

watch(() => props.sources, () => { expanded.value = new Set(sourceAncestors(props.currentPath)) })
watch(() => props.currentPath, path => {
  const ancestors = sourceAncestors(path)
  if (ancestors.some(item => !expanded.value.has(item))) expanded.value = new Set([...expanded.value, ...ancestors])
}, { immediate: true })
watch([fileQuery, () => props.sources], () => {
  scrollTop.value = 0
  if (fileList.value) fileList.value.scrollTop = 0
  if (!fileQuery.value.trim()) revealCurrent()
}, { flush: 'post' })
watch(() => props.currentPath, revealCurrent, { flush: 'post' })

async function navigate(event, index) {
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return
  const last = rows.value.length - 1
  const target = { ArrowUp: Math.max(0, index - 1), ArrowDown: Math.min(last, index + 1), Home: 0, End: last }[event.key]
  if (typeof target !== 'number') return
  event.preventDefault()
  scrollToRow(target)
  await nextTick()
  fileList.value?.querySelector(`[data-row="${target}"]`)?.focus({ preventScroll: true })
}

function activate(row) {
  if (!row.directory) { emit('open', row.path); return }
  const next = new Set(expanded.value)
  if (next.has(row.path)) next.delete(row.path)
  else next.add(row.path)
  expanded.value = next
}
</script>

<template>
  <section class="workspace-explorer" aria-label="资源管理器">
    <div class="explorer-switch" aria-label="资源视图">
      <button type="button" :aria-pressed="mode === 'files'" @click="emit('update:mode', 'files')">文件 <span>{{ sources.length }}</span></button>
      <button type="button" :aria-pressed="mode === 'problems'" @click="emit('update:mode', 'problems')">问题 <span>{{ findings.length }}</span></button>
      <button v-if="mode === 'files'" type="button" class="explorer-add" :disabled="fileActionsDisabled" aria-label="项目文件操作" title="新建或添加文件" popovertarget="project-file-menu" aria-haspopup="dialog" @click="emit('file-menu', $event.currentTarget)">＋</button>
    </div>
    <div class="explorer-search">
      <input v-model="search" type="search" :placeholder="mode === 'files' ? '查找文件…' : '查找问题…'" :aria-label="mode === 'files' ? '搜索项目文件' : '搜索项目问题'">
      <button v-if="mode === 'files'" type="button" class="collapse-folders" :disabled="Boolean(fileQuery.trim())" aria-label="折叠所有目录" title="折叠所有目录" @click="expanded = new Set()"><svg viewBox="0 0 20 20" aria-hidden="true"><path d="M6 4V3h11v11h-1M3 6h11v11H3zM6 11.5h5"/></svg></button>
    </div>
    <div v-if="mode === 'files'" ref="fileList" class="explorer-scroll file-list" aria-label="项目文件列表"
      :style="{ '--row-height': fileRowHeight + 'px' }" @scroll.passive="scrollTop = $event.target.scrollTop">
      <div v-if="visible.before" :style="{ height: visible.before + 'px' }" aria-hidden="true"></div>
      <div v-for="(row, offset) in visible.rows" :key="`${row.directory ? 'dir' : 'file'}:${row.path}`" class="tree-line" :class="{ active: !row.directory && row.path === currentPath }">
        <button type="button" class="explorer-row" :data-row="visible.start + offset" @keydown="navigate($event, visible.start + offset)"
          :class="{ directory: row.directory, active: !row.directory && row.path === currentPath }" :style="{ paddingLeft: `${10 + row.depth * 14}px` }" :aria-expanded="row.directory ? row.open : undefined" :aria-current="!row.directory && row.path === currentPath ? 'true' : undefined" :title="row.path" @click="activate(row)">
        <span class="tree-chevron" :class="{ open: row.open }" aria-hidden="true"><svg v-if="row.directory" viewBox="0 0 12 12"><path d="m4.5 2.5 3.5 3.5-3.5 3.5"/></svg></span>
        <span class="tree-file-icon" :class="{ folder: row.directory }" aria-hidden="true"><svg v-if="row.directory" viewBox="0 0 20 20"><path d="M2.5 5.5h5l2 2h8v9h-15zM2.5 7.5v-3h5l2 2h8v1"/></svg><svg v-else viewBox="0 0 20 20"><path d="M5 2.5h6l4 4v11H5zM11 2.5v4h4M8 10h4M8 13h4"/></svg></span>
        <span class="tree-name">{{ row.name }}</span>
        <span v-if="!row.directory && counts.get(row.path)" class="tree-count" :aria-label="`${counts.get(row.path)} 条审查问题`">{{ counts.get(row.path) }}</span>
        </button>
        <button v-if="!row.directory && !fileActionsDisabled" type="button" class="tree-delete" :aria-label="`删除 ${row.path}`" :title="`删除 ${row.path}`" @click="emit('delete-file', row.path)">
          <svg viewBox="0 0 20 20" aria-hidden="true"><path d="M3.5 5.5h13M7.5 5.5v-2h5v2M5.5 5.5l.7 11h7.6l.7-11M8.5 8.5v5M11.5 8.5v5"/></svg>
        </button>
      </div>
      <div v-if="visible.after" :style="{ height: visible.after + 'px' }" aria-hidden="true"></div>
      <p v-if="!rows.length" class="explorer-empty">{{ fileQuery ? '没有匹配的文件' : '项目中还没有文件' }}</p>
    </div>
    <div v-else class="explorer-scroll" aria-label="项目问题列表">
      <button v-for="{ finding, index } in problems" :key="index" type="button" class="explorer-problem" :class="{ active: index === selectedIndex }" :aria-pressed="index === selectedIndex" :title="`${finding.path}:${finding.start_line} · ${finding.title}`" @click="emit('locate', finding, index)">
        <span class="problem-title"><span class="problem-level" :class="finding.severity">{{ severityNames[finding.severity] || '提示' }}</span><span>{{ finding.title }}</span></span>
        <span class="problem-path">{{ finding.path }}:{{ finding.start_line }}</span>
      </button>
      <p v-if="!problems.length" class="explorer-empty">{{ problemQuery ? '没有匹配的问题' : '本轮没有审查问题' }}</p>
    </div>
    <div class="explorer-summary">{{ mode === 'files' ? `${sources.length} 个文件` : `${problems.length} 条问题` }}<span v-if="search.trim()"> · 已筛选</span></div>
  </section>
</template>

<style scoped>
.workspace-explorer { display: flex; flex-direction: column; flex: 1; min-height: 0; min-width: 0; background: var(--soft, #f6f6f3); color: var(--ink, #292a2d); font-size: 13px; }
.explorer-switch { display: flex; gap: 4px; flex-shrink: 0; padding: 8px 10px 3px; }
.explorer-switch button { padding: 6px 11px; font-size: 13px; border-radius: 7px; color: var(--muted, #777870); transition: background .15s, color .15s; }
.explorer-switch button:hover { background: #eeefea; color: var(--ink, #292a2d); }
.explorer-switch button[aria-pressed=true] { color: var(--ink, #292a2d); background: #e5e7e1; }
.explorer-switch button span { font-size: 11px; margin-left: 5px; color: var(--muted, #777870); }
.explorer-switch .explorer-add { margin-left: auto; font-size: 16px; padding: 2px 7px; }
.explorer-search { display: flex; padding: 8px 10px 12px; gap: 6px; flex-shrink: 0; }
.explorer-search input { font-size: 12px; padding: 7px 9px; border: 1px solid var(--line, #e7e7e2); border-radius: 8px; flex: 1; width: 100%; background: #fcfcfa; color: var(--ink, #292a2d); }
.explorer-search input::placeholder { color: var(--muted, #777870); }
.explorer-search input:focus { border-color: #91aaa0; box-shadow: 0 0 0 2px #356a6212; }
.collapse-folders { display: grid; place-items: center; width: 28px; padding: 0; border-radius: 7px; flex-shrink: 0; color: var(--muted, #777870); }
.collapse-folders:hover:not(:disabled) { background: #e9ebe4; color: var(--ink, #292a2d); }
.collapse-folders svg { width: 17px; height: 17px; }
.workspace-explorer svg { fill: none; stroke: currentColor; stroke-width: 1.3; stroke-linecap: round; stroke-linejoin: round; }
.workspace-explorer button:focus-visible { outline: 2px solid var(--blue, #356a62); outline-offset: -2px; }
.explorer-scroll { flex: 1; min-height: 0; overflow: auto; padding: 1px 8px 10px; }
.file-list { overflow-anchor: none; }
.tree-line { display: flex; align-items: center; border-radius: 7px; height: calc(var(--row-height) - 2px); margin-bottom: 2px; }
.explorer-row { display: flex; flex: 1; min-width: 0; align-items: center; gap: 6px; padding: 6px 9px; min-height: 33px; border-radius: 7px; text-align: left; font-size: 13px; line-height: 1.5; }
.tree-line:hover, .tree-line:focus-within, .explorer-problem:hover { background: #eeefea; }
.tree-line.active, .explorer-problem.active { background: #e6e9e1; color: var(--ink, #292a2d); }
.tree-delete { display: grid; place-items: center; flex: none; margin-right: 3px; padding: 4px; border-radius: 5px; color: #71766d; opacity: 0; }
.tree-delete svg { width: 15px; height: 15px; }
.tree-line:hover .tree-delete, .tree-line:focus-within .tree-delete { opacity: 1; }
.tree-delete:hover { background: #f3dfda; color: #91473d; }
@media (hover: none) { .tree-delete { opacity: 1; } }
.tree-chevron { display: grid; place-items: center; width: 10px; flex-shrink: 0; color: #878a80; }
.tree-chevron svg { width: 10px; height: 10px; }
.tree-chevron.open svg { transform: rotate(90deg); }
.tree-file-icon { display: grid; place-items: center; flex-shrink: 0; width: 17px; color: #83877d; }
.tree-file-icon svg { width: 17px; height: 17px; }
.tree-file-icon.folder { color: #747d70; }
.tree-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.tree-count { margin-left: auto; padding: 0 5px; font-size: 11px; color: #72786c; background: #e7e9e2; border-radius: 5px; }
.explorer-problem { padding: 10px 11px; text-align: left; display: block; width: 100%; border-radius: 9px; margin-bottom: 4px; }
.problem-title { display: flex; align-items: baseline; gap: 7px; line-height: 1.6; font-size: 13px; }
.problem-title > span:last-child { overflow-wrap: anywhere; }
.problem-level { color: #74796e; background: #e9ebe5; padding: 0 5px; border-radius: 4px; font-size: 11px; white-space: nowrap; flex-shrink: 0; }
.problem-level.high, .problem-level.critical { color: #9c5c56; background: #f0e7e1; }
.problem-level.medium { color: #8d754b; background: #eeeade; }
.problem-path { display: block; margin-top: 5px; font-size: 12px; color: var(--muted, #777870); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.explorer-empty { font-size: 12px; color: var(--muted, #777870); padding: 18px 11px; }
.explorer-summary { font-size: 11px; padding: 8px 18px 11px; color: var(--muted, #777870); flex-shrink: 0; }
</style>
