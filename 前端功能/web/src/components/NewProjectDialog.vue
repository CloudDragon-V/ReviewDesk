<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
const props = defineProps({ busy: Boolean, error: String })
const emit = defineEmits(['create', 'cancel'])
const dialog = ref(null), field = ref(null), name = ref('未命名 Python 项目')
const valid = computed(() => Boolean(name.value.trim()) && name.value.trim().length <= 150 && !/[\u0000-\u001f\u007f]/.test(name.value))
onMounted(() => { dialog.value.showModal(); field.value?.select() })
onUnmounted(() => dialog.value?.close())
function cancel(event) {
  event?.preventDefault()
  if (!props.busy) emit('cancel')
}
function submit() { if (!props.busy && valid.value) emit('create', name.value.trim()) }
</script>

<template>
  <dialog ref="dialog" class="new-project-dialog" aria-labelledby="new-project-title" @cancel="cancel">
    <form @submit.prevent="submit">
      <h2 id="new-project-title">新建空白项目</h2>
      <p>从空项目开始，再添加你的 Python 文件。</p>
      <label>项目名称<input ref="field" v-model="name" aria-label="新项目名称" maxlength="150" :disabled="busy" required autocomplete="off" autofocus></label>
      <p v-if="error" class="new-project-error" role="alert">{{ error }}</p>
      <footer><button type="button" class="button" :disabled="busy" @click="cancel">取消</button><button type="submit" class="button primary" :disabled="busy || !valid">{{ busy ? '正在创建…' : '创建项目' }}</button></footer>
    </form>
  </dialog>
</template>

<style scoped>
.new-project-dialog { width:min(420px, calc(100vw - 32px)); max-height:calc(100dvh - 32px); margin:auto; padding:24px; border:1px solid var(--line); border-radius:12px; background:var(--surface, #fff); color:var(--ink); box-shadow:0 14px 50px #182a2233; }
.new-project-dialog::backdrop { background:#17211f55; }
.new-project-dialog h2 { margin:0 0 10px; font-size:20px; }
.new-project-dialog p { margin:0 0 18px; font-size:13px; color:var(--muted); }
.new-project-dialog label { display:grid; gap:7px; font-size:13px; }
.new-project-dialog input { min-width:0; width:100%; padding:9px; border:1px solid var(--line); border-radius:6px; }
.new-project-dialog footer { display:flex; justify-content:flex-end; gap:8px; margin-top:22px; }
.new-project-dialog .new-project-error { color:#943d30; margin:12px 0 0; }
</style>
