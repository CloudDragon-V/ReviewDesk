<script setup>
import { describeUsage } from '../utils.js'
defineProps({
  results: Array, groups: Array, usage: Object, busy: Boolean, searching: Boolean,
  selected: Array, ready: Boolean
})
const query = defineModel('query', { type: String })
const strategy = defineModel('strategy', { type: String })
const emit = defineEmits(['search', 'rewrite', 'toggle', 'locate', 'use'])
</script>

<template>
  <div class="section-intro"><h2>带着问题，在代码证据里找答案</h2><p>先在当前版本中找源码，再勾选要交给模型核查的片段。</p></div>
  <form class="card search-form" @submit.prevent="emit('search')">
    <label>你想了解什么？
      <div class="search-input-row"><input v-model="query" type="search" maxlength="2000" :disabled="busy" placeholder="例如：修改订单后，金额保存在哪里？" aria-label="知识库查询">
        <button class="button primary" :disabled="busy || searching || !query.trim()">检索代码证据</button></div>
    </label>
    <div class="search-options"><label><input v-model="strategy" type="radio" value="hybrid"> 组合检索</label><label><input v-model="strategy" type="radio" value="keyword"> 关键词检索</label></div>
    <div class="button-row"><button type="button" class="button" :disabled="busy || searching || !query.trim()" @click="emit('rewrite')">用 AI 补充搜索词</button><small>本地检索免费。补充词只发送问题，先预览费用。</small></div>
    <p v-if="groups?.length">本次补充词 · {{ groups.join(' ／ ') }}</p><small v-if="usage">{{ describeUsage(usage) }}</small>
  </form>
  <div v-if="results !== null" class="results-heading">找到 {{ results?.length || 0 }} 条相关代码片段</div>
  <div v-if="results?.length" class="card">
    <p>已选 {{ selected.length }} 个片段，可继续审查或生成说明。</p>
    <div class="button-row">
      <button class="button primary" :disabled="busy || searching || !ready || !selected.length" @click="emit('use','review')">用这些源码核查</button>
      <button class="button" :disabled="busy || searching || !ready || !selected.length" @click="emit('use','manual')">用这些源码生成说明</button>
    </div>
  </div>
  <section v-for="result in results || []" :key="result.id" class="card search-result">
    <div class="card-heading"><div><label><input type="checkbox" :checked="selected.includes(result.id)" @change="emit('toggle',result.id)"> 证据 {{ result.rank }} · {{ result.path }}</label><h3>{{ result.name }}</h3></div>
      <button class="text-button" @click="emit('locate', result.path, result.start_line, result.end_line)">L{{ result.start_line }}–{{ result.end_line }} ↗</button></div>
    <p class="retrieval-reason">{{ result.reason }}</p><pre class="snippet">{{ result.content }}</pre>
  </section>
  <p v-if="results?.length === 0" class="card">当前版本没有找到相关片段。可以换个问法或使用代码里的标识符。</p>
</template>
