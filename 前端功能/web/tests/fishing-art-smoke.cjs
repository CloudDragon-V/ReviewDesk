// Usage: node fishing-art-smoke.cjs <fresh-loopback-url> <evidence-directory>
// Uses only a dedicated empty store. Never starts/stops the service, runs source, or calls AI.
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'C:/Users/hq/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { pathToFileURL } = require('node:url')

async function main() {
  const base = process.argv[2] || process.env.REVIEWDESK_TEST_URL
  const outputArg = process.argv[3] || process.env.REVIEWDESK_TEST_OUTPUT
  assert.ok(base && outputArg, 'Supply the fresh isolated service URL and evidence directory')
  const address = new URL(base)
  assert.ok(address.protocol === 'http:' && ['127.0.0.1', 'localhost'].includes(address.hostname))
  assert.equal(address.username + address.password + address.search + address.hash, '')
  assert.equal(address.pathname, '/')
  const output = path.resolve(outputArg)
  fs.mkdirSync(output, { recursive: true })
  assert.equal(fs.existsSync(path.join(output, 'browser-results.json')), false, 'Preserve previous evidence; choose a new output directory')
  const { catalog, qualities } = await import(pathToFileURL(path.resolve(__dirname, '../src/fishing.js')).href)
  const evidence = { passed: false, url: address.origin, checks: [], screenshots: [], assets: [],
    network_assets: [], external_requests: [], forbidden_requests: [], page_errors: [], http_errors: [],
    saves: [], intentional_resource_failures: [], fallback_cases: [], no_paid_api: true, source_executed: false, fixture_seeded: false }
  let blockedAssetPath = null
  const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || 'msedge', headless: true })
  const page = await browser.newPage({ viewport: { width: 1440, height: 960 }, deviceScaleFactor: 1, reducedMotion: 'no-preference' })
  page.setDefaultTimeout(15000)
  const button = name => page.getByRole('button', { name, exact: true })
  const panel = () => page.locator('.pond-panel')
  const pond = () => panel().locator('.pond')
  const total = saved => Object.values(saved.state.records).reduce((sum, item) => sum + item.count, 0)
  page.on('pageerror', error => evidence.page_errors.push(error.message))
  page.on('response', response => {
    const url = new URL(response.url())
    if (url.origin !== address.origin) return
    if (response.status() >= 400) evidence.http_errors.push({ path: url.pathname, status: response.status() })
    if (/\.(?:png|webp|jpe?g|gif|avif)$/i.test(url.pathname)) {
      evidence.network_assets.push({ path: url.pathname, status: response.status(), content_type: response.headers()['content-type'] })
    }
  })
  await page.route('**/*', async route => {
    const request = route.request(), url = new URL(request.url())
    if (['http:', 'https:'].includes(url.protocol) && url.origin !== address.origin) {
      evidence.external_requests.push(url.origin)
      return route.abort('blockedbyclient')
    }
    if (blockedAssetPath === url.pathname) {
      evidence.intentional_resource_failures.push(url.pathname)
      return route.abort('blockedbyclient')
    }
    if (url.pathname.startsWith('/api/') && !['GET', 'HEAD'].includes(request.method())) {
      if (url.pathname !== '/api/fishing' || request.method() !== 'POST') {
        evidence.forbidden_requests.push({ path: url.pathname, method: request.method() })
        return route.abort('blockedbyclient')
      }
      const data = request.postDataJSON()
      evidence.saves.push({ revision: data.revision, record_count: Object.keys(data.state.records).length,
        pending: data.state.biteAt !== null, synthetic: evidence.fixture_seeded })
    }
    return route.continue()
  })
  async function api(route, payload) {
    assert.ok(route === '/fishing' || (route === '/projects' && payload === undefined))
    return page.evaluate(async ({ route, payload }) => {
      const bootstrap = await (await fetch('/api/bootstrap')).json()
      const response = await fetch('/api' + route, { method: payload === undefined ? 'GET' : 'POST',
        headers: { 'X-ReviewDesk-Token': bootstrap.token, 'Content-Type': 'application/json' },
        ...(payload === undefined ? {} : { body: JSON.stringify(payload) }) })
      if (!response.ok) throw new Error('Isolated fixture API failed: ' + response.status)
      return response.json()
    }, { route, payload })
  }
  async function open() {
    const read = page.waitForResponse(r => new URL(r.url()).pathname === '/api/fishing' && r.request().method() === 'GET')
    await button('打开像素鱼塘').click()
    assert.equal((await read).status(), 200)
    await panel().waitFor()
  }
  async function saveClick(name, double = false) {
    const saved = page.waitForResponse(r => new URL(r.url()).pathname === '/api/fishing' && r.request().method() === 'POST')
    await button(name).click({ clickCount: double ? 2 : 1, delay: double ? 15 : 0 })
    const response = await saved
    assert.equal(response.status(), 200)
    return response.json()
  }
  async function screenshot(name) {
    await page.screenshot({ path: path.join(output, name + '.png') })
    await panel().screenshot({ path: path.join(output, name + '-panel.png') })
    evidence.screenshots.push(name + '.png', name + '-panel.png')
  }
  async function textures(selector, label) {
    const result = await page.locator(selector).evaluateAll(async roots => {
      const urls = new Set()
      for (const root of roots) for (const element of [root, ...root.querySelectorAll('*')]) {
        if (element.tagName.toLowerCase() === 'img') urls.add(element.currentSrc || element.src)
        if (element.tagName.toLowerCase() === 'image') urls.add(element.getAttribute('href') || element.getAttribute('xlink:href'))
        for (const match of getComputedStyle(element).backgroundImage.matchAll(/url\(["']?([^"')]+)["']?\)/g)) urls.add(match[1])
      }
      const raster = [...urls].filter(url => url && (/^data:image\/(?:png|webp|jpeg|gif|avif);/i.test(url) || /\.(?:png|webp|jpe?g|gif|avif)(?:$|[?#])/i.test(url)))
      return Promise.all(raster.map(async url => {
        const image = new Image()
        image.src = url
        await image.decode()
        return { url: url.startsWith('data:') ? 'embedded-raster:' + url.length : new URL(url, location.href).pathname,
          width: image.naturalWidth, height: image.naturalHeight }
      }))
    })
    assert.ok(result.length > 0, label + ' must render a generated raster texture, not only the previous vector art')
    assert.ok(result.every(item => item.width > 0 && item.height > 0), label + ' textures must decode')
    await page.waitForFunction(selector => [...document.querySelectorAll(selector)].every(element => element.dataset.art === 'generated'), selector)
    evidence.assets.push({ label, decoded: result })
  }
  async function noMotion() {
    const moving = await panel().evaluate(element => element.getAnimations({ subtree: true })
      .filter(animation => animation.playState === 'running' && Number(animation.effect?.getTiming().duration) > 1).length)
    assert.equal(moving, 0, 'reduced motion must suppress moving animations throughout the panel')
  }
  async function awaitBite(saved) {
    const now = await page.evaluate(() => Date.now())
    await page.clock.fastForward(Math.max(1, saved.state.biteAt - now + 20))
    await button('收竿').waitFor()
  }
  async function panelFits(viewport) {
    const bounds = await panel().boundingBox()
    assert.ok(bounds.x >= -0.5 && bounds.y >= -0.5 && bounds.x + bounds.width <= viewport.width + 0.5 && bounds.y + bounds.height <= viewport.height + 0.5,
      'pond panel must fit the viewport')
    const widths = await panel().evaluate(element => ({ scroll: element.scrollWidth, client: element.clientWidth }))
    assert.ok(widths.scroll <= widths.client + 1, 'pond contents must not overflow horizontally')
    return { viewport, bounds, widths }
  }
  try {
    await page.clock.install({ time: new Date() })
    await page.goto(address.origin, { waitUntil: 'networkidle' })
    const info = await page.evaluate(async () => { const data = await (await fetch('/api/bootstrap')).json(); return { version: data.version, build_id: data.build_id } })
    Object.assign(evidence, info)
    evidence.frontend_assets = await page.locator('script[src],link[rel="stylesheet"]').evaluateAll(elements => elements.map(element => element.getAttribute('src') || element.getAttribute('href')))
    if (process.env.REVIEWDESK_EXPECT_VERSION) assert.equal(info.version, process.env.REVIEWDESK_EXPECT_VERSION)
    assert.deepEqual((await api('/projects')).projects, [], 'refuse a store with projects; use a dedicated fixture directory')
    const initial = await api('/fishing')
    assert.equal(initial.state.biteAt, null)
    assert.equal(total(initial), 0, 'refuse to change a store with existing catches')
    await open()
    await textures('.pond-panel .pond', 'first-person pond')
    evidence.asset_roles = await pond().evaluate(element => ({
      scenery: new URL(element.querySelector('.pond-scenery').getAttribute('href'), location.href).pathname,
      rod: new URL(element.querySelector('.rod-art').getAttribute('href'), location.href).pathname,
    }))
    await screenshot('01-art-idle')
    const cast = await saveClick('抛竿')
    await page.waitForFunction(() => document.querySelector('.pond-panel .pond')?.dataset.action === 'casting')
    assert.equal(await button('等鱼中').isDisabled(), true)
    await screenshot('02-art-casting')
    await page.clock.fastForward(1500)
    await awaitBite(cast)
    await screenshot('03-art-ready')
    const postsBefore = evidence.saves.length
    const caught = await saveClick('收竿', true)
    await page.waitForFunction(() => document.querySelector('.pond-panel .pond')?.dataset.action === 'reeling')
    await page.clock.fastForward(1500)
    assert.equal(total(caught), 1)
    assert.equal(evidence.saves.length, postsBefore + 1)
    const caughtItem = catalog.find(item => item.id === caught.state.lastCatch.id)
    assert.ok(caughtItem)
    assert.ok((await page.locator('.catch-slip').innerText()).includes(caughtItem.name))
    await textures('.catch-slip .catch-sprite', 'real catch')
    await screenshot('04-real-catch')
    evidence.actual_catch = { id: caughtItem.id, name: caughtItem.name, count: 1 }
    evidence.checks.push('real cast/reel persists exactly one catch despite double click; scene and caught-item textures decode')

    await button('打开渔获图鉴').click()
    assert.equal(await page.locator('.catch-entry').count(), catalog.length)
    assert.equal(await page.locator('.catch-entry.locked').count(), catalog.length - 1)
    assert.equal(await page.locator('.catch-entry.locked .catch-sprite').count(), 0)
    await page.getByRole('checkbox', { name: '只看已发现' }).check()
    assert.equal(await page.locator('.catch-entry').count(), 1)
    await button('读' + caughtItem.name + '的札记').click()
    assert.equal(await page.locator('.book-note').textContent(), caughtItem.name + '　' + caughtItem.note)
    await screenshot('05-real-catch-journal')
    assert.deepEqual(await api('/fishing'), caught, 'album browsing must not mutate the save')
    await page.keyboard.press('Escape')
    assert.equal(await button('打开像素鱼塘').evaluate(element => element === document.activeElement), true)
    await page.reload({ waitUntil: 'networkidle' })
    await open()
    assert.deepEqual(await api('/fishing'), caught)
    assert.equal(await pond().getAttribute('data-action'), 'idle')
    evidence.checks.push('locked entries stay hidden; discovered filter and note work without writes; reload restores catch without replay')

    await page.emulateMedia({ reducedMotion: 'reduce' })
    const reducedCast = await saveClick('抛竿')
    assert.equal(await pond().getAttribute('data-action'), 'idle')
    await noMotion()
    await awaitBite(reducedCast)
    await noMotion()
    await screenshot('06-reduced-motion-ready')
    const reducedCatch = await saveClick('收竿')
    assert.equal(total(reducedCatch), 2)
    await button('抛竿').waitFor()
    assert.equal(await button('抛竿').isEnabled(), true)
    assert.equal(await pond().getAttribute('data-action'), 'idle')
    await noMotion()
    evidence.checks.push('reduced motion preserves ready/catch states without animation or a control delay')

    // Explicit synthetic collection for visual coverage: these are not earned catches.
    evidence.fixture_seeded = true
    const records = Object.fromEntries(catalog.map(item => [item.id, { count: 1, best: item.minSize }]))
    const seeded = await api('/fishing', { revision: reducedCatch.revision,
      state: { biteAt: null, records, lastCatch: { id: caughtItem.id, size: caughtItem.minSize } } })
    assert.equal(seeded.conflict, false)
    evidence.synthetic_collection = { entries: catalog.length, purpose: 'texture and collection UI coverage only; not earned catches' }
    await page.reload({ waitUntil: 'networkidle' })
    await open()
    await button('打开渔获图鉴').click()
    assert.equal(await page.locator('.catch-entry').count(), catalog.length)
    assert.equal(await page.locator('.catch-entry.locked').count(), 0)
    await textures('.catch-entry .catch-sprite', 'all synthetic collection textures')
    Object.assign(evidence.asset_roles, await page.locator('.catch-entry .catch-sprite').evaluateAll(elements => Object.fromEntries(elements.map(element => [
      element.dataset.artTile.split(':')[0] + '_atlas', new URL(element.querySelector('image').getAttribute('href'), location.href).pathname,
    ]))))
    for (const quality of qualities) {
      await button(quality.name).click()
      const expected = catalog.filter(item => item.quality === quality.id)
      assert.equal(await page.locator('.catch-entry').count(), expected.length)
      const names = await page.locator('.catch-entry > b').allTextContents()
      assert.deepEqual(names, expected.map(item => item.name))
      await screenshot('07-collection-' + quality.id)
    }
    await button('全部').click()
    evidence.checks.push('synthetic complete collection renders every item and all five quality filters with exact names/counts')

    evidence.narrow_layouts = []
    for (const viewport of [{ width: 390, height: 844 }, { width: 320, height: 540 }, { width: 800, height: 420 }]) {
      await page.setViewportSize(viewport)
      evidence.narrow_layouts.push(await panelFits(viewport))
      const last = catalog[catalog.length - 1]
      await button('读' + last.name + '的札记').click()
      assert.equal(await page.locator('.book-note').textContent(), last.name + '　' + last.note)
      await panel().evaluate(element => { element.scrollTop = 0 })
      await screenshot('08-collection-' + viewport.width + 'x' + viewport.height)
      await button('返回池边').click()
      await button('抛竿').scrollIntoViewIfNeeded()
      assert.equal(await button('抛竿').isEnabled(), true)
      await screenshot('09-pond-' + viewport.width + 'x' + viewport.height)
      await button('打开渔获图鉴').click()
      await button('读' + last.name + '的札记').click()
    }
    assert.deepEqual(await api('/fishing'), seeded)
    evidence.checks.push('390px/320px widths and 420px short viewport fit, scroll, expose notes and keep the cast control reachable')

    // Abort exact rendered asset URLs (including Vite hashes), never substitute a successful load.
    await page.setViewportSize({ width: 1440, height: 960 })
    for (const role of ['scenery', 'rod', 'catch_atlas', 'relic_atlas']) {
      blockedAssetPath = evidence.asset_roles[role]
      assert.ok(blockedAssetPath)
      const failuresBefore = evidence.intentional_resource_failures.length
      await page.reload({ waitUntil: 'networkidle' })
      await open()
      const before = await api('/fishing')
      if (role.endsWith('_atlas')) {
        await button('打开渔获图鉴').click()
        const atlas = role.split('_')[0]
        const selector = '.catch-entry .catch-sprite[data-art-tile^="' + atlas + ':"]'
        await page.waitForFunction(selector => {
          const sprites = [...document.querySelectorAll(selector)]
          return sprites.length > 0 && sprites.every(element => element.dataset.art === 'fallback' && !element.querySelector('image'))
        }, selector)
        assert.ok(await page.locator(selector + ' path').count() > 0, 'failed atlas must retain visible vector silhouettes')
        await page.locator(selector).first().scrollIntoViewIfNeeded()
        await screenshot('10-fallback-' + role + '-collection')
        await button('返回池边').click()
      }
      if (role === 'scenery' || role === 'rod') {
        await page.waitForFunction(() => document.querySelector('.pond-panel .pond')?.dataset.art !== 'generated')
        assert.equal(await pond().locator('image').count(), 0)
      }
      const fallbackCast = await saveClick('抛竿')
      await button('等鱼中').waitFor()
      if (role !== 'relic_atlas') {
        await page.waitForFunction(() => document.querySelector('.pond-panel .pond')?.dataset.art !== 'generated')
        assert.equal(await pond().getAttribute('data-art'), null)
      } else assert.equal(await pond().getAttribute('data-art'), 'generated')
      await awaitBite(fallbackCast)
      await screenshot('11-fallback-' + role + '-ready')
      const fallbackCatch = await saveClick('收竿')
      await button('抛竿').waitFor()
      assert.equal(total(fallbackCatch), total(before) + 1)
      assert.equal(await button('抛竿').isEnabled(), true)
      assert.ok(evidence.intentional_resource_failures.length > failuresBefore, 'failure case must actually block its requested texture')
      evidence.fallback_cases.push({ role, path: blockedAssetPath, blocked_requests: evidence.intentional_resource_failures.length - failuresBefore,
        vector_fallback_visible: true, continued_cast_and_catch: true, count_before: total(before), count_after: total(fallbackCatch) })
    }
    blockedAssetPath = null
    const afterFallbacks = await api('/fishing')
    await page.reload({ waitUntil: 'networkidle' })
    await open()
    await textures('.pond-panel .pond', 'scene restored after intentional resource failures')
    await button('打开渔获图鉴').click()
    await textures('.catch-entry .catch-sprite', 'collection restored after intentional resource failures')
    assert.deepEqual(await api('/fishing'), afterFallbacks)
    evidence.checks.push('scenery/rod/catch/relic image failures are intentionally blocked, use visible vector fallback and preserve cast/reel; reload restores art')
    assert.deepEqual(evidence.http_errors, [])
    assert.deepEqual(evidence.external_requests, [])
    assert.deepEqual(evidence.forbidden_requests, [])
    assert.deepEqual(evidence.page_errors, [])
    evidence.passed = true
    console.log('FISHING_ART_SMOKE_OK ' + output)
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
