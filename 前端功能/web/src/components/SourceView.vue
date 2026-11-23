<script setup>
import { computed, nextTick, ref, watch } from 'vue'
import { tokenizePython, sourceLines } from '../utils.js'
const props = defineProps({ source: { type: Object, default: null }, line: { type: Number, default: 0 }, endLine: { type: Number, default: 0 }, editor: Boolean })
const emit = defineEmits(['line-click'])
const codeRoot = ref(null)
const wrapLines = ref(false)
const filename = computed(() => props.source?.path?.split(/[\\/]/).at(-1) || '尚未选择源码')
const rows = computed(() => sourceLines(props.source?.content || '').map((text, i) => ({ number: i + 1, tokens: tokenizePython(text) })))
watch(() => [props.source?.path, props.source?.content, props.line], async () => {
  await nextTick()
  const target = codeRoot.value?.querySelector(`[data-line="${props.line}"]`)
  if (target && codeRoot.value) codeRoot.value.scrollTop = Math.max(0, target.offsetTop - 65)
  else if (codeRoot.value) codeRoot.value.scrollTop = 0
}, { immediate: true })
</script>
<template>
  <div class="source-view">
    <div class="source-heading"><span v-if="!editor" class="file-dot">py</span><strong :title="source?.path">{{ editor ? source?.path || filename : filename }}</strong><small v-if="editor && source"><template v-if="line">L{{ line }}<template v-if="endLine > line">–{{ endLine }}</template> / </template>{{ rows.length }} 行</small><small v-else-if="line">L{{ line }}<template v-if="endLine > line">–{{ endLine }}</template></small><button v-if="source" type="button" class="source-wrap" :aria-pressed="wrapLines" @click="wrapLines = !wrapLines">自动折行</button></div>
    <div v-if="source && !editor" class="source-breadcrumb"><span :title="source.path">{{ source.path }}</span><span>{{ rows.length }} 行 · Python</span></div>
    <div v-if="source" ref="codeRoot" class="code-scroll" :class="{ 'wrap-lines': wrapLines }" tabindex="0" aria-label="Python 源代码">
      <div v-for="row in rows" :key="row.number" class="code-line" :class="{ selected: row.number >= line && row.number <= (endLine || line) }" :data-line="row.number"><button type="button" class="line-number" :aria-label="`定位第 ${row.number} 行`" :aria-pressed="row.number >= line && row.number <= (endLine || line)" @click="emit('line-click', row.number)">{{ row.number }}</button><code><span v-for="(token, index) in row.tokens" :key="index" :class="`syntax-${token.kind}`">{{ token.text }}</span>{{ row.tokens.length ? '' : ' ' }}</code></div>
    </div>
    <p v-else class="empty-small">点击函数或行号，在这里对照原始代码。</p>
  </div>
</template>

<style scoped>
.source-view { display: flex; flex-direction: column; min-height: 0; min-width: 0; height: 100%; background: var(--editor-background, #fff); }
.source-heading { flex-shrink: 0; padding: 8px 12px; gap: 9px; background: #f8f9fb; }
.source-heading strong { font-size: 13px; color: #35445b; }
.source-heading small { font-size: 12px; color: #667b9a; }
.source-heading .file-dot { background: transparent; color: #a57c2d; font-size: 11px; }
.source-wrap { font-size: 11px; padding: 3px 6px; white-space: nowrap; border-radius: 3px; color: #69778b; }
.source-wrap[aria-pressed=true] { color: #245eab; background: #e8f0ff; }
.source-breadcrumb { display: flex; justify-content: space-between; gap: 12px; flex-shrink: 0; padding: 6px 13px; font-size: 12px; color: #68778a; border-bottom: 1px solid #eef0f4; }
.source-breadcrumb span:first-child { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.source-breadcrumb span:last-child { flex-shrink: 0; }
.source-view .code-scroll { flex: 1; min-height: 180px; max-height: none; padding: 12px 0 28px; background: var(--editor-background, #fff); line-height: 1.8; tab-size: 4; }
.source-view .code-line { min-height: 24px; line-height: 24px; }
.source-view .code-line.selected { background: #edf3ff; box-shadow: inset 2px 0 #6895dc; }
.source-view .line-number { width: 52px; padding: 0 14px 0 4px; font-size: 12px; color: #8893a3; line-height: 24px; align-self: flex-start; }
.source-view .line-number:hover, .source-view .line-number[aria-pressed=true] { color: #315e99; }
.source-view .code-line code { font: 13px/24px "Cascadia Code", Consolas, "Microsoft YaHei", monospace; color: #334155; }
.source-view .syntax-keyword { color: #7554a6; font-weight: 500; }
.source-view .syntax-comment { color: #668363; }
.source-view .wrap-lines .code-line { min-width: 0; }
.source-view .wrap-lines code { white-space: pre-wrap; overflow-wrap: anywhere; min-width: 0; }
</style>
