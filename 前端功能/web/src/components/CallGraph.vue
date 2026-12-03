<script setup>
import { computed, ref, useId, watch } from 'vue'
import { indexCalls, symbolName, symbolKind, symbolLocation, clipLabel, matchGraphSymbols, defaultGraphFocus, graphNeighborhood, focusedGraph, graphPage, callLocation, relationLines } from '../call-graph.js'
const props = defineProps({ program: { type: Object, required: true }, selected: { type: String, default: '' } })
const emit = defineEmits(['select', 'locate'])
const search = ref(''), file = ref(''), localFocus = ref(''), leftPage = ref(0), rightPage = ref(0), sitePage = ref(0), relationKey = ref(''), zoom = ref(1)
const markerId = `call-arrow-${useId().replace(/[^a-zA-Z0-9_-]/g, '')}`
const index = computed(() => indexCalls(props.program))
const focused = computed(() => defaultGraphFocus(index.value, props.program, localFocus.value || props.selected))
const matches = computed(() => matchGraphSymbols(index.value, search.value, file.value))
const choices = computed(() => matches.value.slice(0, 200))
const files = computed(() => [...new Set(index.value.symbols.map(symbol => symbol.path))].sort())
const neighborhood = computed(() => graphNeighborhood(index.value, focused.value?.id))
const graph = computed(() => focusedGraph(neighborhood.value, leftPage.value, rightPage.value))
const relations = computed(() => [...neighborhood.value.incoming, ...neighborhood.value.outgoing, ...(neighborhood.value.self ? [neighborhood.value.self] : [])])
const activeRelation = computed(() => relations.value.find(relation => relation.key === relationKey.value))
const sites = computed(() => graphPage(activeRelation.value?.calls || [], sitePage.value, 6))
watch(() => props.selected, value => { if (index.value.byId.has(value)) localFocus.value = value })
watch(() => focused.value?.id, () => { leftPage.value = 0; rightPage.value = 0; relationKey.value = ''; sitePage.value = 0 })
function focusSymbol(symbol) { if (symbol && index.value.byId.has(symbol.id)) { localFocus.value = symbol.id; emit('select', symbol) } }
function chooseFocus(event) { focusSymbol(index.value.byId.get(event.target.value)) }
function activateRelation(relation, navigate = true) { relationKey.value = relation.key; sitePage.value = 0; if (navigate) locateCall(relation.calls[0]) }
function locateCall(call) { const location = callLocation(call); if (location) emit('locate', location.path, location.line, location.line) }
function locateDefinition() { const symbol = focused.value; if (symbol?.path && symbol.start_line) emit('locate', symbol.path, symbol.start_line, symbol.end_line || symbol.start_line) }
function changePage(side, delta) { if (side === 'incoming') leftPage.value = graph.value.left.page + delta; else rightPage.value = graph.value.right.page + delta; relationKey.value = ''; sitePage.value = 0 }
function visitNode(node) { if (node.relation.symbol) focusSymbol(node.relation.symbol); else activateRelation(node.relation, false) }
function nodeLabel(node) { return `${node.relation.direction === 'incoming' ? '查看调用方' : node.relation.confirmed ? '查看被调用方' : '查看未确认目标'} ${node.relation.name}，${node.relation.symbol ? symbolLocation(node.relation.symbol) : '没有确定的项目内定义'}` }
function edgeLabel(relation) { return `${relation.direction === 'self' ? '自调用' : relation.direction === 'incoming' ? `${relation.name} 调用 ${symbolName(focused.value)}` : `${symbolName(focused.value)} 调用 ${relation.name}`}，${relation.calls.length} 处调用点，${relationLines(relation)}` }
function edgeWidth(relation) { return relation.direction === 'self' ? 132 : Math.min(74, Math.max(44, relationLines(relation).length * 5 + 12)) }
</script>
<template>
  <section class="card call-map" aria-label="函数调用关系">
    <header class="cg-heading"><div><span class="eyebrow">调用方 → 被调用方</span><h2>谁调用谁？</h2><p>围绕一个函数看直接调用。点击节点继续追踪，点击连线上的行号查看调用位置。</p></div><span class="cg-static">静态调用关系</span></header>
    <div class="cg-tools">
      <label>查找函数<input v-model="search" type="search" placeholder="函数名、作用域或文件" aria-label="查找调用图节点"></label>
      <label>查找范围<select v-model="file" aria-label="筛选调用图文件"><option value="">全部文件</option><option v-for="path in files" :key="path" :value="path">{{ path }}</option></select></label>
      <label class="cg-focus-picker">当前查看<select :value="focused?.id || ''" aria-label="选择当前函数" :disabled="!index.symbols.length" @change="chooseFocus"><option v-if="!focused" value="">没有代码单元</option><option v-if="focused && !choices.some(item => item.id === focused.id)" :value="focused.id">当前：{{ symbolName(focused) }} · {{ symbolLocation(focused) }}</option><option v-for="symbol in choices" :key="symbol.id" :value="symbol.id">{{ symbolName(symbol) }} · {{ symbolLocation(symbol) }}</option></select></label>
    </div>
    <p v-if="search || file" class="cg-filter-status" role="status">找到 {{ matches.length }} 个代码单元{{ matches.length > 200 ? '，选择器显示前 200 个，请继续缩小范围' : '' }}。筛选用于选择当前函数，图中仍保留它跨文件的直接关系。</p>
    <template v-if="focused">
      <div class="cg-focus-summary"><div><strong>{{ symbolName(focused) }}</strong><span>{{ symbolKind(focused) }} · {{ symbolLocation(focused) }}</span></div><button type="button" class="text-button" @click="locateDefinition">定位定义 ↗</button></div>
      <div class="cg-canvas" tabindex="0" aria-label="可滚动的直接调用关系图">
        <svg :width="graph.width * zoom" :height="graph.height * zoom" :style="{ width: `${zoom * 100}%`, minWidth: `${900 * zoom}px`, maxWidth: `${1000 * zoom}px` }" :viewBox="`0 0 ${graph.width} ${graph.height}`" role="group" :aria-label="`${symbolName(focused)} 的调用方和被调用方`">
          <defs><marker :id="markerId" markerWidth="9" markerHeight="9" refX="8" refY="4.5" orient="auto" markerUnits="userSpaceOnUse"><path d="M0,0 L9,4.5 L0,9 z" fill="context-stroke"/></marker></defs>
          <text x="148" y="30" text-anchor="middle" class="cg-lane-title">谁调用它 · {{ neighborhood.incoming.length }}</text><text x="500" y="30" text-anchor="middle" class="cg-lane-title">当前{{ symbolKind(focused) }}</text><text x="852" y="30" text-anchor="middle" class="cg-lane-title">它调用谁 · {{ neighborhood.outgoing.length }}</text>
          <path v-for="edge in [...graph.edges, ...(graph.self ? [graph.self] : [])]" :key="edge.relation.key" :d="edge.d" class="cg-edge" :class="{ uncertain: !edge.relation.confirmed, chosen: relationKey === edge.relation.key }" fill="none" :marker-end="`url(#${markerId})`"/>
          <g v-for="node in graph.nodes" :key="node.relation.key" class="cg-node" :class="{ uncertain: !node.relation.confirmed }" role="button" tabindex="0" :aria-label="nodeLabel(node)" @click="visitNode(node)" @keydown.enter="visitNode(node)" @keydown.space.prevent="visitNode(node)">
            <rect :x="node.x" :y="node.y" :width="node.width" :height="node.height" rx="8"/><text :x="node.x + 13" :y="node.y + 23" class="cg-node-name">{{ clipLabel(node.relation.name, 31) }}</text><text :x="node.x + 13" :y="node.y + 44" class="cg-node-path">{{ node.relation.symbol ? clipLabel(node.relation.symbol.path, 35) : '目标未确认 · 不建立项目内连线' }}</text><text :x="node.x + 13" :y="node.y + 65" class="cg-node-meta">{{ node.relation.symbol ? `定义 L${node.relation.symbol.start_line} · ${symbolKind(node.relation.symbol)}` : '内置 / 外部 / 动态，需查看调用点' }}<tspan :x="node.x + node.width - 13" text-anchor="end">{{ node.relation.calls.length }} 处</tspan></text><title>{{ node.relation.name }} · {{ node.relation.symbol ? symbolLocation(node.relation.symbol) : node.relation.calls[0].resolution }}</title>
          </g>
          <g class="cg-node cg-current" role="group" :aria-label="`当前${symbolKind(focused)} ${symbolName(focused)}，${symbolLocation(focused)}`">
            <rect :x="graph.center.x" :y="graph.center.y" :width="graph.center.width" :height="graph.center.height" rx="8"/><text :x="graph.center.x + 13" :y="graph.center.y + 23" class="cg-node-name">{{ clipLabel(symbolName(focused), 31) }}</text><text :x="graph.center.x + 13" :y="graph.center.y + 44" class="cg-node-path">{{ clipLabel(focused.path, 35) }}</text><text :x="graph.center.x + 13" :y="graph.center.y + 65" class="cg-node-meta">{{ symbolKind(focused) }} · 定义 L{{ focused.start_line }} <tspan :x="graph.center.x + graph.center.width - 13" text-anchor="end">当前</tspan></text><title>{{ symbolName(focused) }} · {{ symbolLocation(focused) }}</title>
          </g>
          <g v-for="edge in [...graph.edges, ...(graph.self ? [graph.self] : [])]" :key="'label-' + edge.relation.key" class="cg-edge-label" :class="{ chosen: relationKey === edge.relation.key }" role="button" tabindex="0" :aria-label="edgeLabel(edge.relation)" :aria-pressed="relationKey === edge.relation.key" @click="activateRelation(edge.relation)" @keydown.enter="activateRelation(edge.relation)" @keydown.space.prevent="activateRelation(edge.relation)">
            <rect :x="edge.labelX - edgeWidth(edge.relation) / 2" :y="edge.labelY - 12" :width="edgeWidth(edge.relation)" height="24" rx="5"/><text :x="edge.labelX" :y="edge.labelY + 4" text-anchor="middle">{{ edge.relation.direction === 'self' ? '自调用 · ' : '' }}{{ relationLines(edge.relation) }}</text><title>{{ edgeLabel(edge.relation) }}</title>
          </g>
          <text v-if="!graph.left.total" x="148" y="111" text-anchor="middle" class="cg-empty-label">未找到其他项目内调用方</text><text v-if="!graph.right.total" x="852" y="111" text-anchor="middle" class="cg-empty-label">未发现其他直接调用</text>
        </svg>
      </div>
      <div class="cg-graph-controls">
        <div class="cg-pager"><span>调用方 {{ graph.left.page + 1 }}/{{ graph.left.pages }} 页</span><button type="button" :disabled="!graph.left.page" aria-label="上一页调用方" @click="changePage('incoming', -1)">←</button><button type="button" :disabled="graph.left.page + 1 >= graph.left.pages" aria-label="下一页调用方" @click="changePage('incoming', 1)">→</button></div>
        <div class="cg-zoom"><button type="button" aria-label="缩小调用关系图" :disabled="zoom <= .7" @click="zoom = Math.max(.7, zoom - .1)">−</button><button type="button" aria-label="恢复调用关系图大小" @click="zoom = 1">{{ Math.round(zoom * 100) }}%</button><button type="button" aria-label="放大调用关系图" :disabled="zoom >= 1.4" @click="zoom = Math.min(1.4, zoom + .1)">＋</button></div>
        <div class="cg-pager"><span>被调用方 {{ graph.right.page + 1 }}/{{ graph.right.pages }} 页</span><button type="button" :disabled="!graph.right.page" aria-label="上一页被调用方" @click="changePage('outgoing', -1)">←</button><button type="button" :disabled="graph.right.page + 1 >= graph.right.pages" aria-label="下一页被调用方" @click="changePage('outgoing', 1)">→</button></div>
      </div>
      <p class="cg-legend"><span><i></i> 已关联项目内定义</span><span><i class="uncertain"></i> 目标未确认（{{ neighborhood.unresolvedCount }} 处）</span><span>基于当前保存版本，不表示运行时顺序。</span></p>
      <section v-if="activeRelation" class="cg-details" aria-label="所选关系的调用点">
        <header><div><h3>{{ activeRelation.direction === 'self' ? '自调用' : activeRelation.direction === 'incoming' ? '谁调用它' : '它调用谁' }}</h3><p><strong>{{ activeRelation.direction === 'incoming' ? activeRelation.name : symbolName(focused) }}</strong><span aria-hidden="true"> → </span><strong>{{ activeRelation.direction === 'incoming' ? symbolName(focused) : activeRelation.name }}</strong><span class="cg-resolution">{{ activeRelation.confirmed ? '已关联项目内定义' : '目标未确认' }}</span></p></div><button type="button" class="text-button" aria-label="收起调用点详情" @click="relationKey = ''">收起</button></header>
        <ol class="cg-call-sites"><li v-for="call in sites.items" :key="call.key"><div class="cg-site-heading"><button type="button" class="cg-location" :disabled="!callLocation(call)" :aria-label="`定位调用点 ${call.path} 第 ${call.line} 行`" @click="locateCall(call)">{{ call.path }}:L{{ call.line }} ↗</button><span>{{ call.confirmed ? '项目内目标' : '目标未确认' }}</span></div><code>{{ call.expression || `${call.callee || '?'}(${(call.arguments || []).join(', ')})` }}</code><p v-if="call.condition" class="cg-condition">条件：{{ call.condition }}</p><p class="cg-reason">{{ call.resolution }}</p></li></ol>
        <div v-if="sites.pages > 1" class="cg-sites-pages"><span>共 {{ sites.total }} 处调用，当前第 {{ sites.page + 1 }}/{{ sites.pages }} 页</span><button type="button" :disabled="!sites.page" @click="sitePage = sites.page - 1">上一页调用点</button><button type="button" :disabled="sites.page + 1 >= sites.pages" @click="sitePage = sites.page + 1">下一页调用点</button></div>
      </section>
      <p v-else class="cg-detail-hint">点击连线上的 L 行号定位首个调用点，并展开该关系的全部调用位置和条件。自调用单独显示为回环。</p>
    </template><p v-else class="cg-empty">当前快照还没有可展示的代码单元。</p>
  </section>
</template>
<style scoped src="./call-graph.css"></style>
