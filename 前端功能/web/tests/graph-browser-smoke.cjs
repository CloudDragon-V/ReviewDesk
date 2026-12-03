// Real analyzer + real Vue UI against a dedicated local service; no model calls.
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'C:/Users/hq/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')

async function main() {
  const base = process.env.REVIEWDESK_TEST_URL
  assert.ok(base && ['127.0.0.1', 'localhost'].includes(new URL(base).hostname))
  const output = process.env.REVIEWDESK_TEST_OUTPUT || path.resolve(__dirname, '../../../其它/evaluation/v062-workflow/graph-source-ui')
  fs.mkdirSync(output, { recursive: true })
  const main = `from left import parse as left_parse\nfrom right import parse as right_parse\n\ndef entry(value, plugin):\n    first = left_parse(value)\n    second = left_parse(first)\n    right_parse(value)\n    plugin.parse(value)\n    print(second)\n    return second\n\ndef outer(value):\n    def parse(item):\n        return item + 1\n    return parse(value)\n\ndef recurse(value):\n    if value > 0:\n        return recurse(value - 1)\n    return value\n\ndef ping(value):\n    return pong(value)\n\ndef pong(value):\n    if value > 0:\n        return ping(value - 1)\n    return value\n\ndef shadow(parse):\n    return parse('local argument')\n\nif __name__ == '__main__':\n    entry(2, object())\n`
  const many = Array.from({ length: 11 }, (_, i) => `def task_${i}():\n    return ${i}\n`).join('\n') + '\ndef hub():\n' + Array.from({ length: 11 }, (_, i) => `    task_${i}()`).join('\n') + '\n'
  const files = [{ path: 'main.py', content: main }, { path: 'left.py', content: 'def parse(value):\n    return value + 1\n' }, { path: 'right.py', content: 'def parse(value):\n    return value * 2\n' }, { path: 'many.py', content: many }]
  const evidence = { passed: false, checks: [], screenshots: [], external_requests: [], paid_requests: [], page_errors: [] }
  const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || 'msedge', headless: true })
  const page = await browser.newPage({ viewport: { width: 1440, height: 1080 }, deviceScaleFactor: 1 })
  page.setDefaultTimeout(15000)
  let delayMainOpen = true
  page.on('pageerror', error => evidence.page_errors.push(error.message))
  await page.route('**/*', async route => {
    const request = route.request(), url = new URL(request.url())
    if (['http:', 'https:'].includes(url.protocol) && !['127.0.0.1', 'localhost'].includes(url.hostname)) { evidence.external_requests.push(url.origin); return route.abort() }
    if (request.method() === 'POST' && /\/api\/(generation\/generate|review|explain|chat|manuals)/.test(url.pathname)) { evidence.paid_requests.push(url.pathname); return route.abort() }
    if (delayMainOpen && url.pathname === '/api/editor/open' && request.postDataJSON()?.path === 'main.py') {
      delayMainOpen = false; evidence.delayed_editor_open_ms = 250
      await new Promise(resolve => setTimeout(resolve, 250))
    }
    return route.continue()
  })
  async function api(route, method = 'GET', body) {
    return page.evaluate(async ({ route, method, body }) => {
      const info = await (await fetch('/api/bootstrap')).json()
      const result = await fetch('/api' + route, { method, headers: { 'Content-Type': 'application/json', 'X-ReviewDesk-Token': info.token }, ...(body ? { body: JSON.stringify(body) } : {}) })
      if (!result.ok) throw new Error(await result.text())
      return result.json()
    }, { route, method, body })
  }
  async function importFixture() {
    const job = await api('/import', 'POST', { project_name: 'Call graph acceptance fixture', files, new_project: true })
    for (let i = 0; i < 100; i++) {
      const result = await api('/jobs/' + job.job_id)
      if (['done', 'completed', 'succeeded'].includes(result.status)) return result.result
      if (['error', 'failed'].includes(result.status)) throw new Error(result.error)
      await new Promise(resolve => setTimeout(resolve, 100))
    }
    throw new Error('fixture import timeout')
  }
  const map = () => page.locator('.call-map')
  const picker = () => page.getByRole('combobox', { name: '选择当前函数', exact: true })
  async function closeSource() { const close = page.getByRole('button', { name: '收起参考源码', exact: true }); if (await close.isVisible()) await close.click() }
  async function shot(name) { evidence.screenshots.push(name); await map().screenshot({ path: path.join(output, name), style: '.fishing { visibility: hidden; }' }) }
  async function selectedLine(line, sourcePath, endLine = line) {
    await page.waitForFunction(({ sourcePath, endLine }) => {
      const selectedPath = document.querySelector('#reference-source select[aria-label="选择源码文件"]')?.value
      const rows = [...document.querySelectorAll('#reference-source .cm-activeLineGutter')].map(el => Number(el.textContent.trim()))
      return selectedPath === sourcePath && rows.includes(endLine)
    }, { sourcePath, endLine })
    const code = files.find(item => item.path === sourcePath).content.split('\n')[line - 1].trim()
    const visibleLines = await page.locator('#reference-source .cm-line').allTextContents()
    assert.ok(visibleLines.some(text => text.trim() === code), 'the actual target code line must be rendered in the editor')
  }
  try {
    await page.goto(base, { waitUntil: 'networkidle' })
    const info = await api('/bootstrap'); evidence.version = info.version; evidence.build_id = info.build_id
    evidence.assets = await page.locator('script[type="module"][src], link[rel="stylesheet"][href]').evaluateAll(items => items.map(item => new URL(item.src || item.href).pathname))
    const imported = await importFixture()
    const revision = await api('/revisions/' + imported.revision_id), program = revision.program
    const getSymbol = (name, file = 'main.py') => { const symbol = program.symbols.find(item => item.name === name && item.path === file); assert.ok(symbol, name); return symbol }
    await page.reload({ waitUntil: 'networkidle' })
    await page.getByRole('button', { name: '函数调用', exact: true }).click()
    await map().waitFor()
    assert.equal(await page.locator('#reference-source').isVisible(), false)
    await picker().selectOption(getSymbol('entry').id)
    assert.equal(await page.locator('#reference-source').isVisible(), false, 'focus selection keeps the graph wide')
    await map().locator('.cg-current').click()
    assert.equal(await page.locator('#reference-source').isVisible(), false, 'the current node does not unexpectedly open source')
    assert.equal(await map().locator('.cg-node.uncertain').count(), 2)
    assert.equal(await map().getByRole('button', { name: /查看被调用方 left\.parse/ }).count(), 1)
    assert.equal(await map().getByRole('button', { name: /查看被调用方 right\.parse/ }).count(), 1)
    const coordinates = await map().locator('.cg-edge').evaluateAll(edges => edges.map(edge => edge.getAttribute('d').match(/-?\d+(?:\.\d+)?/g).map(Number)))
    assert.ok(coordinates.every(points => points[0] < points.at(-2)))
    await shot('01-direct-callers-and-callees.png')
    const repeated = map().getByRole('button', { name: /main\.entry 调用 left\.parse，2 处调用点/ })
    await repeated.click()
    await selectedLine(5, 'main.py')
    assert.equal(evidence.delayed_editor_open_ms, 250)
    await page.locator('#reference-source .cm-content').press('Control+Home')
    await page.waitForFunction(() => [...document.querySelectorAll('#reference-source .cm-activeLineGutter')].some(el => el.textContent.trim() === '1'))
    await repeated.click()
    await selectedLine(5, 'main.py')
    assert.equal(await picker().inputValue(), getSymbol('entry').id, 'locating a call must not refocus to the caller or callee')
    assert.equal(await map().locator('.cg-call-sites li').count(), 2)
    await map().getByRole('button', { name: '定位调用点 main.py 第 6 行', exact: true }).click()
    await selectedLine(6, 'main.py')
    await closeSource(); await shot('02-repeated-call-sites.png')
    await map().getByRole('button', { name: /查看被调用方 left\.parse/ }).click()
    assert.equal(await picker().inputValue(), getSymbol('parse', 'left.py').id)
    assert.equal(await page.locator('#reference-source').isVisible(), false)
    await map().getByRole('button', { name: '定位定义 ↗', exact: true }).click()
    await selectedLine(1, 'left.py', getSymbol('parse', 'left.py').end_line); await closeSource()
    evidence.checks.push('graph arrows read caller to callee; repeated calls share an edge but both locations remain clickable; focusing does not open source')
    await picker().selectOption(getSymbol('recurse').id)
    const recursion = map().getByRole('button', { name: /^自调用，1 处调用点/ })
    await recursion.press('Enter'); await selectedLine(19, 'main.py')
    assert.match(await map().locator('.cg-condition').innerText(), /value > 0/)
    await closeSource(); await shot('03-self-call-loop.png')
    await picker().selectOption(getSymbol('ping').id)
    assert.equal(await map().getByRole('button', { name: /查看调用方 main\.pong/ }).count(), 1)
    assert.equal(await map().getByRole('button', { name: /查看被调用方 main\.pong/ }).count(), 1)
    await shot('04-mutual-call-directions.png')
    evidence.checks.push('self call has a locatable loop and condition; mutual calls keep separate incoming and outgoing nodes')
    await picker().selectOption(getSymbol('shadow').id)
    assert.equal(await map().locator('.cg-node.uncertain').count(), 1)
    assert.equal(await map().getByRole('button', { name: /查看被调用方/ }).count(), 0)
    await map().getByRole('button', { name: /查看未确认目标 parse/ }).click()
    assert.equal(await page.locator('#reference-source').isVisible(), false, 'an unresolved node only opens relation details')
    await map().getByRole('button', { name: '定位调用点 main.py 第 31 行', exact: true }).click()
    await selectedLine(31, 'main.py')
    await closeSource(); await shot('05-shadowed-target-unresolved.png')
    await picker().selectOption(getSymbol('outer').id)
    const nested = program.symbols.find(item => item.qualified_name === 'main.outer.parse')
    assert.ok(nested)
    await map().getByRole('button', { name: /查看被调用方 main\.outer\.parse/ }).click()
    assert.equal(await picker().inputValue(), nested.id)
    evidence.checks.push('same-named files and nested functions navigate by analyzer ID; parameter shadowing remains unresolved')
    await picker().selectOption(getSymbol('hub', 'many.py').id)
    const seen = new Set()
    for (let i = 0; i < 3; i++) {
      const labels = await map().locator('.cg-node:not(.cg-current) .cg-node-name').allTextContents()
      labels.forEach(label => seen.add(label)); assert.ok(labels.length <= 4)
      if (i < 2) await page.getByRole('button', { name: '下一页被调用方', exact: true }).click()
    }
    assert.equal(seen.size, 11)
    await page.getByRole('searchbox', { name: '查找调用图节点', exact: true }).fill('parse')
    await page.getByRole('combobox', { name: '筛选调用图文件', exact: true }).selectOption('left.py')
    assert.equal(await picker().locator('option').count(), 2, 'one current option plus the matching file definition')
    await picker().selectOption(getSymbol('parse', 'left.py').id)
    assert.equal(await map().getByRole('button', { name: /查看调用方 main\.entry/ }).count(), 1, 'file filter cannot erase cross-file callers')
    await page.getByRole('searchbox', { name: '查找调用图节点', exact: true }).fill('')
    await page.getByRole('combobox', { name: '筛选调用图文件', exact: true }).selectOption('')
    await picker().selectOption(getSymbol('entry').id)
    await page.setViewportSize({ width: 1280, height: 900 })
    evidence.compact = await map().evaluate(el => { const r = el.getBoundingClientRect(), canvas = el.querySelector('.cg-canvas'); return { left: r.left, right: r.right, width: r.width, viewport: innerWidth, canvas_width: canvas.clientWidth, canvas_scroll: canvas.scrollWidth } })
    assert.ok(evidence.compact.left >= 0 && evidence.compact.right <= 1281)
    evidence.screenshots.push('06-call-graph-1280.png')
    await page.screenshot({ path: path.join(output, '06-call-graph-1280.png'), style: '.fishing { visibility: hidden; }' })
    evidence.checks.push('all 11 neighbors remain reachable by graph pagination; filtering preserves cross-file relations; 1280px viewport contains the graph with local scrolling')
    assert.deepEqual(evidence.external_requests, []); assert.deepEqual(evidence.paid_requests, []); assert.deepEqual(evidence.page_errors, [])
    evidence.passed = true
    console.log('GRAPH_BROWSER_SMOKE_OK ' + output)
  } catch (error) {
    evidence.error = error.message
    await page.screenshot({ path: path.join(output, 'failure.png') }).catch(() => {})
    throw error
  } finally {
    fs.writeFileSync(path.join(output, 'browser-results.json'), JSON.stringify(evidence, null, 2))
    await browser.close()
  }
}
main().catch(error => { console.error(error); process.exitCode = 1 })
