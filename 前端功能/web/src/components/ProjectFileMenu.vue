<script setup>
import { nextTick, ref } from 'vue'

const props = defineProps({ sources: Array, createFile: Function, attachFiles: Function, busy: Boolean, error: String })
const popup = ref(null), picker = ref(null), nameField = ref(null), naming = ref(false), name = ref('')
const position = ref({}), submitted = ref(false)
function prepare(button) {
  const rect = button.getBoundingClientRect()
  const left = Math.max(6, Math.min(rect.left, document.documentElement.clientWidth - 226))
  position.value = { left: left + 'px', ...(window.innerHeight - rect.bottom > 180
    ? { top: rect.bottom + 3 + 'px' } : { bottom: window.innerHeight - rect.top + 3 + 'px' }) }
  naming.value = false
  submitted.value = false
}
defineExpose({ prepare })
async function startNaming() {
  const paths = new Set(props.sources.map(source => source.path.toLowerCase()))
  let index = 1
  name.value = 'untitled.py'
  while (paths.has(name.value)) name.value = 'untitled-' + ++index + '.py'
  naming.value = true
  await nextTick()
  nameField.value.focus()
  nameField.value.setSelectionRange(0, name.value.length - 3)
}
async function create() {
  if (props.busy) return
  submitted.value = true
  if (await props.createFile(name.value)) popup.value?.hidePopover()
}
function choose() {
  popup.value.hidePopover()
  picker.value.click()
}
function picked(event) {
  const files = Array.from(event.target.files || [])
  event.target.value = ''
  if (files.length) props.attachFiles(files)
}
</script>

<template>
  <div id="project-file-menu" ref="popup" class="project-file-menu" popover="auto" role="dialog" aria-label="项目文件操作" :style="position"
       @keydown.esc.stop.prevent="popup.hidePopover()">
    <form v-if="naming" @submit.prevent="create">
      <label>新文件名<input ref="nameField" v-model="name" :disabled="busy" spellcheck="false" autocomplete="off" aria-label="新文件名"></label>
      <p v-if="submitted && error" role="alert">{{ error }}</p>
      <div><button type="button" @click="popup.hidePopover()">取消</button><button class="primary" :disabled="busy || !name.trim()">创建</button></div>
    </form>
    <template v-else>
      <button type="button" @click="startNaming">新建文件</button>
      <button type="button" @click="choose">添加已有文件…</button>
    </template>
  </div>
  <input ref="picker" hidden type="file" accept=".py" multiple aria-label="选择要添加的 Python 文件" @change="picked">
</template>

<style scoped>
.project-file-menu { position: fixed; inset: auto; margin: 0; width: min(220px, calc(100vw - 12px)); padding: 4px; border: 1px solid var(--line); border-radius: 8px; box-shadow: 0 4px 18px #24282022; color: var(--ink); background: white; }
.project-file-menu button { padding: 7px 10px; font: inherit; font-size: 13px; border-radius: 4px; }
.project-file-menu > button { display: block; width: 100%; text-align: left; }
.project-file-menu button:hover, .project-file-menu button:focus-visible { background: #eceee8; }
.project-file-menu form { padding: 6px; font-size: 13px; }
.project-file-menu input { display: block; width: 100%; margin: 5px 0; padding: 5px 7px; border: 1px solid #a9b1a6; border-radius: 5px; }
.project-file-menu form div { display: flex; justify-content: flex-end; gap: 5px; }
.project-file-menu form p { margin: 5px 0; color: #923b35; overflow-wrap: anywhere; }
.project-file-menu .primary { background: #e5ebe4; }
</style>
