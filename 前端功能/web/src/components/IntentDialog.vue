<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { formatIntentBlock } from '../natural-intent.js'

const props = defineProps({ target: { type: Object, required: true }, busy: Boolean, error: String })
const emit = defineEmits(['close', 'submit'])
const dialog = ref(null), input = ref(null)
const description = ref(props.target.description || '')
const creating = computed(() => ['new', 'first'].includes(props.target.kind))
const repairing = computed(() => ['repair', 'diagnostic', 'acceptance'].includes(props.target.kind))
const preview = computed(() => {
  try { return { block: formatIntentBlock(description.value, props.target.reference) } }
  catch (reason) { return { error: reason.message } }
})
function submit() {
  if (!props.busy && preview.value.block) emit('submit', preview.value.block)
}
function close() { if (!props.busy) emit('close') }
onMounted(() => { dialog.value.showModal(); input.value.focus() })
onBeforeUnmount(() => dialog.value?.close())
</script>

<template>
  <dialog ref="dialog" class="intent-dialog" aria-labelledby="intent-title" @cancel.prevent="close" @keydown.esc.stop.prevent="close">
    <form @submit.prevent="submit">
      <header>
        <h2 id="intent-title">{{ creating ? '用中文创建程序' : repairing ? '写修复需求' : target.reference ? '继续修改这条需求' : '写需求' }}</h2>
        <button type="button" class="text-button" aria-label="关闭需求输入" :disabled="busy" @click="close">×</button>
      </header>
      <p v-if="target.reference">原需求摘录「{{ target.reference }}」<br>请填写这次要修改的内容。确认后摘录会随新需求一起写入 {{ target.path }} 草稿。</p>
      <p v-else-if="target.kind === 'acceptance'">请核对验收输入、预期和实际结果，删除敏感内容后再插入。已确认用例保持不变。</p>
      <p v-else-if="target.kind === 'diagnostic'">根据当前版本的自动审查结果起草。请核对问题和建议，删除不需要的内容后再插入。</p>
      <p v-else-if="repairing">已从运行结果提取脱敏摘要，未复制报错原文、路径、参数或输入。请核对并补充期望行为，避免填写密钥。</p>
      <p v-else>用自己的话描述输入、处理规则和期望结果。每行会自动转成 Python 注释。</p>
      <textarea ref="input" v-model="description" rows="5" aria-label="需求描述" :disabled="busy"
        placeholder="例如，输入一组用逗号分隔的成绩，输出平均分和最高分。遇到无效成绩时提示重新输入。" />
      <h3>需求预览 · {{ target.path }}</h3>
      <pre class="intent-preview">{{ preview.block || '填写描述后，这里将显示要写入的需求块。' }}</pre>
      <p v-if="creating">{{ target.kind === 'first' ? '在当前项目创建 main.py' : '在工作台新建独立项目和 main.py，保留原有草稿' }}，然后预览生成范围和费用。确认前不会调用模型或运行代码。</p>
      <p v-else>{{ repairing || target.reference ? '追加到当前文件末尾' : '在光标所在行插入，保留原有代码' }}。只修改草稿，可撤销，不自动保存或发送。</p>
      <p v-if="preview.error || error" class="intent-error" role="alert">{{ preview.error || error }}</p>
      <footer>
        <button type="button" class="button" :disabled="busy" @click="close">取消</button>
        <button type="submit" class="button primary intent-submit" :disabled="busy || !preview.block">
          {{ busy ? '处理中…' : creating ? '创建并预览' : '插入需求' }}
        </button>
      </footer>
    </form>
  </dialog>
</template>

<style scoped>
.intent-dialog { width: min(560px, calc(100vw - 44px)); padding: 22px 24px; border: 1px solid #d8e2d3; border-radius: 14px; color: #394d35; box-shadow: 0 16px 60px #25381e33; }
.intent-dialog::backdrop { background: #17241566; }
header, footer { display: flex; align-items: center; gap: 10px; }
header { justify-content: space-between; }
header button { font-size: 22px; }
footer { justify-content: flex-end; margin-top: 20px; }
h2 { font-size: 19px; margin: 0; }
h3, p { margin: 13px 0 9px; font-size: 13px; line-height: 1.7; overflow-wrap: anywhere; }
p { color: #697c60; }
.intent-dialog textarea, pre { width: 100%; box-sizing: border-box; margin: 0; padding: 12px; border: 1px solid #d7e2d0; border-radius: 7px; }
.intent-dialog textarea { resize: vertical; min-height: 90px; font-family: inherit; font-size: 14px; line-height: 1.6; }
pre { white-space: pre-wrap; overflow-wrap: anywhere; max-height: 160px; overflow: auto; background: #f5f9f2; font: 13px/1.6 Consolas, 'Microsoft YaHei', monospace; }
.intent-error { color: #a04736; }
</style>
