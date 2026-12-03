<script setup>
import { ref } from 'vue'
import scenery from '../assets/fishing/pond-dawn.png'
import heldRod from '../assets/fishing/held-rod.png'
import catchAtlas from '../assets/fishing/catch-atlas.png'
import FishingPondFallback from './FishingPondFallback.vue'

defineProps({
  phase: { type: String, default: 'idle' },
  motion: { type: String, default: 'idle' },
})
const artFailed = ref(false)
</script>

<template>
  <FishingPondFallback v-if="artFailed" :phase="phase" :motion="motion" />
  <svg v-else class="pond" :class="['phase-' + phase, motion]" :data-action="motion" data-art="generated" viewBox="0 0 160 106.667" role="img" aria-label="第一人称池边：晨光照着林间池塘，手握鱼竿，面向水面的浮漂">
    <!-- Independent local image layers: the scenery never contains a baked-in rod. -->
    <image class="pond-scenery" :href="scenery" width="160" height="106.667" @error="artFailed = true" />
    <g v-if="phase !== 'idle' || motion === 'reeling'" class="tackle">
      <path class="cast-line" fill="none" stroke="#fff3cf" stroke-width=".28" d="M85.5 20.2 Q84 43 77 64" />
      <g class="bobber-travel">
        <g class="float" :class="{ bite: phase === 'ready' }">
          <ellipse class="water-ring ring-outer" cx="77" cy="66" rx="5.5" ry="1.35" />
          <ellipse class="water-ring ring-inner" cx="77" cy="66" rx="3.6" ry=".85" />
          <!-- The last cell of the generated 4 x 4 atlas is the cream/red bobber. -->
          <svg class="bobber-art" x="72" y="57" width="10" height="10" viewBox="300 300 100 100" overflow="hidden">
            <image :href="catchAtlas" width="400" height="400" @error="artFailed = true" />
          </svg>
        </g>
      </g>
      <g v-if="motion === 'casting'" class="splash" fill="none" stroke="#e6f2d4" stroke-width=".55" stroke-linecap="round">
        <path d="M70 61l-1-2m15 2 1-2m-11-1v-2m7 2 1-2" />
        <ellipse cx="77" cy="66" rx="8" ry="2" />
      </g>
      <g v-if="phase === 'ready'" class="bite-marks" fill="none" stroke="#fff5cb" stroke-width=".6" stroke-linecap="round">
        <path d="M70 58l-1-2m14 2 1-2m-7-2v-2" />
      </g>
    </g>
    <!-- Anchors follow the actual generated silhouette, in the same SVG coordinate space. -->
    <g class="held-rod">
      <image class="rod-art" :href="heldRod" x="54" y="8" width="108" height="108" @error="artFailed = true" />
      <g v-if="phase === 'idle' && motion !== 'reeling'" fill="none" stroke="#f8e9bd" stroke-width=".3">
        <path d="M85.5 20.2 Q87 27 87 33" />
        <path stroke="#d0d8cb" stroke-width=".5" d="M87 33v1.8q-1.4 1.2-1.8-.2" />
      </g>
    </g>
  </svg>
</template>

<style scoped>
.pond { display:block; width:100%; height:auto; overflow:hidden; background:#367a70; }
.held-rod { transform-origin:147px 108px; }
.phase-idle:not(.reeling) .held-rod { transform:rotate(7deg); }
.water-ring { fill:none; stroke:#d7e9c9; stroke-width:.35; opacity:.7; }
.ring-outer { opacity:.35; }
.phase-ready .cast-line { stroke-width:.38; }
.phase-ready .float { transform:translateY(.6px); }
@media (prefers-reduced-motion: no-preference) {
  .casting .held-rod { animation:cast-rod 1s ease-in-out both; }
  .casting .cast-line { animation:send-line 1s ease-out both; stroke-dasharray:55; }
  .casting .bobber-travel { transform-origin:77px 65px; animation:cast-float 1s ease-out both; }
  .casting .splash { animation:landing 1s ease-out both; }
  .reeling .held-rod { animation:lift-rod .7s ease-out both; }
  .reeling .tackle { transform-origin:85.5px 20.2px; animation:retrieve .7s ease-in both; }
  .phase-waiting:not(.casting) .ring-outer { transform-origin:77px 66px; animation:water-ring 3.6s ease-out infinite; }
  .bite { animation:nibble 1.5s ease-in-out infinite; }
  @keyframes cast-rod { 0% {transform:rotate(7deg)} 25% {transform:rotate(31deg)} 52% {transform:rotate(-8deg)} 75%, 100% {transform:rotate(0)} }
  @keyframes send-line { 0%, 75% {opacity:0; stroke-dashoffset:55} 100% {opacity:1; stroke-dashoffset:0} }
  @keyframes cast-float { 0%, 28% {opacity:0; transform:translate(40px, 25px) scale(1.4)} 35% {opacity:1} 52% {transform:translate(14px, -21px) scale(.85)} 78%, 100% {opacity:1; transform:translate(0, 0) scale(1)} }
  @keyframes landing { 0%, 73%, 100% {opacity:0} 74%, 86% {opacity:1} }
  @keyframes lift-rod { 0% {transform:rotate(0)} 45% {transform:rotate(24deg)} 100% {transform:rotate(7deg)} }
  @keyframes retrieve { 0% {opacity:1; transform:scale(1)} 60%, 100% {opacity:0; transform:translate(20px, -12px) scale(.1)} }
  @keyframes nibble { 0%, 40%, 100% {transform:translateY(.6px)} 20%, 70% {transform:translateY(1.4px)} 55% {transform:translateY(2px)} }
  @keyframes water-ring { 0% {opacity:.45; transform:scale(.8)} 100% {opacity:0; transform:scale(1.6)} }
}
</style>
