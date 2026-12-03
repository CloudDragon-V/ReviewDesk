<script setup>
defineProps({ name: { type: String, required: true } })
const paths = {
  code: ['M8 7 3 12l5 5M16 7l5 5-5 5M14 4l-4 16'],
  review: ['M8 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-3', 'm9 11 3 3L22 4'],
  chat: ['M5 4h14a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H9l-6 4V6a2 2 0 0 1 2-2Z', 'M7 9h10M7 12h6'],
  knowledge: ['M16 16l5 5', 'M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0'],
  calls: ['M6 7v8a3 3 0 0 0 3 3h6M6 7h9', 'M4 3h4v4H4zM16 5h4v4h-4zM16 16h4v4h-4z'],
  symbols: ['m8 4-5 8 5 8M16 4l5 8-5 8M10 12h4'],
  variables: ['M4 7h16l-4-4M20 17H4l4 4'],
  production: ['M8 5H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2h-3', 'M8 3h8v4H8zM7 14l3 3 7-7'],
  manual: ['M12 5v16M3 3h5a4 4 0 0 1 4 2 4 4 0 0 1 4-2h5v16h-5a5 5 0 0 0-4 2 5 5 0 0 0-4-2H3z'],
  history: ['M3 11a9 9 0 1 1 2 7M3 4v7h7M12 7v5l3 2'],
  overview: ['M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z'],
  settings: ['M4 6h16M4 12h16M4 18h16M8 3v6M16 9v6M10 15v6'],
  panel: ['M3 4h18v16H3zM9 4v16'],
  task: ['M4 6h2M10 6h10M4 12h2M10 12h10M4 18h2M10 18h10'],
  folder: ['M3 7V5a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v11H3z'],
  more: ['M5 11v2M12 11v2M19 11v2'],
  collapse: ['m5 9 7-5 7 5M5 18l7-5 7 5'],
  focus: ['M8 3H3v5M16 3h5v5M3 16v5h5M21 16v5h-5'],
  send: ['M12 19V5m-6 6 6-6 6 6'],
  stop: ['M7 7h10v10H7z'],
  copy: ['M8 8h12v13H8z', 'M16 5V3H4v14h2'],
  retry: ['M4 10a8 8 0 1 1 1 7M4 4v6h6'],
  down: ['M12 4v15m-6-6 6 6 6-6'],
}
</script>

<template>
  <svg class="workbench-icon" viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path v-for="(path, i) in paths[name] || paths.code" :key="i" :d="path" /></svg>
</template>
