<script setup>
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { displayDate } from '../utils.js'

const props = defineProps({ revisionId: { type: String, required: true }, api: { type: Function, required: true }, readOnly: Boolean, targetPath: String })
const emit = defineEmits(['close', 'saved', 'continue'])
const dialog = ref(null), saved = shallowRef(null), loading = ref(false), saving = ref(false)
const requirements = ref(''), conventions = ref(''), enabled = ref(false)
const error = ref(''), confirmation = ref('')
const requirementsLength = computed(() => Array.from(requirements.value).length)
const conventionsLength = computed(() => Array.from(conventions.value).length)
const tooLong = computed(() => requirementsLength.value > 2000 || conventionsLength.value > 2000)
const changed = computed(() => saved.value && (requirements.value !== saved.value.requirements ||
  conventions.value !== saved.value.conventions || enabled.value !== saved.value.enabled))
const locked = computed(() => !saved.value || loading.value || saving.value || props.readOnly)
let sequence = 0

function accept(result) {
  if (result?.revision_id !== props.revisionId || !Number.isInteger(result.version)) throw new Error('项目记忆与当前版本不匹配，请重新读取。')
  saved.value = result
  requirements.value = result.requirements
  conventions.value = result.conventions
  enabled.value = result.enabled === true
}
async function load() {
  const request = ++sequence, id = props.revisionId
  loading.value = true; saving.value = false; error.value = ''; confirmation.value = ''
  if (saved.value?.revision_id !== id) {
    saved.value = null; requirements.value = ''; conventions.value = ''; enabled.value = false
  }
  try {
    const result = await props.api('/generation/memory/' + encodeURIComponent(id))
    if (request === sequence) accept(result)
  } catch (e) { if (request === sequence) error.value = e.message }
  finally { if (request === sequence) loading.value = false }
}
async function save(clear = false) {
  if (locked.value || (clear ? confirmation.value !== 'clear' : tooLong.value || !changed.value)) return
  const request = ++sequence
  saving.value = true; error.value = ''; confirmation.value = ''
  const body = { revision_id: saved.value.revision_id, version: saved.value.version,
    requirements: clear ? '' : requirements.value, conventions: clear ? '' : conventions.value, enabled: !clear && enabled.value }
  try {
    const result = await props.api('/generation/memory', { method: 'POST', body: JSON.stringify(body) })
    if (request !== sequence) return
    accept(result)
    emit('saved', result); emit('close')
  } catch (e) { if (request === sequence) error.value = e.message }
  finally { if (request === sequence) saving.value = false }
}
function close() {
  if (saving.value) return
  if (changed.value) confirmation.value = 'discard'
  else emit('close')
}
const canContinue = computed(() => Boolean(props.targetPath && !locked.value && !changed.value && !confirmation.value && !error.value))
function continueRequirement(item) {
  if (!canContinue.value || !saved.value.history.includes(item)) return
  const chars = Array.from(item.text.trim().replace(/\s+/g, ' '))
  const reference = chars.slice(0, 140).join('') + (chars.length > 140 ? '…' : '')
  if (reference) emit('continue', { path: props.targetPath, revisionId: saved.value.revision_id, reference })
}
watch(() => props.revisionId, load, { flush: 'sync' })
onMounted(() => { dialog.value?.showModal(); load() })
onBeforeUnmount(() => { ++sequence; dialog.value?.close() })
</script>

<template>
  <dialog ref="dialog" class="project-memory-dialog" aria-labelledby="project-memory-title" @cancel.prevent="close" @keydown.esc.stop.prevent="close">
    <header>
      <div><h2 id="project-memory-title">项目记忆</h2><p>同一项目的各个版本共用这些约定。保存记忆不会修改项目代码。</p></div>
      <button class="text-button memory-close" aria-label="关闭项目记忆" :disabled="saving" @click="close">×</button>
    </header>
    <p v-if="loading" role="status">正在读取本机记录…</p>
    <p v-if="error" class="memory-error" role="alert">{{ error }}
      <button class="text-button memory-reload" :disabled="loading || saving" @click="changed ? confirmation = 'reload' : load()">重新读取</button>
    </p>
    <div v-if="saved" class="memory-content">
      <section>
        <p v-if="readOnly">当前为历史版本。请打开最新版本修改项目记忆。</p>
        <label>项目业务要求 <small>{{ requirementsLength }} / 2000</small>
          <textarea v-model="requirements" rows="5" aria-label="项目业务要求" :readonly="locked" placeholder="例如，商品金额保留两位小数，库存不能为负数。"></textarea>
        </label>
        <label>开发约定 <small>{{ conventionsLength }} / 2000</small>
          <textarea v-model="conventions" rows="5" aria-label="开发约定" :readonly="locked" placeholder="例如，只用 Python 标准库，所有提示使用中文。"></textarea>
        </label>
        <p v-if="tooLong" class="memory-error" role="alert">每个字段最多 2000 个字符，请精简后再保存。</p>
        <label class="memory-opt"><input v-model="enabled" type="checkbox" class="memory-enabled" :disabled="locked">生成时使用项目记忆</label>
        <p>{{ enabled ? '预览会包含脱敏后的业务要求、开发约定和最近 3 条已应用需求（每条最多 400 字）。确认生成后才会发给模型。' : '仅保存在本机。项目记忆和历史需求不会作为额外上下文发送给模型。' }}请勿填写密钥或私人信息。</p>
      </section>
      <section class="memory-history">
        <h3>已应用的需求 <small>最近 {{ saved.history?.length || 0 }} 条</small></h3>
        <p v-if="!saved.history?.length">应用生成的代码后，需求和相关文件会显示在这里。</p>
        <p v-else-if="targetPath !== undefined && !readOnly">{{ changed ? '请先保存或放弃记忆修改。' : targetPath ? '续改需求将追加到当前文件 ' + targetPath + ' 的草稿。' : '请先打开可编辑的源码文件。' }}</p>
        <article v-for="(item, index) in saved.history" :key="index">
          <small>{{ displayDate(item.created_at) }} · {{ item.revision_id.slice(0, 8) }}</small>
          <p>{{ item.text }}</p><small>{{ item.paths.join(' · ') }}</small>
          <button v-if="targetPath !== undefined && !readOnly" class="text-button memory-continue" :disabled="!canContinue" @click="continueRequirement(item)">继续修改</button>
        </article>
      </section>
    </div>
    <footer v-if="confirmation" role="alert">
      <span>{{ confirmation === 'clear' ? '清空两项约定并关闭发送？已应用的历史记录将保留在本机。' : '放弃尚未保存的修改？' }}</span>
      <button class="button" @click="confirmation = ''">取消</button>
      <button v-if="confirmation === 'clear'" class="button memory-clear-confirm" @click="save(true)">确认清空</button>
      <button v-else-if="confirmation === 'reload'" class="button" @click="load">放弃并重新读取</button>
      <button v-else class="button" @click="emit('close')">放弃并关闭</button>
    </footer>
    <footer v-else-if="saved && !readOnly">
      <button class="text-button memory-clear" :disabled="locked" @click="confirmation = 'clear'">清空记忆</button>
      <button class="button" :disabled="saving" @click="close">取消</button>
      <button class="button primary memory-save" :disabled="locked || !changed || tooLong" @click="save()">{{ saving ? '正在保存…' : '保存记忆' }}</button>
    </footer>
  </dialog>
</template>

<style scoped>
.project-memory-dialog { width: min(840px, calc(100vw - 36px)); max-height: calc(100dvh - 40px); padding: 0; margin: auto; border: 1px solid var(--line); border-radius: 14px; color: var(--ink); background: #fff; box-shadow: 0 14px 60px #17241e33; font-size: 13px; }
.project-memory-dialog::backdrop { background: #17211f55; }
header, footer { display: flex; justify-content: space-between; align-items: center; gap: 12px; padding: 16px 22px; border-bottom: 1px solid var(--line); }
h2, h3, p { margin: 0; }
h2 { font-size: 19px; }
h3 { font-size: 14px; }
p { margin-top: 6px; color: var(--muted); font-size: 12px; line-height: 1.65; }
.project-memory-dialog > p { padding: 10px 22px; }
.memory-close { font-size: 23px; }
.memory-content { display: grid; grid-template-columns: 1.15fr 1fr; }
section { min-width: 0; padding: 18px 22px; }
label { display: block; margin-bottom: 16px; }
label small, h3 small { float: right; }
small { color: var(--muted); font-size: 11px; font-weight: 400; }
.project-memory-dialog textarea { display: block; resize: vertical; width: 100%; min-height: 80px; border: 1px solid var(--line); border-radius: 7px; padding: 10px; font: inherit; font-weight: 400; line-height: 1.65; margin-top: 6px; }
.project-memory-dialog .memory-opt { display: flex; flex-direction: row; align-items: center; gap: 7px; margin: 8px 0; cursor: pointer; }
.memory-opt input { width: 15px; height: 15px; min-height: 0; margin: 0; accent-color: #426638; }
.memory-history { overflow: auto; max-height: 460px; background: #f7f9f5; overflow-wrap: anywhere; }
article { margin-top: 14px; padding-top: 12px; border-top: 1px solid var(--line); }
article p { white-space: pre-wrap; margin-bottom: 6px; color: var(--ink); }
.memory-continue { display: block; margin-top: 7px; }
footer { border-top: 1px solid var(--line); border-bottom: none; justify-content: flex-end; flex-wrap: wrap; }
footer span, .memory-clear { margin-right: auto; }
.memory-error, .memory-clear, .memory-clear-confirm { color: #984832; }
@media(max-width: 650px) { .memory-content { grid-template-columns: 1fr; } .memory-history { max-height: 200px; } }
</style>
