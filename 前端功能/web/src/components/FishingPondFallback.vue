<script setup>
defineProps({
  phase: { type: String, default: 'idle' },
  motion: { type: String, default: 'idle' },
})
</script>

<template>
  <svg class="pond" :class="['phase-' + phase, motion]" :data-action="motion" viewBox="0 0 160 94" shape-rendering="crispEdges" role="img" aria-label="第一人称池边：手握鱼竿，面向远处的浮漂">
    <defs>
      <g id="pond-fir"><path fill="currentColor" d="M4 0h2v3h2v3h2v2H8v2h3v3H0v-3h3V8H1V6h2V3h1z"/><path fill="#365964" d="M4 13h2v3H4z"/></g>
      <g id="pond-reeds"><path fill="#344c49" d="M0 8h1V3h1v6h2V1h1v8h1V5h1v5H0z"/><path fill="#c18a56" d="M1 1h1v3H1zM4 0h1v3H4z"/></g>
    </defs>
    <!-- Eye-level far bank; the water opens toward the player. -->
    <path fill="#d2d5d0" d="M0 0h160v30H0z"/><path fill="#eed8bd" d="M0 10h160v20H0z"/>
    <path fill="#fff1c5" d="M119 4h6v2h2v6h-2v2h-6v-2h-2V6h2z"/>
    <path fill="#f8edda" d="M29 4h7v1h8v2H24V6h5zM75 9h9v1h5v1H70v-1h5zM141 5h8v1h5v1h-19V6h6z"/>
    <path fill="#adb9bc" d="M0 19h6v-2h8v-2h9v1h8v2h10v2h10v-1h7v-2h7v-2h6v-3h7v-2h5v2h6v2h5v3h7v2h12v-1h7v-2h6v-1h7v1h6v2h8v1h11v8H0z"/>
    <path fill="#799795" d="M0 16h7v2h7v2h7v1h7v2h8v1h16v-1h9v-1h8v1h10v1h12v-2h7v-2h7v-2h8v-1h7v1h7v2h8v1h8v-2h9v-2h8v10H0z"/>
    <path fill="#567975" d="M0 10h5v3h6v4h5v2h7v3h5v1h8v2h14v3H0zM104 27v-2h12v-2h10v-3h7v-2h6v-2h5v-2h7v-2h9v16z"/>
    <g color="#557573"><use href="#pond-fir" transform="translate(2 7)"/><use href="#pond-fir" transform="translate(12 13) scale(.65)"/><use href="#pond-fir" transform="translate(145 6)"/><use href="#pond-fir" transform="translate(136 13) scale(.65)"/></g>
    <path fill="#78aaa3" d="M0 27h160v67H0z"/><path fill="#639a95" d="M0 35h46v1h49v-1h65v59H0z"/>
    <path fill="#508883" d="M0 52h30v2h39v1h48v-2h43v41H0z"/>
    <path fill="#467c77" d="M0 74h30v2h39v2h48v-2h43v18H0z"/>
    <path fill="#b0c5a6" d="M0 27h44v1H0zM63 28h14v1H63zM111 28h32v1h-32zM118 31h9v1h-9zM103 34h8v1h-8z"/>
    <path fill="#92b6a5" d="M115 38h17v1h-17zM111 44h25v1h-25zM118 47h11v1h-11z"/>
    <path fill="#87b5a7" d="M24 35h16v1H24zM63 37h7v1H63zM133 34h16v1h-16zM41 43h9v1H41zM92 49h12v1H92zM18 57h18v1H18zM44 63h14v1H44zM88 68h15v1H88zM118 60h19v1h-19zM23 79h23v1H23zM65 85h20v1H65z"/>
    <path fill="#355255" d="M0 51h5v5h6v6h5v7h5v9h6v16H0zM141 94V78h6V67h5V57h8v37z"/>
    <path fill="#698465" d="M0 49h5v6h6v6h5v7h5v7h-5v-6h-6v-7H4v-6H0zM147 76V66h5V55h8v3h-5v10h-4v8z"/>
    <use href="#pond-reeds" transform="translate(3 61) scale(1.5)"/><use href="#pond-reeds" transform="translate(149 63) scale(1.5)"/>
    <!-- Only the near edge of the player's platform is visible, below eye level. -->
    <path fill="#4a5145" d="M0 91h12v-4h136v4h12v3H0z"/>
    <path fill="#a1805c" d="M12 88h136l12 6H0z"/><path fill="#c09c70" d="M14 88h132v2H14z"/>
    <path fill="#745d49" d="M42 88h1l-2 6h-2zM82 88h1v6h-1zM117 88h1l3 6h-2z"/>

    <g v-if="phase !== 'idle' || motion === 'reeling'" class="tackle">
      <path class="cast-line" fill="none" stroke="#eee3bd" stroke-width=".65" d="M81 27 Q84 40 77 55"/>
      <g class="bobber-travel">
        <g class="float" :class="{ bite: phase === 'ready' }">
          <path fill="#386f68" d="M70 59h14v1H70z"/>
          <path class="ring" fill="none" stroke="#bad3b3" stroke-width=".65" d="M70 57h-2v3h3m12-3h3v3h-3"/>
          <path fill="#fff1cc" d="M76 51h1v3h1v4h-3v-4h1z"/><path fill="#c96347" d="M75 55h3v3h-3z"/>
        </g>
      </g>
      <path v-if="motion === 'casting'" class="splash" fill="#d4e1bd" d="M67 51h1v3h-1zM85 50h1v3h-1zM71 47h1v3h-1zM80 47h1v2h-1zM69 61h15v1H69z"/>
      <path v-if="phase === 'ready'" fill="#f7e5ac" d="M68 53h2v1h-2zM83 52h2v1h-2zM76 46h1v2h-1z"/>
    </g>

    <!-- The grip and right sleeve enter from the player's side of the frame. -->
    <g class="held-rod">
      <path fill="#334b43" d="M80 25h2l9 12 11 15 13 18 18 24-5 3-16-26-12-18-11-16z"/>
      <path fill="#ba9661" d="M81 26l9 12 11 15 13 18 14 22 3-2-16-22-13-18-12-15z"/>
      <path fill="#e2bd80" d="M82 28l8 10 11 15-1 1-11-16zM102 54l12 17-1 1-12-18z"/>
      <path fill="#e1d9b2" d="M89 37h2v2h-2zM101 52h3v2h-3zM113 69h3v2h-3z"/>
      <path fill="#533e34" d="M121 78l5-3 15 22-6 4z"/><path fill="#90704b" d="M124 78l2-1 13 21-2 1z"/>
      <path fill="#293e3d" d="M119 81h7v9h-8v-2h-2v-5h3z"/><path fill="#84948a" d="M119 83h5v5h-5z"/><path fill="#d0c8a3" d="M120 84h3v3h-3z"/>
      <path fill="#2a4a40" d="M123 87h-8v-3h-2v6h12z"/>
      <path fill="#755a44" d="M129 77h6v3h4v4h4v8l8 2h-20l-6-9v-5h4z"/>
      <path fill="#d8ac7a" d="M130 78h4v4h5v3h3v6l-7 4-6-7-3-5v-3h4z"/>
      <path fill="#edc895" d="M130 79h3v5h-4v-2h-2v-1h3zM134 84h4v2h-4zM136 87h5v2h-5z"/>
      <path fill="#ac7f57" d="M130 85h4v1h-4zM132 88h4v1h-4zM135 91h4v1h-4z"/>
      <path fill="#284d43" d="M136 90l9-5 15 12h-24l-4-5z"/>
      <path fill="#507866" d="M138 92l7-4 12 8h-15z"/><path fill="#89a38a" d="M134 91l8-5 2 2-8 5z"/>
      <g v-if="phase === 'idle' && motion !== 'reeling'">
        <path fill="none" stroke="#e7dfbd" stroke-width=".6" d="M81 27l3 19"/>
        <path fill="none" stroke="#d2d6bd" stroke-width=".8" d="M84 46v3h-2v-1"/>
      </g>
    </g>
  </svg>
</template>

<style scoped>
.pond { display:block; width:100%; height:auto; image-rendering:pixelated; overflow:hidden; }
.held-rod { transform-origin:136px 94px; }
.phase-idle:not(.reeling) .held-rod { transform:rotate(7deg); }
.phase-ready .cast-line { stroke-width:.9; }
.phase-ready .float { transform:translateY(1px); }
@media (prefers-reduced-motion: no-preference) {
  .casting .held-rod { animation:cast-rod 1s ease-in-out both; }
  .casting .cast-line { animation:send-line 1s ease-out both; stroke-dasharray:40; }
  .casting .bobber-travel { transform-origin:77px 57px; animation:cast-float 1s ease-out both; }
  .casting .splash { animation:landing 1s steps(1, end) both; }
  .reeling .held-rod { animation:lift-rod .7s ease-out both; }
  .reeling .tackle { transform-origin:81px 27px; animation:retrieve .7s ease-in both; }
  .bite { animation:nibble 1.5s steps(1, end) infinite; }
  @keyframes cast-rod { 0% {transform:rotate(7deg)} 25% {transform:rotate(31deg)} 52% {transform:rotate(-8deg)} 75%, 100% {transform:rotate(0)} }
  @keyframes send-line { 0%, 75% {opacity:0; stroke-dashoffset:40} 100% {opacity:1; stroke-dashoffset:0} }
  @keyframes cast-float { 0%, 28% {opacity:0; transform:translate(40px, 25px) scale(1.4)} 35% {opacity:1} 52% {transform:translate(14px, -21px) scale(.85)} 78%, 100% {opacity:1; transform:translate(0, 0) scale(1)} }
  @keyframes landing { 0%, 73%, 96%, 100% {opacity:0} 74%, 95% {opacity:1} }
  @keyframes lift-rod { 0% {transform:rotate(0)} 45% {transform:rotate(24deg)} 100% {transform:rotate(7deg)} }
  @keyframes retrieve { 0% {opacity:1; transform:scale(1)} 60%, 100% {opacity:0; transform:translate(20px, -12px) scale(.1)} }
  @keyframes nibble { 0%, 40%, 100% {transform:translateY(1px)} 20%, 70% {transform:translateY(2px)} 55% {transform:translateY(3px)} }
}
</style>
