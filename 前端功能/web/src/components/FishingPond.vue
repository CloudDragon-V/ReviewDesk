<script setup>
defineProps({ phase: { type: String, default: 'idle' } })
</script>

<template>
  <svg class="pond" viewBox="0 0 160 54" preserveAspectRatio="xMidYMid slice" shape-rendering="crispEdges" aria-hidden="true">
    <defs>
      <g id="pond-fir"><path fill="currentColor" d="M4 0h2v3h2v3h2v2H8v2h3v3H0v-3h3V8H1V6h2V3h1z"/><path fill="#365964" d="M4 13h2v3H4z"/></g>
      <g id="pond-reeds"><path fill="#344c49" d="M0 8h1V3h1v6h2V1h1v8h1V5h1v5H0z"/><path fill="#c18a56" d="M1 1h1v3H1zM4 0h1v3H4z"/></g>
    </defs>
    <path fill="#d2d5d0" d="M0 0h160v30H0z"/><path fill="#eed8bd" d="M0 10h160v20H0z"/>
    <path fill="#fff1c5" d="M119 4h6v2h2v6h-2v2h-6v-2h-2V6h2z"/>
    <path fill="#f8edda" d="M29 4h7v1h8v2H24V6h5zM75 9h9v1h5v1H70v-1h5zM141 5h8v1h5v1h-19V6h6z"/>
    <path fill="#adb9bc" d="M0 19h6v-2h8v-2h9v1h8v2h10v2h10v-1h7v-2h7v-2h6v-3h7v-2h5v2h6v2h5v3h7v2h12v-1h7v-2h6v-1h7v1h6v2h8v1h11v8H0z"/>
    <path fill="#799795" d="M0 16h7v2h7v2h7v1h7v2h8v1h16v-1h9v-1h8v1h10v1h12v-2h7v-2h7v-2h8v-1h7v1h7v2h8v1h8v-2h9v-2h8v10H0z"/>
    <path fill="#567975" d="M0 10h5v3h6v4h5v2h7v3h5v1h8v2h14v3H0zM104 27v-2h12v-2h10v-3h7v-2h6v-2h5v-2h7v-2h9v16z"/>
    <g color="#557573"><use href="#pond-fir" transform="translate(2 7)"/><use href="#pond-fir" transform="translate(12 13) scale(.65)"/><use href="#pond-fir" transform="translate(145 6)"/><use href="#pond-fir" transform="translate(136 13) scale(.65)"/></g>
    <path fill="#78aaa3" d="M0 26h160v28H0z"/><path fill="#639a95" d="M0 32h43v1h50v-1h67v22H0z"/>
    <path fill="#508883" d="M0 40h24v2h34v1h45v-1h29v-2h28v14H0z"/>
    <path fill="#b0c5a6" d="M0 26h44v1H0zM63 27h14v1H63zM111 26h32v1h-32zM118 29h9v1h-9zM103 31h8v1h-8z"/>
    <path fill="#87b5a7" d="M24 33h16v1H24zM76 33h7v1h-7zM125 32h24v1h-24zM57 37h9v1h-9zM91 40h12v1H91zM116 38h12v1h-12zM36 46h14v1H36zM76 49h8v1h-8zM125 46h13v1h-13z"/>
    <path fill="#415b59" d="M0 29h9v2h7v2h5v1h5v3H0z"/><path fill="#759368" d="M0 28h9v2h7v2h6v2H0z"/>
    <path fill="#334f50" d="M0 35h48v2h-4v6h-3v-6H26v4h-3v-4H0z"/>
    <path fill="#986e53" d="M0 33h48v3H0z"/><path fill="#c6976c" d="M0 32h47v2H0z"/><path fill="#8c6a55" d="M8 32h1v3H8zM17 32h1v3h-1zM28 32h1v3h-1zM39 32h1v3h-1z"/>
    <path fill="#355255" d="M0 43h3v2h5v1h4v2h5v1h4v2h7v3H0zM133 54v-2h9v-3h6v-2h7v-2h5v9z"/>
    <path fill="#698465" d="M0 42h3v2h5v1h4v2h5v1h4v2h-5v-1H9v-2H3v-2H0zM141 51h6v-3h6v-2h7v2h-5v2h-7v3h-7z"/>
    <use href="#pond-reeds" x="5" y="39"/><use href="#pond-reeds" x="148" y="40"/>
    <g v-if="phase !== 'idle'">
      <path fill="#533f3b" d="M32 33h2v-2h2v-2h3v-2h3v-2h3v-2h4v-2h4v-1h5v1h-4v1h-4v2h-4v2h-3v2h-3v2h-3v2h-3v2h-2z"/>
      <path fill="none" stroke="#dfd8b4" stroke-width=".6" d="M58 20l7 3 6 5 4 8"/>
      <g :class="{ bite: phase === 'ready' }"><path fill="#396963" d="M71 39h9v1h-9z"/><path fill="#f4e5bd" d="M74 34h2v2h1v2h-4v-2h1z"/><path fill="#ba5841" d="M73 37h4v2h-4z"/></g>
      <path v-if="phase === 'ready'" fill="#e3deaa" d="M68 35h2v1h-2zM79 34h2v1h-2zM74 30h1v2h-1z"/>
    </g>
  </svg>
</template>

<style scoped>
.pond { display:block; width:100%; height:auto; image-rendering:pixelated; }
@media (prefers-reduced-motion: no-preference) {
  .bite { animation: nibble 1.5s steps(1, end) infinite; }
  @keyframes nibble { 0%, 40%, 100% { transform:translateY(0); } 20%, 70% { transform:translateY(1px); } 55% { transform:translateY(2px); } }
}
</style>
