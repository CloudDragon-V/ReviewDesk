<script setup>
import { computed, ref } from 'vue'
import { relicStamps } from '../relic-stamps.js'
import { fishingArt, fishingArtTone } from '../fishing-art.js'

const props = defineProps({ sprite: { type: String, default: 'fish' }, color: { type: String, default: '#81bc99' }, itemId: String })

// Each stamp has a silhouette, a highlight and an ink detail on a 20 x 14 grid.
const stamps = {
  fish: ['M1 4h2v1h2v1h2V4h3V2h3v1h1v1h3v1h2v4h-2v1h-3v2h-3v-1H8V9H5v1H3v1H1z', 'M6 7h3v1h7v1H9V8H6z', 'M15 5h2v2h-2zM11 6h1v2h-1z'],
  longfish: ['M1 5h2v2h3V6h4V4h4V3h3v1h2v4h-2v1h-4v1H8v1H3v-1H1z','M4 9h3V8h5V7h5v1h-4v1H8v1H4z','M16 5h2v1h-2z'],
  roundfish: ['M1 5h2v1h2V4h2V2h3V1h3v2h3v1h2v2h1v3h-2v2h-3v2h-4v-1H7v-1H5V9H3v1H1z','M6 8h2v1h7v1H8V9H6z','M15 5h2v2h-2zM8 6h2v1H8z'],
  crab: ['M1 1h2v2h2V2h2v3H5v2h2V5h2V4h1v1h2V4h1v1h2v2h2V5h-2V2h2v1h1V1h2v4h-1v3h-3v1h3v1h-3v1h2v2h-2v-1h-2v-1H7v1H5v1H3v-2h2v-1H2V9h3V8H2V5H1z','M7 7h7v2H7z','M8 5h1v1H8zM12 5h1v1h-1z'],
  shrimp: ['M1 7h2v2h2V7h2v3H5v2h5v-1h3V9h1V7h-2V6h-2V4H8V2h3v1h3V2h3V1h2v1h-2v1h-2v1h3v3h-2v3h-1v2h-3v1H5v-1H3v-1H1z','M6 11h4v-1h2v1h-1v1H6zM11 4h3v1h-3z','M15 4h2v1h-2zM13 7h1v2h-1z'],
  shell: ['M2 5h1V3h3V2h3V1h3v1h3v1h2v2h1v4h-2v1h-2v2h-2v1H8v-1H6v-2H4V9H2z','M4 4h1v3h1v2H5V7H4zM8 3h1v6H8zM13 3h1v5h-1z','M7 11h6v1H7z'],
  jelly: ['M3 5h1V4h2V2h3V1h3v1h3v2h1v1h1v4h-3v2h1v2h-2v-2h-1V9h-2v4H8V9H6v2H5v2H3v-2h1V9H3z','M5 5h1V4h3V3h3v1H8v1H6v1H5z','M4 8h12v1H4z'],
  plant: ['M8 13v-3H5V9H3V6h3v1h2V5H7V2h2V1h2v4h-1v3h2V6h1V4h4v2h-1v2h-2v1h-3v4z','M4 7h2v1h2v1H6V8H4zM13 7h2V6h1v1h-1v1h-2z','M7 12h5v1H7z'],
  relic: ['M4 4h2V3h1V2h6v1h2v1h1v2h2v5h-2v1H4v-1H2V6h2z','M5 5h10v1H5zM3 8h14v1H3z','M9 7h3v3H9zM5 10h1v2H5zM14 10h1v2h-1z'],
}
const stamp = computed(() => Object.hasOwn(relicStamps, props.itemId) ? relicStamps[props.itemId] : Object.hasOwn(stamps, props.sprite) ? stamps[props.sprite] : stamps.fish)
const art = computed(() => fishingArt(props.sprite, props.itemId))
const loadedSource = ref(''), failedSource = ref('')
const showGenerated = computed(() => loadedSource.value === art.value.url && failedSource.value !== art.value.url)
const tone = computed(() => fishingArtTone(props.color))
function imageLoaded(event) {
  const source = event.currentTarget?.getAttribute('href')
  if (source === art.value.url) loadedSource.value = source
}
function imageFailed(event) {
  const source = event.currentTarget?.getAttribute('href')
  if (source === art.value.url) failedSource.value = source
}
</script>

<template>
  <svg class="catch-sprite" :viewBox="showGenerated ? art.viewBox : '0 0 20 14'" :data-art="showGenerated ? 'generated' : 'fallback'" :data-art-tile="`${art.atlas}:${art.shape}`" aria-hidden="true" shape-rendering="crispEdges" preserveAspectRatio="xMidYMid meet">
    <!-- The square viewport clips the tile itself, including in wide/tall icon hosts. -->
    <svg :x="art.x" :y="art.y" width="100" height="100" :viewBox="art.viewBox" overflow="hidden">
      <image v-if="failedSource !== art.url" :key="art.url" class="catch-generated-image" :href="art.url" x="0" y="0" width="400" height="400" preserveAspectRatio="none" :visibility="showGenerated ? 'visible' : 'hidden'" :style="{ filter: tone }" @load="imageLoaded" @error="imageFailed"/>
    </svg>
    <g v-if="!showGenerated"><path :fill="color" :d="stamp[0]"/><path fill="#fff3ce" opacity=".82" :d="stamp[1]"/><path fill="#294752" :d="stamp[2]"/></g>
  </svg>
</template>

<style scoped>
.catch-sprite { display:block; width:100%; height:100%; image-rendering:pixelated; overflow:hidden; }
.catch-generated-image { image-rendering:auto; }
</style>
