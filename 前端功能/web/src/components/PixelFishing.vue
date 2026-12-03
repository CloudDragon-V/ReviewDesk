<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { catalog, drawCatch, qualities, recordCatch } from '../fishing.js'
import { createFishingMusic } from '../fishing-music.js'
import CatchSprite from './CatchSprite.vue'
import FishingPond from './FishingPond.vue'

const props = defineProps({ api: { type: Function, required: true } })
const opened = ref(false)
const view = ref('pond')
const dock = ref(null)
const closeButton = ref(null)
const busy = ref(false)
const loaded = ref(false)
const message = ref('')
const revision = ref(0)
const state = ref({ biteAt: null, records: {}, lastCatch: null })
const now = ref(Date.now())
const qualityFilter = ref('')
const caughtOnly = ref(false)
const selectedId = ref('')
const motion = ref('idle')
const musicState = ref({ muted: false, volume: .25, playing: false, blocked: false })
const music = createFishingMusic({ onChange: value => { musicState.value = value } })
musicState.value = music.snapshot()
let motionTimer
onUnmounted(() => { clearTimeout(motionTimer); music.dispose() })
const qualityMap = Object.fromEntries(qualities.map(quality => [quality.id, quality]))
const phase = computed(() => state.value.biteAt === null ? 'idle' : now.value >= state.value.biteAt ? 'ready' : 'waiting')
const last = computed(() => catalog.find(item => item.id === state.value.lastCatch?.id))
const discovered = computed(() => Object.keys(state.value.records).length)
const entries = computed(() => catalog.filter(item =>
  (!qualityFilter.value || item.quality === qualityFilter.value) && (!caughtOnly.value || state.value.records[item.id])))
const selected = computed(() => entries.value.find(item => item.id === selectedId.value))
const headings = { idle: '水面很静', waiting: '浮漂在水面上', ready: '鱼咬钩了' }
const hints = { idle: '握好鱼竿，朝水面抛一竿。', waiting: '鱼线已经抛出，等浮漂动起来。', ready: '握紧鱼竿，随时可以收线。' }

// Only schedule the bite; there is no game loop running beside the editor.
watch(() => state.value.biteAt, (deadline, _, onCleanup) => {
  now.value = Date.now()
  if (deadline > now.value) {
    const timer = setTimeout(() => { now.value = Date.now() }, deadline - now.value)
    onCleanup(() => clearTimeout(timer))
  }
})

async function sync(nextState) {
  if (busy.value) return
  busy.value = true
  message.value = ''
  try {
    const options = nextState && { method: 'POST', body: JSON.stringify({ revision: revision.value, state: nextState }) }
    const response = await props.api('/fishing', options)
    state.value = response.state
    revision.value = response.revision
    now.value = Date.now()
    loaded.value = true
    if (response.conflict) message.value = '另一个窗口刚刚动过鱼竿，已同步最新进度。'
    return !response.conflict
  } catch {
    loaded.value = false
    message.value = '暂时连不上本机鱼塘，请重新读取进度。'
  } finally {
    busy.value = false
  }
}

onMounted(() => sync())
async function expand() {
  opened.value = true
  music.open()
  sync()
  await nextTick()
  closeButton.value?.focus({ preventScroll: true })
}
async function collapse() {
  music.close()
  clearTimeout(motionTimer)
  motion.value = 'idle'
  opened.value = false
  await nextTick()
  dock.value?.focus({ preventScroll: true })
}
async function fish() {
  if (busy.value || motion.value !== 'idle') return
  if (!loaded.value) return sync()
  if (phase.value === 'idle') {
    const biteAt = Date.now() + 15_000 + Math.floor(Math.random() * 20_001)
    if (await sync({ ...state.value, biteAt })) playMotion('casting')
    return
  }
  if (phase.value === 'ready') {
    const caught = drawCatch()
    if (await sync({ biteAt: null, lastCatch: caught, records: recordCatch(state.value.records, caught) })) playMotion('reeling')
  }
}

function playMotion(action) {
  // Animation is feedback after a confirmed save, never the source of a catch.
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return
  clearTimeout(motionTimer)
  motion.value = action
  motionTimer = setTimeout(() => { motion.value = 'idle' }, action === 'casting' ? 1000 : 700)
}
</script>

<template>
  <aside class="fishing" aria-label="像素鱼塘">
    <button v-if="!opened" ref="dock" type="button" class="pond-dock" aria-label="打开像素鱼塘" :aria-expanded="false" @click="expand">
      <span class="dock-stamp"><CatchSprite /></span><span>{{ phase === 'ready' ? '鱼咬钩了' : '像素鱼塘' }}</span>
    </button>
    <section v-else class="pond-panel" @keydown.esc.stop="collapse">
      <header class="pond-header">
        <span class="pond-emblem"><CatchSprite color="#8bc19f" /></span>
        <div><small>CREEK JOURNAL</small><h2>像素鱼塘</h2></div>
        <button ref="closeButton" class="fold" type="button" aria-label="收起鱼塘" title="收起鱼塘" @click="collapse">−</button>
      </header>
      <div class="pond-music" aria-label="鱼塘配乐">
        <button type="button" class="music-toggle" :aria-label="musicState.muted ? '开启鱼塘配乐' : '静音鱼塘配乐'" :aria-pressed="musicState.muted" @click="music.setMuted(!musicState.muted)"><span aria-hidden="true">♪</span> {{ musicState.muted ? '已静音' : '配乐' }}</button>
        <label>音量 <input type="range" aria-label="鱼塘配乐音量" min="0" max="100" step="5" :value="Math.round(musicState.volume * 100)" @input="music.setVolume(Number($event.target.value) / 100)"></label>
        <span class="music-volume">{{ Math.round(musicState.volume * 100) }}%</span>
        <button v-if="musicState.blocked" type="button" class="music-retry" @click="music.retry()">点此开启配乐</button>
      </div>
      <nav class="pond-nav" aria-label="鱼塘视图">
        <button type="button" :aria-pressed="view === 'pond'" aria-label="返回池边" @click="view = 'pond'">池边</button>
        <button type="button" :aria-pressed="view === 'book'" aria-label="打开渔获图鉴" @click="view = 'book'">渔获图鉴 <span>{{ discovered }}/{{ catalog.length }}</span></button>
      </nav>
      <p v-if="message" class="pond-message" role="status">{{ message }}</p>
      <template v-if="view === 'pond'">
        <div class="pond-scene">
          <FishingPond :phase="phase" :motion="motion" />
          <span class="pond-scene-caption" aria-hidden="true"><i></i>林间池塘 · 晨光</span>
        </div>
        <div class="pond-action">
          <div><h3>{{ headings[phase] }}</h3><p>{{ hints[phase] }}</p></div>
          <button type="button" class="rod-button" :disabled="busy || motion !== 'idle' || (loaded && phase === 'waiting')" @click="fish">{{
            !loaded && !busy ? '重新读取' : phase === 'idle' ? '抛竿' : phase === 'ready' ? '收竿' : '等鱼中'
          }}</button>
        </div>
        <div v-if="last" class="catch-slip">
          <div class="catch-picture"><CatchSprite :item-id="last.id" :sprite="last.sprite" :color="last.color" /></div>
          <div class="catch-copy"><small>{{ state.records[last.id].count === 1 ? '初次发现' : '最近渔获' }} · {{ qualityMap[last.quality].name }}</small>
            <b>{{ last.name }} <span>{{ state.lastCatch.size }} cm</span></b>
            <p>{{ last.note }}</p>
          </div>
        </div>
        <div v-else class="pond-foot"><span>岸边手记</span><span>你的第一份渔获会记在这里。</span></div>
      </template>
      <div v-else class="catch-book">
        <div class="book-title"><h3>渔获图鉴</h3><span>{{ discovered }} / {{ catalog.length }} 种已发现</span></div>
        <div class="quality-filters" aria-label="按品质筛选">
          <button type="button" :aria-pressed="!qualityFilter" @click="qualityFilter = ''">全部</button>
          <button v-for="q in qualities" :key="q.id" type="button" :aria-pressed="qualityFilter === q.id" @click="qualityFilter = q.id"><i :style="{background:q.color}"></i>{{ q.name }}</button>
        </div>
        <label class="discovered-toggle"><input v-model="caughtOnly" type="checkbox">只看已发现</label>
        <p v-if="selected" class="book-note" role="status"><b>{{ selected.name }}</b>　{{ selected.note }}</p>
        <ul v-if="entries.length" class="catch-entries" aria-label="图鉴条目">
          <li v-for="item in entries" :key="item.id" class="catch-entry" :class="{ locked: !state.records[item.id] }">
            <div class="entry-top"><span>{{ qualityMap[item.quality].name }}</span><i :style="{background:qualityMap[item.quality].color}"></i></div>
            <template v-if="state.records[item.id]">
              <div class="entry-sprite"><CatchSprite :item-id="item.id" :sprite="item.sprite" :color="item.color" /></div>
              <b>{{ item.name }}</b><small>{{ item.category }} · {{ state.records[item.id].count }} 次</small>
              <small>纪录 {{ state.records[item.id].best }} cm</small>
              <button type="button" class="read-note" :aria-label="'读' + item.name + '的札记'" :aria-expanded="selectedId === item.id" @click="selectedId = selectedId === item.id ? '' : item.id">{{ selectedId === item.id ? '收起札记' : '读札记' }}</button>
            </template>
            <template v-else><span class="unknown" aria-hidden="true">?</span><b>待发现</b><small>{{ item.category }}</small></template>
          </li>
        </ul>
        <p v-else class="empty-book">这一页还没有渔获，去池边抛一竿吧。</p>
      </div>
    </section>
  </aside>
</template>

<style scoped src="./pixel-fishing.css"></style>
