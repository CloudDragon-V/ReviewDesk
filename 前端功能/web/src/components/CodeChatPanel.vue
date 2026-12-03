<script setup>
import { computed, onScopeDispose, ref, watch } from 'vue'
import { describeUsage, modelProvider, providerName } from '../utils.js'
import ChatMarkdown from './ChatMarkdown.vue'
import WorkbenchIcon from './WorkbenchIcon.vue'

const props = defineProps({
  context: Object,
  sessions: { type: Map, required: true },
  model: { type: String, required: true },
  models: { type: Array, required: true },
  hasKey: Boolean,
  maxCost: { type: Number, required: true },
  stream: { type: Function, required: true },
})
const emit = defineEmits(['update:model', 'configure', 'collapse'])
const list = ref(null), input = ref(null)
const sessionKey = computed(() => props.context && JSON.stringify([props.context.key, props.model]))
const session = computed(() => props.sessions.get(sessionKey.value))
const question = computed({
  get: () => session.value?.draft || '',
  set(value) {
    if (!sessionKey.value) return
    if (!session.value) props.sessions.set(sessionKey.value, { turns: [], draft: '', controller: null, follow: true, scrollTop: 0 })
    session.value.draft = value
  },
})
const latest = computed(() => session.value?.turns.at(-1))
const generating = computed(() => Boolean(session.value?.controller))
const serviceName = computed(() => providerName(modelProvider(props.model)))
const canSend = computed(() => props.hasKey && props.context && question.value.trim() && !generating.value)
const copyNotice = ref('')
let noticeTimer
onScopeDispose(() => clearTimeout(noticeTimer))

function suggest(text) {
  question.value = text
  input.value?.focus()
}
function scrollToLatest() {
  if (session.value) session.value.follow = true
  if (list.value) list.value.scrollTop = list.value.scrollHeight
}
function rememberScroll() {
  const el = list.value, thread = session.value
  if (!el || !thread) return
  thread.scrollTop = el.scrollTop
  thread.follow = el.scrollHeight - el.scrollTop - el.clientHeight < 40
}
watch([sessionKey, list], () => {
  copyNotice.value = ''
  if (list.value) list.value.scrollTop = session.value?.follow === false ? session.value.scrollTop : list.value.scrollHeight
}, { flush: 'post' })
watch([latest, () => latest.value?.reply, () => latest.value?.state], () => {
  if (list.value && session.value?.follow) scrollToLatest()
}, { flush: 'post' })
watch([input, question], () => {
  if (!input.value) return
  input.value.style.height = 'auto'
  input.value.style.height = input.value.scrollHeight + 'px'
}, { flush: 'post' })

async function generate(text, replaceLast = false) {
  const thread = session.value
  const { path, content } = props.context
  const previous = replaceLast ? thread.turns.pop() : null
  const history = thread.turns.filter(turn => turn.state === 'done').slice(-4).flatMap(turn => [
    { role: 'user', content: turn.question }, { role: 'assistant', content: turn.reply },
  ])
  const controller = new AbortController()
  thread.controller = controller
  thread.follow = true
  thread.turns.push({ question: text, reply: '', state: 'working', usage: null, error: '' })
  const turn = thread.turns.at(-1)
  function interrupt(state, message = '') {
    // Keep the previous answer when a regeneration produces no new text.
    if (!turn.reply && previous?.reply) Object.assign(turn, previous)
    else turn.state = state
    turn.error = message
    thread.controller = null
  }
  controller.signal.addEventListener('abort', () => interrupt('stopped'), { once: true })
  try {
    const result = await props.stream({ model: props.model, path, content, question: text, history, max_cost_cny: String(props.maxCost) }, {
      signal: controller.signal,
      onDelta(chunk) { if (!controller.signal.aborted) turn.reply += chunk },
    })
    if (controller.signal.aborted) return
    if (!turn.reply.trim()) throw new Error('模型返回了空回复，请重试。')
    turn.usage = result.usage
    turn.state = 'done'
  } catch (error) {
    if (!controller.signal.aborted) interrupt('failed', error.message || '回复中断，请重试。')
  } finally {
    if (thread.controller === controller) thread.controller = null
  }
}
function send() {
  if (!canSend.value) return
  const text = question.value.trim()
  question.value = ''
  input.value?.focus({ preventScroll: true })
  return generate(text)
}
function regenerate() {
  if (props.context && props.hasKey && latest.value && !generating.value) return generate(latest.value.question, true)
}
function stop() {
  session.value?.controller?.abort()
  input.value?.focus()
}
function onEnter(event) {
  if (event.isComposing || event.keyCode === 229 || event.shiftKey || event.ctrlKey || event.metaKey || event.altKey) return
  event.preventDefault()
  send()
}
async function copyText(text) {
  let copied = false
  try {
    await navigator.clipboard.writeText(text)
    copied = true
  } catch {
    // Some desktop webviews only expose the document clipboard command.
    const active = document.activeElement
    const field = document.createElement('textarea')
    field.value = text
    field.style.cssText = 'position:fixed;left:-9999px;top:0'
    document.body.append(field)
    try { field.select(); copied = document.execCommand('copy') } catch { /* report via the status below */ }
    finally { field.remove(); active?.focus({ preventScroll: true }) }
  }
  clearTimeout(noticeTimer)
  copyNotice.value = copied ? '已复制' : '复制失败，请选中文字复制'
  noticeTimer = setTimeout(() => { copyNotice.value = '' }, 2200)
}
</script>

<template>
  <section class="code-chat-panel" aria-label="代码 AI 对话">
    <header class="chat-heading">
      <h2>AI 对话</h2>
      <button type="button" class="pane-heading-toggle" aria-label="收起 AI 对话" title="收起 AI 对话" aria-expanded="true" @click="emit('collapse')"><WorkbenchIcon class="right-pane-icon" name="panel"/></button>
    </header>
    <div class="chat-body">
      <div ref="list" class="chat-log" role="log" aria-label="对话记录" aria-live="off" @scroll="rememberScroll">
        <div v-if="!latest" class="chat-empty">
          <WorkbenchIcon class="empty-icon" name="chat"/>
          <p>{{ context ? '想了解这段代码的哪一部分？' : '打开代码文件即可提问' }}</p>
          <div v-if="context" class="chat-suggestions">
            <button type="button" @click="suggest('解释这个文件的主要逻辑。')">解释这个文件</button>
            <button type="button" @click="suggest('这段代码有哪些边界情况值得测试？')">找出边界情况</button>
          </div>
        </div>
        <article v-for="(turn, index) in session?.turns" :key="index" class="chat-turn">
          <p class="chat-question" aria-label="我的提问">{{ turn.question }}</p>
          <div class="chat-answer">
            <div class="chat-author"><WorkbenchIcon name="chat"/><strong>{{ serviceName }}</strong><span v-if="turn.state === 'working'" role="status">正在回复<span class="chat-pulse">…</span></span></div>
            <ChatMarkdown v-if="turn.reply" :text="turn.reply" @copy="copyText"/>
            <p v-if="turn.state === 'stopped'" class="chat-status">已停止生成</p>
            <p v-if="turn.error" class="chat-error" role="alert">{{ turn.error }}</p>
            <div v-if="turn.state !== 'working'" class="chat-tools">
              <button v-if="turn.reply" type="button" aria-label="复制回复" title="复制回复" @click="copyText(turn.reply)"><WorkbenchIcon name="copy"/></button>
              <button v-if="index === session.turns.length - 1 && hasKey" type="button" :aria-label="turn.error || turn.state !== 'done' ? '重试' : '重新生成'" title="使用当前代码重新生成" @click="regenerate">
                <WorkbenchIcon name="retry"/><span v-if="turn.error || turn.state !== 'done'">重试</span>
              </button>
              <details v-if="turn.usage" class="chat-usage"><summary>用量</summary>{{ describeUsage(turn.usage) }}</details>
            </div>
          </div>
        </article>
      </div>
      <button v-if="session?.follow === false" type="button" class="chat-latest" aria-label="回到最新回复" title="回到最新回复" @click="scrollToLatest"><WorkbenchIcon name="down"/></button>
      <span v-if="copyNotice" class="chat-notice" role="status">{{ copyNotice }}</span>
    </div>
    <form class="chat-composer" @submit.prevent="send">
      <p v-if="context" class="chat-file" :title="'随提问附上 ' + context.path">
        <WorkbenchIcon name="code"/><strong>{{ context.path }}</strong><small v-if="context.dirty">未保存</small>
      </p>
      <textarea ref="input" v-model="question" aria-label="向 AI 提问" maxlength="4000" rows="2" placeholder="询问当前代码…" :disabled="!context" @keydown.enter="onEnter"></textarea>
      <div class="chat-actions">
        <select :value="model" aria-label="对话模型" :title="model" @change="emit('update:model', $event.target.value)">
          <option v-for="option in models" :key="option.id" :value="option.id">{{ option.name || option.id }}</option>
        </select>
        <button v-if="generating" type="button" class="chat-send stop" aria-label="停止生成" title="停止生成" @click="stop"><WorkbenchIcon name="stop"/></button>
        <button v-else-if="hasKey" type="submit" class="chat-send" :disabled="!canSend" aria-label="发送" title="Enter 发送，Shift+Enter 换行"><WorkbenchIcon name="send"/></button>
        <button v-else type="button" class="chat-key" :title="'设置 ' + serviceName + ' API 密钥'" @click="emit('configure')">设置密钥</button>
      </div>
    </form>
  </section>
</template>

<style scoped>
.code-chat-panel { display: flex; flex: 1; flex-direction: column; min-width: 0; min-height: 0; height: 100%; background: #fff; color: var(--ink); }
.chat-heading { display: flex; flex: none; align-items: center; gap: 6px; padding: 6px 10px 5px 13px; border-bottom: 1px solid var(--line); }
.chat-heading h2 { margin: 0; font-size: 14px; font-weight: 600; }
.chat-body { position: relative; display: flex; flex: 1; min-height: 0; }
.chat-log { flex: 1; min-width: 0; min-height: 0; overflow-y: auto; overscroll-behavior: contain; overflow-anchor: none; overflow-wrap: anywhere; padding: 14px; font-size: 13px; }
.chat-empty { display: grid; min-height: 100%; align-content: center; justify-items: center; text-align: center; gap: 10px; }
.empty-icon { width: 32px; height: 32px; color: #567164; }
.chat-empty p { margin: 0; font-weight: 500; }
.chat-suggestions { display: flex; justify-content: center; flex-wrap: wrap; gap: 6px; }
.chat-suggestions button, .chat-key { border: 1px solid var(--line); border-radius: 7px; padding: 4px 8px; color: var(--ink); background: #fff; font-size: 12px; }
.chat-suggestions button:hover, .chat-key:hover { background: var(--soft); }
.chat-turn + .chat-turn { margin-top: 22px; }
.chat-question { margin: 0 0 14px auto; max-width: 91%; width: fit-content; padding: 8px 12px; border-radius: 13px 13px 4px 13px; background: #edf1ec; line-height: 1.5; white-space: pre-wrap; }
.chat-author, .chat-tools, .chat-tools button, .chat-file, .chat-actions { display: flex; align-items: center; gap: 6px; }
.chat-author, .chat-status, .chat-usage { color: var(--muted); font-size: 11px; }
.chat-author strong { font-size: 12px; color: var(--ink); font-weight: 600; }
.chat-author svg { width: 15px; height: 15px; color: #567164; }
.chat-status, .chat-error { margin: 5px 0; }
.chat-pulse { animation: pulse 1.5s ease-in-out infinite; }
@keyframes pulse { 50% { opacity: .35; } }
@media (prefers-reduced-motion: reduce) { .chat-pulse { animation: none; } }
.chat-tools { gap: 2px; align-items: flex-start; margin-top: 5px; }
.chat-tools button { flex: none; justify-content: center; min-width: 25px; min-height: 25px; border: 0; border-radius: 5px; padding: 3px 5px; background: transparent; color: var(--muted); font-size: 11px; }
.chat-tools button:hover { background: var(--soft); color: var(--ink); }
.chat-tools svg { width: 15px; height: 15px; }
.chat-usage { margin: 0 0 0 4px; padding: 4px 0; }
.chat-usage summary { width: fit-content; cursor: pointer; }
.chat-error { color: #93483c; font-size: 12px; }
.chat-latest, .chat-notice { position: absolute; bottom: 8px; left: 50%; transform: translateX(-50%); border: 1px solid var(--line); border-radius: 18px; padding: 5px; background: #fff; box-shadow: 0 2px 8px #202a2215; }
.chat-latest { display: grid; place-items: center; color: var(--ink); }
.chat-latest svg { width: 16px; height: 16px; }
.chat-notice { pointer-events: none; padding: 4px 10px; font-size: 12px; }
.chat-composer { flex: none; margin: 3px 10px 10px; padding: 8px 9px; border: 1px solid #d5d9d2; border-radius: 13px; background: #fff; }
.chat-composer:focus-within { border-color: #859d8e; }
.chat-file { width: fit-content; max-width: 100%; margin: 0; padding: 2px 6px; border-radius: 5px; background: var(--soft); color: var(--muted); font-size: 11px; }
.chat-file svg { flex: none; width: 13px; height: 13px; }
.chat-file strong { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; color: var(--ink); font: 11px/1.5 Consolas, monospace; }
.chat-file small { flex: none; color: #846235; font-size: 10px; }
.chat-composer textarea { display: block; width: 100%; margin: 5px 0; padding: 3px 0; border: 0; border-radius: 0; outline: 0; box-shadow: none; resize: none; min-height: 42px; max-height: min(24vh, 140px); background: transparent; color: var(--ink); font: inherit; font-size: 13px; line-height: 1.5; }
.chat-actions { justify-content: space-between; }
.chat-actions select { min-width: 0; max-width: 75%; padding: 3px; font-size: 11px; border: 0; background: transparent; color: var(--muted); }
.chat-send { display: grid; flex: none; place-items: center; width: 29px; height: 29px; border: 0; border-radius: 50%; padding: 0; background: #345d50; color: white; }
.chat-send svg { width: 18px; height: 18px; }
.chat-send.stop svg { fill: currentColor; }
.chat-send:disabled { background: #ebede9; color: #777b75; opacity: 1; }
</style>
