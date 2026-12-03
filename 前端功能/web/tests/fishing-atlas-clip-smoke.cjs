// Local-only rendering regression: no server, saves, API calls or generated-image edits.
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { parse, compileScript } = require('@vue/compiler-sfc')
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'C:/Users/hq/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright')

async function main() {
  const output = path.resolve(process.argv[2])
  fs.mkdirSync(output, { recursive: true })
  const { descriptor } = parse(fs.readFileSync(path.resolve(__dirname, '../src/components/CatchSprite.vue'), 'utf8'))
  let source = compileScript(descriptor, { id: 'atlas-clip', inlineTemplate: true }).content
  source = source.replace(/import\s*\{([^}]+)\}\s*from\s*['"]([^'"]+)['"]/g, (_, names, module) => `const {${names.replace(/\s+as\s+/g, ':')}} = modules[${JSON.stringify(module)}]`).replace('export default', 'return')
  const browser = await chromium.launch({ channel: 'msedge', headless: true })
  const page = await browser.newPage({ viewport: { width: 800, height: 500 } })
  try {
    await page.route('**/*', route => route.abort('blockedbyclient'))
    await page.setContent('<div id="test"></div>')
    await page.addScriptTag({ path: require.resolve('vue/dist/vue.global.prod.js') })
    await page.addStyleTag({ content: descriptor.styles.map(style => style.content).join('\n') })
    await page.evaluate(({ source }) => {
      const atlas = '<svg xmlns="http://www.w3.org/2000/svg" width="400" height="400"><rect width="400" height="400" fill="#ff0000"/><rect x="100" y="100" width="100" height="100" fill="#00ff00"/></svg>'
      const url = 'data:image/svg+xml;base64,' + btoa(atlas)
      const modules = { vue: Vue, '../relic-stamps.js': { relicStamps: {} }, '../fishing-art.js': {
        fishingArt: () => ({ atlas: 'fixture', shape: 'center', x: 100, y: 100, viewBox: '100 100 100 100', url }), fishingArtTone: () => 'none',
      } }
      const component = new Function('modules', source)(modules)
      const sizes = [[64, 58], [26, 23], [40, 38], [100, 40], [40, 100], [62, 62]]
      Vue.createApp({ render: () => Vue.h('div', sizes.map(([width, height]) => Vue.h('div', {
        style: { width: width + 'px', height: height + 'px', margin: '8px', display: 'inline-block', background: '#eee' },
      }, [Vue.h(component)]))) }).mount('#test')
    }, { source })
    await page.waitForFunction(() => document.querySelectorAll('.catch-sprite[data-art="generated"]').length === 6)
    const results = await page.locator('.catch-sprite').evaluateAll(async roots => Promise.all(roots.map(async svg => {
      const { width, height } = svg.getBoundingClientRect()
      const clone = svg.cloneNode(true)
      clone.setAttribute('width', width); clone.setAttribute('height', height)
      clone.style.cssText = 'width:' + width + 'px;height:' + height + 'px;overflow:hidden'
      const image = new Image()
      image.src = 'data:image/svg+xml;base64,' + btoa(new XMLSerializer().serializeToString(clone))
      await image.decode()
      const canvas = document.createElement('canvas'); canvas.width = width; canvas.height = height
      const context = canvas.getContext('2d'); context.drawImage(image, 0, 0)
      const rgba = context.getImageData(0, 0, width, height).data
      let leaked = 0, selected = 0
      for (let i = 0; i < rgba.length; i += 4) {
        if (rgba[i + 3] && rgba[i] > rgba[i + 1]) leaked++
        if (rgba[i + 3] && rgba[i + 1] > rgba[i]) selected++
      }
      return { width, height, neighbour_pixels: leaked, selected_pixels: selected }
    })))
    await page.screenshot({ path: path.join(output, 'atlas-clipping.png') })
    fs.writeFileSync(path.join(output, 'atlas-clipping.json'), JSON.stringify({ passed: results.every(row => row.neighbour_pixels === 0 && row.selected_pixels > 0), results }, null, 2))
    console.log(JSON.stringify(results))
    assert.ok(results.every(row => row.selected_pixels > 0), 'selected atlas cell is visible')
    assert.ok(results.every(row => row.neighbour_pixels === 0), 'neighbour atlas cells never paint into letterboxing')
  } finally { await browser.close() }
}
main().catch(error => { console.error(error); process.exitCode = 1 })
