<script setup>
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Compartment, EditorState, Prec } from '@codemirror/state'
import { EditorView, keymap, lineNumbers, placeholder } from '@codemirror/view'
import { indentWithTab, redo, undo } from '@codemirror/commands'
import { openSearchPanel } from '@codemirror/search'
import { diagnosticUpdate, editorDocumentUpdate, editorDocuments, editorRuntime, editorText, externalDocumentChange, insertIntentTransaction } from '../code-editor.js'

const props = defineProps({
  modelValue: { type: String, default: '' },
  readOnly: { type: Boolean, default: false },
  fileKey: { type: String, default: 'scratch' },
  line: { type: Number, default: 0 },
  endLine: { type: Number, default: 0 },
  diagnostics: Array,
})
const emit = defineEmits(['update:modelValue', 'save', 'cursor', 'line-click'])
const editorRoot = ref(null)
const editable = new Compartment()
let view, activeKey, compositionTimer, displayedDiagnostics

const theme = EditorView.theme({
  '&': { height: '100%', backgroundColor: 'var(--editor-background, #fff)', color: '#334155', fontSize: '13px' },
  '&.cm-focused': { outline: 'none' },
  '.cm-scroller': { overflow: 'auto', fontFamily: '"Cascadia Code", Consolas, "Microsoft YaHei", monospace', lineHeight: '24px' },
  '.cm-content': { padding: '12px 0 36px', minHeight: '100%', caretColor: '#334155' },
  '.cm-line': { padding: '0 14px 0 8px' },
  '.cm-gutters': { backgroundColor: 'var(--editor-background, #fff)', color: '#9098a6', border: 'none' },
  '.cm-lineNumbers .cm-gutterElement': { minWidth: '42px', padding: '0 9px 0 5px', cursor: 'pointer' },
  '.cm-foldGutter .cm-gutterElement': { padding: '0 3px', color: '#9ba5b3' },
  '.cm-activeLine, .cm-activeLineGutter': { backgroundColor: '#f6f8fb' },
  '.cm-selectionBackground, &.cm-focused .cm-selectionBackground': { backgroundColor: '#e2ecfc' },
  '.cm-matchingBracket': { backgroundColor: '#e4ebf3', outline: '1px solid #b9c6d7' },
  '.cm-intent': { backgroundColor: '#e1f1d7', color: '#345d2a', borderRadius: '3px', boxShadow: '0 0 0 1px #cfe5c0' },
  '.cm-placeholder': { color: '#9aa3b1' },
  '.cm-panels': { backgroundColor: '#fafbfc', color: '#566275', fontFamily: 'inherit' },
  '.cm-panels-top': { borderBottom: '1px solid #e9edf2' },
  '.cm-search': { padding: '8px 32px 8px 12px', fontSize: '12px' },
  '.cm-search label': { whiteSpace: 'nowrap' },
  '.cm-textfield': { background: '#fff', border: '1px solid #dce2eb', borderRadius: '5px', padding: '4px 7px' },
  '.cm-button': { color: '#526277', background: '#fff', border: '1px solid #dce2eb', borderRadius: '5px', padding: '3px 7px', fontSize: '12px' },
  '.cm-tooltip': { border: '1px solid #dce2eb', borderRadius: '6px', backgroundColor: '#fff', boxShadow: '0 4px 16px #20334d15' },
  '.cm-tooltip-autocomplete > ul': { fontFamily: 'inherit', fontSize: '12px' },
  '.cm-tooltip-autocomplete > ul > li[aria-selected]': { background: '#edf3ff', color: '#315e99' },
})

function readOnlyExtensions() {
  return [EditorState.readOnly.of(props.readOnly), EditorView.editable.of(!props.readOnly)]
}

function cursorChanged() {
  const position = view.state.selection.main.head
  const row = view.state.doc.lineAt(position)
  emit('cursor', { line: row.number, column: position - row.from + 1 })
}

function find(replace = false) {
  if (!view) return false
  openSearchPanel(view)
  if (replace && !props.readOnly) view.dom.querySelector('.cm-search input[name="replace"]')?.focus()
  return true
}

function editorExtensions() {
  return [theme, editable.of(readOnlyExtensions()),
    EditorView.contentAttributes.of({ 'aria-label': 'Python 代码编辑器', spellcheck: 'false', autocapitalize: 'off' }),
    placeholder('在这里粘贴或编写 Python 代码…'),
    Prec.highest(keymap.of([
      { key: 'Mod-s', run: () => { if (!props.readOnly) emit('save'); return true }, preventDefault: true, scope: 'editor search-panel' },
      { key: 'Mod-h', run: () => find(true), preventDefault: true, scope: 'editor search-panel' },
      indentWithTab,
    ])),
    lineNumbers({ domEventHandlers: { mousedown(editor, block) {
      const row = editor.state.doc.lineAt(block.from)
      editor.dispatch({ selection: { anchor: row.from } })
      editor.focus()
      emit('line-click', row.number)
      return true
    } } }),
    EditorView.updateListener.of(update => {
      if (update.docChanged && update.transactions.some(transaction => transaction.docChanged && !transaction.annotation(externalDocumentChange))) {
        emit('update:modelValue', editorText(update.state.doc))
      }
      if (update.docChanged || update.selectionSet) cursorChanged()
    }),
    EditorView.domEventHandlers({ compositionend() {
      // Let CodeMirror commit the IME text before accepting a pending parent update.
      clearTimeout(compositionTimer)
      compositionTimer = setTimeout(synchronize, 30)
    } }),
  ]
}

function refreshDiagnostics(force = false) {
  if (!force && displayedDiagnostics === props.diagnostics) return
  const update = diagnosticUpdate(view.state, props.diagnostics)
  if (update) view.dispatch(update)
  displayedDiagnostics = props.diagnostics
}

function synchronize() {
  if (!view || view.composing) return
  if (activeKey !== props.fileKey) {
    editorDocuments.remember(activeKey, view.state, view.scrollSnapshot())
    const document = editorDocuments.open(props.fileKey, props.modelValue)
    activeKey = props.fileKey
    view.setState(document.state.update({ effects: editorRuntime.reconfigure(editorExtensions()) }).state)
    refreshDiagnostics(true)
    if (document.scroll) view.dispatch({ effects: document.scroll })
    // A requested source location may arrive before the asynchronous file text.
    // Ordinary tab switches use line=0 and keep the cached cursor/scroll instead.
    if (props.line) goToLine(props.line, props.endLine)
    cursorChanged()
    return
  }
  const update = editorDocumentUpdate(view.state, props.modelValue)
  if (update) view.dispatch(update)
  refreshDiagnostics(Boolean(update))
  if (view.state.readOnly !== props.readOnly) view.dispatch({ effects: editable.reconfigure(readOnlyExtensions()) })
  if (update && props.line) goToLine(props.line, props.endLine)
}

function goToLine(line, endLine = line) {
  if (!view || !line) return
  const first = view.state.doc.line(Math.max(1, Math.min(line, view.state.doc.lines)))
  const last = view.state.doc.line(Math.max(first.number, Math.min(endLine || line, view.state.doc.lines)))
  view.dispatch({ selection: { anchor: first.from, head: last.to }, effects: EditorView.scrollIntoView(first.from, { y: 'center' }) })
}

function insertIntent(block, append = false) {
  if (!view || view.composing || props.readOnly || activeKey !== props.fileKey || editorText(view.state.doc) !== props.modelValue) {
    throw new Error('编辑器内容正在变化，请稍后重试。')
  }
  view.dispatch(insertIntentTransaction(view.state, block, append))
}

watch(() => [props.fileKey, props.modelValue, props.readOnly, props.diagnostics], synchronize, { flush: 'post' })
watch(() => [props.line, props.endLine], ([line, endLine]) => goToLine(line, endLine), { flush: 'post' })

onMounted(() => {
  activeKey = props.fileKey
  const document = editorDocuments.open(activeKey, props.modelValue)
  const state = document.state.update({ effects: editorRuntime.reconfigure(editorExtensions()) }).state
  view = new EditorView({ parent: editorRoot.value, state, ...(document.scroll ? { scrollTo: document.scroll } : {}) })
  refreshDiagnostics(true)
  if (props.line) goToLine(props.line, props.endLine)
  cursorChanged()
})

onBeforeUnmount(() => {
  clearTimeout(compositionTimer)
  if (view) editorDocuments.remember(activeKey, view.state, view.scrollSnapshot())
  view?.destroy()
  view = null
})

defineExpose({ focus: () => view?.focus(), find, goToLine, insertIntent, undo: () => view && undo(view), redo: () => view && redo(view) })
</script>

<template><div ref="editorRoot" class="code-editor" :class="{ 'is-readonly': readOnly, 'has-diagnostics': diagnostics?.length }" /></template>

<style scoped>
.code-editor { height: 100%; min-height: 180px; min-width: 0; overflow: hidden; }
.code-editor:not(.has-diagnostics) :deep(.cm-gutter-lint) { display: none; }
.code-editor :deep(.cm-panel.cm-search) { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 6px; }
.code-editor :deep(.cm-panel.cm-search label) { display: inline-flex; flex-direction: row; align-items: center; gap: 4px; width: auto; min-height: 28px; margin: 0; padding: 0; font-size: 12px; font-weight: 400; line-height: 20px; white-space: nowrap; }
.code-editor :deep(.cm-panel.cm-search input[type=checkbox]) { display: inline-block; flex: 0 0 auto; width: 14px; height: 14px; min-height: 0; margin: 0; padding: 0; vertical-align: middle; box-shadow: none; }
.code-editor :deep(.cm-panel.cm-search input.cm-textfield) { flex: 0 1 180px; width: 180px; height: 28px; min-height: 0; margin: 0; padding: 4px 7px; font-size: 12px; line-height: 18px; }
.code-editor :deep(.cm-panel.cm-search button) { display: inline-flex; flex: 0 0 auto; align-items: center; justify-content: center; width: auto; height: 28px; min-height: 0; margin: 0; padding: 3px 7px; font-size: 12px; line-height: 20px; }
.code-editor :deep(.cm-panel.cm-search br) { display: block; flex-basis: 100%; height: 0; }
.code-editor :deep(.cm-panel.cm-search button[name=close]) { top: 6px; right: 6px; width: 24px; height: 24px; padding: 0; }
</style>
