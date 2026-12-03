<script setup>
import { fishingArt } from '../fishing-art.js'

defineProps({ itemId: { type: String, default: 'crucian' } })
</script>

<template>
  <img class="catch-sprite" :src="fishingArt(itemId)" :data-item-id="itemId" data-art="generated" alt="" loading="lazy" decoding="async" />
</template>

<style scoped>
.catch-sprite { display:block; width:100%; height:100%; object-fit:contain; }
</style>
