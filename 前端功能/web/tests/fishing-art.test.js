import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { parse, compileScript } from '@vue/compiler-sfc'
import * as Vue from 'vue'
import * as VueSSR from 'vue/server-renderer'
import { catalog } from '../src/fishing.js'
import { relicStamps } from '../src/relic-stamps.js'
import * as art from '../src/fishing-art.js'

test('every catch retains a valid local atlas cell without modifying the 120 catalog identities', () => {
  const before = JSON.stringify(catalog)
  for (const item of catalog) {
    const cell = art.fishingArt(item.sprite, item.id)
    assert.ok(cell.tile >= 0 && cell.tile < 16, item.id)
    assert.equal(cell.x % 100, 0); assert.equal(cell.y % 100, 0)
    assert.ok(cell.x + 100 <= 400 && cell.y + 100 <= 400)
    assert.equal(cell.viewBox, `${cell.x} ${cell.y} 100 100`)
    const png = fs.readFileSync(new URL(cell.url))
    assert.equal(png.subarray(1, 4).toString(), 'PNG')
    const width = png.readUInt32BE(16), height = png.readUInt32BE(20)
    assert.ok(width >= 400 && height >= 400, 'use the real high-resolution atlas')
    assert.ok(width / height > .9 && width / height < 1.1, 'normalize each axis independently for a nearly square 4 by 4 grid')
    assert.ok([4, 6].includes(png[25]), 'retain the original PNG alpha channel')
  }
  assert.equal(catalog.length, 120); assert.equal(new Set(catalog.map(item => item.id)).size, 120)
  assert.equal(JSON.stringify(catalog), before)
})

test('all dedicated old relics retain matching object artwork rather than a generic fish or bag', () => {
  const expected = { 'old-boot': 'boot', 'brass-key': 'key', 'message-bottle': 'bottle', 'wind-bottle': 'bottle', 'glass-inkwell': 'inkwell',
    'pocket-watch': 'watch', compass: 'compass', button: 'button', 'old-star-map': 'starmap', 'tin-spoon': 'spoon', bobber: 'bobber',
    lantern: 'lantern', 'lighthouse-seed': 'lantern', 'toy-sailboat': 'sailboat', 'sky-anchor': 'anchor', 'rain-chime': 'bell', 'porcelain-cup': 'cup', 'mahjong-tile': 'mahjong' }
  assert.deepEqual(new Set(Object.keys(expected)), new Set(Object.keys(relicStamps)))
  for (const [id, shape] of Object.entries(expected)) {
    const cell = art.fishingArt('relic', id)
    assert.equal(cell.shape, shape, id)
    assert.equal(cell.atlas, id === 'bobber' ? 'catch' : 'relic')
  }
  assert.equal(art.fishingArt('relic', 'unmapped-old-id').shape, 'satchel')
  assert.equal(art.fishingArt('not-a-type', '__proto__').shape, 'carp')
})

test('biological overrides distinguish recognizable kinds while palette grading stays mild', () => {
  for (const [id, shape] of [['koi', 'koi'], ['yellow-catfish', 'catfish'], ['angel', 'angelfish'], ['ghost-eel', 'eel'], ['field-snail', 'snail'], ['river-clam', 'clam'], ['blue-lobster', 'crayfish'], ['lotus-pod', 'lotuspod']]) {
    assert.equal(art.fishingArt('fish', id).shape, shape)
  }
  const colors = [...new Set(catalog.map(item => item.color))], grades = colors.map(art.fishingArtTone)
  assert.equal(new Set(grades).size, colors.length, 'same shape with different catalog colors keeps a different grade')
  for (const grade of grades) {
    const [hue, saturation, brightness] = grade.match(/-?\d+(?:\.\d+)?/g).map(Number)
    assert.ok(Math.abs(hue) <= 18 && saturation >= .92 && saturation <= 1.08 && brightness >= .95 && brightness <= 1.07)
    assert.ok(!grade.includes('blur'))
  }
  assert.equal(art.fishingArtTone('url(https://example.com)'), 'none')
})

function component(ssr = false) {
  const { descriptor } = parse(fs.readFileSync(new URL('../src/components/CatchSprite.vue', import.meta.url), 'utf8'))
  let source = compileScript(descriptor, { id: 'catch-art-test', inlineTemplate: ssr, templateOptions: { ssr } }).content
  const modules = { vue: Vue, 'vue/server-renderer': VueSSR, '../relic-stamps.js': { relicStamps }, '../fishing-art.js': art }
  source = source.replace(/import\s*\{([^}]+)\}\s*from\s*['"]([^'"]+)['"]/g, (_, names, module) => `const {${names.replace(/\s+as\s+/g, ':')}} = modules[${JSON.stringify(module)}]`).replace('export default', 'return')
  return new Function('modules', source)(modules)
}

test('loading and failing atlas images retain the original SVG, and stale image events cannot paint another atlas', () => {
  const props = Vue.reactive({ sprite: 'relic', itemId: 'old-boot', color: '#6b915b' })
  const state = component().setup(props, { expose() {} })
  const event = url => ({ currentTarget: { getAttribute: () => url } })
  assert.equal(state.showGenerated.value, false)
  assert.deepEqual(state.stamp.value, relicStamps['old-boot'])
  const relicUrl = state.art.value.url
  state.imageLoaded(event(relicUrl)); assert.equal(state.showGenerated.value, true)
  props.sprite = 'fish'; props.itemId = 'koi'
  assert.equal(state.showGenerated.value, false)
  state.imageLoaded(event(relicUrl)); assert.equal(state.showGenerated.value, false)
  const fishUrl = state.art.value.url
  state.imageLoaded(event(fishUrl)); assert.equal(state.showGenerated.value, true)
  state.imageFailed(event(fishUrl)); assert.equal(state.showGenerated.value, false)
  assert.equal(state.stamp.value.length, 3)
  props.sprite = 'unknown'; props.itemId = '__proto__'
  assert.equal(state.stamp.value.length, 3, 'unknown input still has a safe legacy fish silhouette')
})

test('actual Vue markup starts with a visible fallback and a hidden locally sourced square atlas', async () => {
  const html = await VueSSR.renderToString(Vue.createSSRApp(component(true), { sprite: 'relic', itemId: 'old-boot', color: '#6b915b' }))
  assert.match(html, /data-art="fallback"/); assert.match(html, /data-art-tile="relic:boot"/)
  assert.match(html, /viewbox="0 0 20 14"/i); assert.match(html, /visibility="hidden"/)
  assert.match(html, /width="400" height="400"/); assert.match(html, /<g[^>]*><path/)
  assert.ok(!html.includes('https://'))
})
