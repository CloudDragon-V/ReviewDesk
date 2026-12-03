<script setup>
import { computed } from 'vue'
import { displayDate, describeJobUsage } from '../utils.js'
const props = defineProps({ jobs: { type: Array, default: () => [] }, busy: { type: Boolean, default: false }, working: Boolean, error: { type: String, default: '' }, embedded: Boolean })
const emit = defineEmits(['refresh', 'open', 'track', 'cancel', 'recover'])
const attention = computed(() => props.jobs.filter(job => ['failed', 'interrupted'].includes(job.status)).length)
const kindNames = { create_project: '新建项目', git_import: 'Git 变更导入', import: '项目导入', manual: '说明书生成', review: '代码审查', rewrite: '搜索词改写' }
function jobTitle(job) {
  if (job.result?.added_paths?.length) return '添加项目文件'
  if (job.result?.removed_paths?.length) return '删除项目文件'
  return kindNames[job.kind] || '后台任务'
}
const statusNames = { queued: '等待处理', running: '处理中', succeeded: '已完成', failed: '失败', interrupted: '已中断', cancelled: '已取消' }
const stageNames = { queued: '等待处理', started: '开始处理', preparing: '准备范围与证据', analyzing: '核对源码、需求和方向', analysis: '本地分析', local_analysis: '本地分析', model: '等待模型', model_request: '等待模型', submitted: '请求已发送', result_ready: '已保留完整审查结果', saving_report: '保存报告', report_saved: '报告已保存', recovering: '恢复保存', saving: '保存报告', save_review: '保存报告', complete: '完成', completed: '完成', failed: '处理失败', interrupted: '处理中断', cancelled: '已取消排队' }
</script>

<template>
  <details class="job-history" :class="{ embedded }" :open="embedded" @toggle="event => { if (event.target.open) emit('refresh') }">
    <summary>近期任务 <span v-if="attention">· {{ attention }} 条失败 / 中断</span></summary>
    <div class="job-history-tools"><p>显示最近 20 条任务及处理结果。</p><button class="text-button" :disabled="busy" @click="emit('refresh')">{{ busy ? '正在刷新…' : '刷新任务记录' }}</button></div>
    <p v-if="error" class="notice error" role="alert">{{ error }}</p>
    <p v-else-if="!jobs.length" class="inline-note">{{ busy ? '正在读取记录…' : '还没有保存的任务记录。' }}</p>
    <ol v-else class="job-history-list">
      <li v-for="job in jobs" :key="job.id">
        <div class="job-history-heading"><strong>{{ jobTitle(job) }}</strong><span class="badge" :class="{ green: job.status === 'succeeded', amber: ['failed', 'interrupted'].includes(job.status) }">{{ statusNames[job.status] || job.status }}</span><time :datetime="job.updated_at || job.created_at">{{ displayDate(job.updated_at || job.created_at) }}</time></div>
        <p>{{ job.message }}</p>
        <p v-if="job.stage" class="field-help">当前阶段：{{ stageNames[job.stage] || '处理任务中，详见阶段记录' }}</p>
        <p v-if="job.error" class="job-history-error">{{ job.error }}</p>
        <p v-if="job.result?.export_status === 'failed'" class="job-history-error">报告正文已保留，生成时自动导出失败；请打开对应版本的说明书查看当前保存状态，必要时重试或下载。</p>
        <p class="job-history-usage">{{ describeJobUsage(job) }}</p>
        <details v-if="job.events?.length"><summary>处理过程</summary><ol class="job-events"><li v-for="(event, index) in job.events" :key="index"><time>{{ displayDate(event.created_at) }}</time> · {{ event.message || stageNames[event.stage] || event.stage }}</li></ol></details>
        <div v-if="job.recovery_action === 'save_review'" class="notice neutral"><p>已有审查结果可恢复保存；此操作不重新发送模型请求。</p><button class="button" :disabled="working || busy" @click="emit('recover', job)">仅恢复保存报告</button></div>
        <div class="button-row"><button v-if="job.status === 'succeeded' && (job.result?.review_id || job.result?.manual_id || job.result?.revision_id || job.result?.groups)" class="text-button" :disabled="working" @click="emit('open', job)">打开任务结果 →</button><button v-if="['queued', 'running'].includes(job.status)" class="text-button" :disabled="working" @click="emit('track', job)">跟踪进度</button><button v-if="job.status === 'queued'" class="text-button" :disabled="busy" @click="emit('cancel', job)">取消排队</button></div>
        <small>任务 {{ String(job.id).slice(0, 8) }}</small>
      </li>
    </ol>
  </details>
</template>
