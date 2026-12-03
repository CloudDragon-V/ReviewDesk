import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { createHash } from 'node:crypto'
import { parse, compileScript } from '@vue/compiler-sfc'
import * as Vue from 'vue'
import * as VueSSR from 'vue/server-renderer'
import { catalog } from '../src/fishing.js'
import * as art from '../src/fishing-art.js'

test('all 120 catalog entries have distinct original PNGs and generation records', () => {
  const hashes = new Set(), urls = new Set()
  for (const item of catalog) {
    const url = new URL(art.fishingArt(item.id))
    assert.equal(url.protocol, 'file:')
    const png = fs.readFileSync(url)
    assert.equal(png.subarray(1, 4).toString(), 'PNG', item.id)
    assert.ok(png.readUInt32BE(16) >= 400 && png.readUInt32BE(20) >= 400, item.id)
    assert.ok([4, 6].includes(png[25]), item.id + ' needs transparency')
    const record = JSON.parse(fs.readFileSync(new URL(url.href.replace(/\.png$/, '.json')), 'utf8').replace(/^\uFEFF/, ''))
    assert.equal(record.id, item.id)
    assert.match(record.tool, /image_gen|imagegen/)
    assert.ok(record.prompt && record.source && record.review, item.id)
    urls.add(url.href)
    hashes.add(createHash('sha256').update(png).digest('hex'))
  }
  assert.equal(catalog.length, 120)
  assert.equal(urls.size, 120, 'one image URL per item')
  assert.equal(hashes.size, 120, 'no image reused under another name')
})

function component() {
  const { descriptor } = parse(fs.readFileSync(new URL('../src/components/CatchSprite.vue', import.meta.url), 'utf8'))
  let source = compileScript(descriptor, { id: 'catch-art-test', inlineTemplate: true, templateOptions: { ssr: true } }).content
  const modules = { vue: Vue, 'vue/server-renderer': VueSSR, '../fishing-art.js': art }
  source = source.replace(/import\s*\{([^}]+)\}\s*from\s*['"]([^'"]+)['"]/g, (_, names, module) => `const {${names.replace(/\s+as\s+/g, ':')}} = modules[${JSON.stringify(module)}]`).replace('export default', 'return')
  return new Function('modules', source)(modules)
}

test('the component renders each exact item image, including the formerly generic glass panel', async () => {
  const sprite = component()
  for (const id of ['crucian', 'north-window', 'bobber']) {
    const html = await VueSSR.renderToString(Vue.createSSRApp(sprite, { itemId: id }))
    assert.ok(html.includes(art.fishingArt(id)))
    assert.ok(html.includes(`data-item-id="${id}"`))
    assert.match(html, /<img /)
    assert.doesNotMatch(html, /<svg|filter:|fallback/)
  }
})
