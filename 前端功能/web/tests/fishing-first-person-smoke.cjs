// Behavioral acceptance against a fresh, dedicated loopback service.
// This script never starts/stops the service and blocks external requests.
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'C:/Users/hq/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')

async function main() {
  const base = process.env.REVIEWDESK_TEST_URL
  assert.ok(base && ['127.0.0.1', 'localhost'].includes(new URL(base).hostname), 'dedicated loopback service required')
  const output = process.env.REVIEWDESK_TEST_OUTPUT || path.resolve(__dirname, '../../../其它/evaluation/fishing-first-person')
  fs.mkdirSync(output, { recursive: true })
  const evidence = { passed: false, base, checks: [], screenshots: [], saved_states: [], external_requests: [], page_errors: [], posts: [] }
  const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || 'msedge', headless: true })
  const page = await browser.newPage({ viewport: { width: 1440, height: 960 }, reducedMotion: 'no-preference', deviceScaleFactor: 1 })
  page.setDefaultTimeout(10000)
  let token, failNextSave = false, conflictNextSave = false, lastSaved
  page.on('pageerror', error => evidence.page_errors.push(error.message))
  await page.route('**/*', async route => {
    const request = route.request(), address = new URL(request.url())
    if (['http:', 'https:'].includes(address.protocol) && !['127.0.0.1', 'localhost'].includes(address.hostname)) {
      evidence.external_requests.push(address.origin); return route.abort('blockedbyclient')
    }
    if (address.pathname === '/api/fishing' && request.method() === 'POST') {
      if (failNextSave) { failNextSave = false; return route.fulfill({ status: 503, json: { detail: 'isolated fishing save failure' } }) }
      if (conflictNextSave) { conflictNextSave = false; return route.fulfill({ json: { ...lastSaved, conflict: true } }) }
      evidence.posts.push(request.postDataJSON())
    }
    return route.continue()
  })
  const button = name => page.getByRole('button', { name, exact: true })
  const pond = () => page.locator('.pond-panel .pond')
  const action = () => pond().getAttribute('data-action')
  const waitForAction = expected => page.waitForFunction(value => document.querySelector('.pond-panel .pond')?.dataset.action === value, expected)
  async function state() {
    const response = await page.request.get(base + '/api/fishing', { headers: { 'X-ReviewDesk-Token': token } })
    assert.equal(response.status(), 200)
    lastSaved = await response.json()
    return lastSaved
  }
  async function open() {
    const read = page.waitForResponse(r => new URL(r.url()).pathname === '/api/fishing' && r.request().method() === 'GET')
    await button('打开像素鱼塘').click(); await read
    await pond().waitFor()
  }
  async function shot(name) {
    evidence.screenshots.push(name)
    await page.screenshot({ path: path.join(output, name) })
    if (name === '03-first-person-waiting.png') {
      evidence.screenshots.push('first-person-pond-panel.png')
      await page.locator('.pond-panel').screenshot({ path: path.join(output, 'first-person-pond-panel.png') })
    }
  }
  async function save(name, clickCount = 1) {
    const response = page.waitForResponse(r => new URL(r.url()).pathname === '/api/fishing' && r.request().method() === 'POST')
    await button(name).click({ clickCount, delay: clickCount > 1 ? 10 : 0 })
    const saved = await response
    assert.equal(saved.status(), 200)
    lastSaved = await saved.json()
    evidence.saved_states.push(lastSaved)
    return lastSaved
  }
  async function finishMotion() { await page.clock.fastForward(2000) }
  async function awaitBite(saved) {
    const now = await page.evaluate(() => Date.now())
    await page.clock.fastForward(Math.max(1, saved.state.biteAt - now + 10))
    await button('收竿').waitFor()
  }
  function total(saved) { return Object.values(saved.state.records).reduce((sum, item) => sum + item.count, 0) }
  try {
    await page.clock.install({ time: new Date() })
    await page.goto(base, { waitUntil: 'networkidle' })
    const info = await (await page.request.get(base + '/api/bootstrap')).json()
    token = info.token; evidence.version = info.version; evidence.build_id = info.build_id
    const initial = await state()
    assert.equal(initial.state.biteAt, null, 'test requires a fresh dedicated fishing store')
    assert.equal(total(initial), 0, 'refuse to alter a store with existing catches')
    await open(); await shot('01-first-person-idle.png')
    const cast = await save('抛竿')
    assert.ok(cast.state.biteAt > Date.now())
    await waitForAction('casting')
    assert.equal(await action(), 'casting')
    await shot('02-first-person-casting.png')
    await finishMotion()
    assert.equal(await button('等鱼中').isDisabled(), true)
    await shot('03-first-person-waiting.png')
    await button('收起鱼塘').click(); await open()
    assert.notEqual(await action(), 'casting', 'reopening must not replay a saved cast')
    assert.deepEqual(await state(), cast)
    await page.reload({ waitUntil: 'networkidle' }); await open()
    assert.notEqual(await action(), 'casting', 'loading a saved pending cast must not animate a new throw')
    assert.deepEqual(await state(), cast)
    await awaitBite(cast)
    await shot('04-first-person-ready.png')
    await page.clock.fastForward(2 * 60 * 60 * 1000)
    assert.equal(await button('收竿').isEnabled(), true, 'a ready catch has no input deadline')
    assert.deepEqual(await state(), cast)
    evidence.checks.push('cast survives fold/reload without replay; waiting is disabled and ready catch has no deadline')
    const beforeReelPosts = evidence.posts.length
    const caught = await save('收竿', 2)
    await waitForAction('reeling')
    assert.equal(await action(), 'reeling')
    await shot('05-first-person-reeling.png')
    await finishMotion()
    assert.equal(evidence.posts.length, beforeReelPosts + 1, 'double click cannot settle one catch twice')
    assert.equal(caught.state.biteAt, null); assert.equal(total(caught), 1)
    await page.locator('.catch-slip').waitFor(); await shot('06-first-person-caught.png')
    await page.reload({ waitUntil: 'networkidle' }); await open()
    assert.deepEqual(await state(), caught)
    assert.notEqual(await action(), 'reeling', 'restoring a catch must not replay settlement')
    evidence.checks.push('reel commits one catch even on double click; saved catch and counts survive reload')
    await page.emulateMedia({ reducedMotion: 'reduce' })
    const reducedCast = await save('抛竿')
    await button('等鱼中').waitFor()
    const moving = await pond().evaluate(el => el.getAnimations({ subtree: true }).filter(animation => animation.playState === 'running' && Number(animation.effect?.getTiming().duration) > 1).length)
    assert.equal(moving, 0, 'reduced motion must suppress pond movement')
    await awaitBite(reducedCast)
    await shot('07-reduced-motion-ready.png')
    const reducedCatch = await save('收竿')
    assert.equal(total(reducedCatch), 2)
    await button('抛竿').waitFor()
    await page.waitForFunction(() => document.querySelector('.rod-button')?.disabled === false)
    assert.equal(await button('抛竿').isEnabled(), true, 'reduced motion must not wait for a visual animation')
    evidence.checks.push('reduced motion shows the same ready/result states without moving animations or delayed controls')
    failNextSave = true
    const failure = page.waitForResponse(r => new URL(r.url()).pathname === '/api/fishing' && r.request().method() === 'POST')
    await button('抛竿').click(); assert.equal((await failure).status(), 503)
    await button('重新读取').waitFor()
    assert.notEqual(await action(), 'casting'); assert.deepEqual(await state(), reducedCatch)
    await button('重新读取').click(); await button('抛竿').waitFor()
    conflictNextSave = true
    await save('抛竿')
    await page.locator('.pond-message').filter({ hasText: '另一个窗口' }).waitFor()
    assert.notEqual(await action(), 'casting'); assert.deepEqual(await state(), reducedCatch)
    evidence.checks.push('failed/conflicting saves preserve progress and do not show a successful cast')
    await page.setViewportSize({ width: 800, height: 500 })
    const bounds = await page.locator('.pond-panel').boundingBox()
    evidence.compact_bounds = bounds
    assert.ok(bounds.x >= 0 && bounds.y >= 0 && bounds.x + bounds.width <= 800 && bounds.y + bounds.height <= 500)
    await shot('08-compact-first-person-panel.png')
    assert.deepEqual(evidence.external_requests, []); assert.deepEqual(evidence.page_errors, [])
    evidence.passed = true
    console.log('FISHING_FIRST_PERSON_SMOKE_OK ' + output)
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
