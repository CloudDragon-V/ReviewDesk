<script setup>
import { computed } from 'vue'
import { renderChatReply } from '../utils.js'

const props = defineProps({ text: { type: String, required: true } })
const emit = defineEmits(['copy'])
const html = computed(() => renderChatReply(props.text))

function onClick(event) {
  const button = event.target.closest('button[data-copy-code]')
  if (button) emit('copy', button.closest('.chat-code-block').querySelector('code').textContent)
}
</script>

<template>
  <div class="chat-markdown" @click="onClick" v-html="html"></div>
</template>

<style scoped>
.chat-markdown { line-height: 1.72; overflow-wrap: anywhere; }
.chat-markdown :deep(p), .chat-markdown :deep(ul), .chat-markdown :deep(ol) { margin: .55em 0; }
.chat-markdown :deep(ul), .chat-markdown :deep(ol) { padding-left: 1.55em; }
.chat-markdown :deep(h1), .chat-markdown :deep(h2), .chat-markdown :deep(h3) { margin: .85em 0 .35em; font-size: 1.1em; }
.chat-markdown :deep(blockquote) { margin: .6em 0; padding-left: .75em; border-left: 3px solid var(--line); color: var(--muted); }
.chat-markdown :deep(table) { display: block; overflow-x: auto; border-collapse: collapse; }
.chat-markdown :deep(th), .chat-markdown :deep(td) { padding: 3px 7px; border: 1px solid var(--line); }
.chat-markdown :deep(code) { font: .93em/1.55 Consolas, monospace; }
.chat-markdown :deep(:not(pre) > code) { padding: 1px 4px; border-radius: 4px; background: var(--soft); }
.chat-markdown :deep(.chat-code-block) { margin: .65em 0; border: 1px solid var(--line); border-radius: 8px; overflow: hidden; background: var(--soft); }
.chat-markdown :deep(.chat-code-header) { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 3px 9px; border-bottom: 1px solid var(--line); font-size: 11px; color: var(--muted); }
.chat-markdown :deep(.chat-code-header span) { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.chat-markdown :deep(.chat-code-header button) { flex: none; padding: 2px 4px; border: 0; border-radius: 4px; background: transparent; color: var(--muted); font: inherit; }
.chat-markdown :deep(.chat-code-header button:hover) { background: var(--line); color: var(--ink); }
.chat-markdown :deep(pre) { margin: 0; padding: 9px; overflow-x: auto; white-space: pre; }
</style>
