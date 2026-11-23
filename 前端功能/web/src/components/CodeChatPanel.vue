<script setup>
import { computed, nextTick, ref, watch } from 'vue'
import { describeUsage, modelProvider, providerName, renderChatReply } from '../utils.js'
import WorkbenchIcon from './WorkbenchIcon.vue'

const props = defineProps({
  context: Object,
  sessions: { type: Map, required: true },
  model: { type: String, required: true },
  models: { type: Array, required: true },
  hasKey: Boolean,
  maxCost: { type: Number, required: true },
  post: { type: Function, required: true },
})
const emit = defineEmits(['update:model', 'configure', 'collapse'])
const list = ref(null), input = ref(null)
const sessionKey = computed(() => props.context && JSON.stringify([props.context.key, props.model]))
const session = computed(() => props.sessions.get(sessionKey.value))
const question = computed({
  get: () => session.value?.draft || '',
  set(value) {
    if (!sessionKey.value) return
    if (!session.value) props.sessions.set(sessionKey.value, { turns: [], draft: '', pending: false, error: '' })
    session.value.draft = value
    session.value.error = ''
  },
})
const serviceName = computed(() => providerName(modelProvider(props.model)))
const canSend = computed(() => props.hasKey && props.context && question.value.trim() && !session.value?.pending)

function suggest(text) {
  question.value = text
  input.value?.focus()
}
async function send() {
  if (!canSend.value) return
  const thread = session.value
  const text = question.value.trim()
  const history = thread.turns.slice(-4).flatMap(turn => [
    { role: 'user', content: turn.question }, { role: 'assistant', content: turn.reply },
  ])
  thread.error = ''
  thread.pending = true
  try {
    const { path, content } = props.context
    const result = await props.post('/chat', { model: props.model, path, content, question: text, history, max_cost_cny: String(props.maxCost) })
    if (!result.reply?.trim()) throw new Error('模型返回了空回复，请重新发送。')
    thread.turns.push({ question: text, reply: result.reply, html: renderChatReply(result.reply), usage: result.usage })
    thread.draft = ''
  } catch (error) {
    thread.error = error.message || '发送失败，请重试。'
  } finally {
    thread.pending = false
  }
}
function onEnter(event) {
  if (event.isComposing || event.keyCode === 229 || event.shiftKey || event.ctrlKey || event.metaKey || event.altKey) return
  event.preventDefault()
  send()
}
watch([sessionKey, () => session.value?.turns.length, () => session.value?.pending], async () => {
  await nextTick()
  if (list.value) list.value.scrollTop = list.value.scrollHeight
})
</script>

<template>
  <section class="code-chat-panel" aria-label="代码 AI 对话">
    <header class="chat-heading"><h2>AI 对话</h2><button type="button" class="pane-heading-toggle" aria-label="收起 AI 对话" title="收起 AI 对话" aria-expanded="true" @click="emit('collapse')"><WorkbenchIcon class="right-pane-icon" name="panel"/></button></header>
    <div ref="list" class="chat-log" role="log" aria-label="对话记录" aria-live="polite">
      <template v-for="(turn, index) in session?.turns" :key="index">
        <p class="chat-question" aria-label="我的提问">{{ turn.question }}</p>
        <div class="chat-answer">
          <span class="chat-author">{{ serviceName }}</span>
          <div class="chat-markdown" v-html="turn.html"></div>
          <details v-if="turn.usage" class="chat-usage"><summary>用量</summary>{{ describeUsage(turn.usage) }}</details>
        </div>
      </template>
      <template v-if="session?.pending">
        <p class="chat-question" aria-label="我的提问">{{ session.draft.trim() }}</p>
        <p class="chat-status" role="status">{{ serviceName }} 正在回复…</p>
      </template>
      <div v-else-if="context && !session?.turns.length && !question" class="chat-suggestions">
        <button type="button" @click="suggest('解释这个文件的主要逻辑。')">解释这个文件</button>
        <button type="button" @click="suggest('这段代码有哪些边界情况值得测试？')">找出边界情况</button>
      </div>
    </div>
    <form class="chat-composer" @submit.prevent="send">
      <p class="chat-file" :title="context?.path">
        <template v-if="context"><span>随提问附上</span><strong>{{ context.path }}</strong><small v-if="context.dirty">未保存</small></template>
        <span v-else>打开代码文件即可提问</span>
      </p>
      <textarea ref="input" v-model="question" aria-label="向 AI 提问" maxlength="4000" rows="3" placeholder="询问当前代码…" :disabled="!context" :readonly="session?.pending" @keydown.enter="onEnter"></textarea>
      <div class="chat-actions">
        <select :value="model" aria-label="对话模型" :title="model" @change="emit('update:model', $event.target.value)">
          <option v-for="option in models" :key="option.id" :value="option.id">{{ option.name || option.id }}</option>
        </select>
        <button v-if="hasKey" type="submit" class="chat-send" :disabled="!canSend" title="Enter 发送，Shift+Enter 换行">发送</button>
        <button v-else type="button" class="chat-key" :title="'设置 ' + serviceName + ' API 密钥'" @click="emit('configure')">设置密钥</button>
      </div>
      <p v-if="session?.error" class="chat-error" role="alert">{{ session.error }}</p>
    </form>
  </section>
</template>

<style scoped>
.code-chat-panel { display: flex; flex: 1; flex-direction: column; min-width: 0; min-height: 0; height: 100%; background: #fff; color: var(--ink); }
.chat-heading { display: flex; flex: none; align-items: center; gap: 6px; padding: 6px 10px 5px 13px; border-bottom: 1px solid var(--line); }
.chat-heading h2 { margin: 0; font-size: 14px; font-weight: 600; }
.chat-log { flex: 1; min-height: 0; overflow-y: auto; overflow-wrap: anywhere; padding: 12px; font-size: 13px; }
.chat-suggestions { display: flex; flex-wrap: wrap; gap: 6px; }
.chat-suggestions button, .chat-key { border: 1px solid var(--line); border-radius: 6px; padding: 4px 8px; color: var(--ink); background: #fff; font-size: 12px; }
.chat-suggestions button:hover, .chat-key:hover { background: var(--soft); }
.chat-question { margin: 3px 0 11px auto; max-width: 90%; width: fit-content; padding: 7px 10px; border-radius: 9px; background: #eef2ec; white-space: pre-wrap; }
.chat-answer { margin: 0 0 17px; }
.chat-author, .chat-status, .chat-usage { font-size: 12px; color: var(--muted); }
.chat-author { font-weight: 600; }
.chat-markdown { line-height: 1.65; }
.chat-markdown :deep(p), .chat-markdown :deep(ul), .chat-markdown :deep(ol) { margin: 5px 0; }
.chat-markdown :deep(ul), .chat-markdown :deep(ol) { padding-left: 20px; }
.chat-markdown :deep(pre), .chat-markdown :deep(table) { max-width: 100%; overflow-x: auto; margin: 8px 0; }
.chat-markdown :deep(table) { display: block; }
.chat-markdown :deep(pre) { padding: 9px; border: 1px solid var(--line); border-radius: 6px; background: var(--soft); }
.chat-markdown :deep(code), .chat-file strong { font-family: Consolas, monospace; font-size: 12px; }
.chat-usage { margin-top: 5px; font-size: 11px; }
.chat-usage summary { width: fit-content; cursor: pointer; }
.chat-composer { flex: none; margin: 0 10px 10px; padding: 8px; border: 1px solid var(--line); border-radius: 9px; background: #fff; }
.chat-composer:focus-within { border-color: #9fae9e; }
.chat-file, .chat-actions { display: flex; align-items: center; gap: 6px; margin: 0; }
.chat-file { color: var(--muted); font-size: 11px; }
.chat-file > span, .chat-file small { flex: none; }
.chat-file strong { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; font-weight: 500; color: var(--ink); }
.chat-file small { color: #876435; }
.chat-composer textarea { display: block; width: 100%; margin: 5px 0; padding: 3px 0; border: 0; border-radius: 0; outline: none; box-shadow: none; resize: vertical; min-height: 44px; max-height: 25vh; background: transparent; color: var(--ink); font-size: 13px; line-height: 1.5; }
.chat-actions { justify-content: space-between; }
.chat-actions select { min-width: 0; max-width: 70%; padding: 3px; font-size: 11px; border: 0; background: transparent; color: var(--muted); }
.chat-send { padding: 4px 12px; border-radius: 6px; background: #345d50; color: white; font-size: 12px; font-weight: 600; }
.chat-send:disabled { background: #e9ebe6; color: #696e68; opacity: 1; }
.chat-error { margin: 7px 0 0; font-size: 12px; color: #91483e; overflow-wrap: anywhere; }
</style>
