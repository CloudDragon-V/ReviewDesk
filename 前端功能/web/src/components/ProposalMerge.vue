<script setup>
import { onMounted, onBeforeUnmount, ref } from 'vue'
import { MergeView } from '@codemirror/merge'
import { EditorState } from '@codemirror/state'
import { EditorView, lineNumbers } from '@codemirror/view'
import { python } from '@codemirror/lang-python'

// The parent keys this read-only preview by file and proposal. Never copy the
// rendered (redacted) strings back into the commit payload.
const props = defineProps({ edit: { type: Object, required: true } })
const emit = defineEmits(['fallback'])
const root = ref(null)
let view
function side(doc, label) {
  return { doc, extensions: [
    EditorState.readOnly.of(true), EditorView.editable.of(false),
    EditorView.contentAttributes.of({ 'aria-label': label, tabindex: '0' }),
    python(), lineNumbers(), EditorView.lineWrapping,
  ] }
}
onMounted(() => {
  try {
    view = new MergeView({
      a: side(props.edit.before, '修改前的 Python 源码'),
      b: side(props.edit.after, '应用后的 Python 源码'),
      parent: root.value, collapseUnchanged: { margin: 4, minSize: 8 },
      diffConfig: { scanLimit: 800, timeout: 120 },
    })
  } catch { emit('fallback') }
})
onBeforeUnmount(() => view?.destroy())
</script>

<template>
  <div class="proposal-merge">
    <div class="merge-labels"><span>修改前</span><span>应用后</span></div>
    <div ref="root" class="merge-content"></div>
  </div>
</template>

<style scoped>
.proposal-merge { display:flex; flex-direction:column; flex:1; min-height:0; border:1px solid #dde5dc; border-radius:9px; overflow:hidden; }
.merge-labels { display:grid; grid-template-columns:1fr 1fr; background:#faf6f5; font-size:12px; color:#81584e; }
.merge-labels span { padding:8px 14px; }
.merge-labels span + span { background:#edf5ee; color:#356442; }
.merge-content { flex:1; min-height:0; overflow:auto; }
.merge-content :deep(.cm-mergeView) { font:12px/1.65 Consolas, "Microsoft YaHei UI", monospace; }
.merge-content :deep(.cm-mergeViewEditor + .cm-mergeViewEditor) { border-left:1px solid #dbe3dc; }
.merge-content :deep(.cm-gutters) { background:#fafbf9; border:none; color:#89928b; }
</style>
