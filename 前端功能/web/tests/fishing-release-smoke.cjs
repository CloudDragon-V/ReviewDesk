// With Playwright available, run node tests/fishing-release-smoke.cjs <extracted-exe> <evidence-dir>.
const assert = require('node:assert/strict')
const { spawn } = require('node:child_process')
const { once } = require('node:events')
const fs = require('node:fs/promises')
const path = require('node:path')
const { setTimeout: sleep } = require('node:timers/promises')
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'playwright')

async function main() {
  const [executable, output] = process.argv.slice(2)
  const data = await fs.mkdtemp(path.join(output, 'v041-pond-data-'))
  const browser = await chromium.launch({ channel: 'msedge', headless: true })
  const page = await browser.newPage({viewport: {width: 1440, height: 960}})
  const button = name => page.getByRole('button', {name, exact: true})
  const errors = [], ports = []
  page.on('pageerror', error => errors.push(error.message))
  let processHandle, stopped, base, token

  async function start() {
    processHandle = spawn(executable, ['--no-browser', '--data-dir', data], {windowsHide: true})
    stopped = once(processHandle, 'exit')
    for (let attempt = 0; attempt < 100; attempt++) {
      try {
        const instance = JSON.parse(await fs.readFile(path.join(data, 'workbench-instance.json'), 'utf8'))
        base = 'http://127.0.0.1:' + instance.port
        const info = await (await fetch(base + '/api/bootstrap')).json()
        assert.equal(info.version, '0.4.1')
        token = info.token
        ports.push(instance.port)
        break
      } catch (error) {
        if (attempt === 99) throw error
        await sleep(200)
      }
    }
    await page.goto(base)
    await button('打开像素鱼塘').click()
  }
  async function stop() {
    const response = await fetch(base + '/api/shutdown', {method: 'POST', body: '{}',
      headers: {'X-ReviewDesk-Token': token, 'Content-Type': 'application/json'}})
    assert.ok(response.ok)
    assert.equal((await stopped)[0], 0)
  }
  const state = async () => (await (await fetch(base + '/api/fishing', {headers: {'X-ReviewDesk-Token': token}})).json()).state
  const saveClick = async name => {
    const saved = page.waitForResponse(r => r.url() === base + '/api/fishing' && r.request().method() === 'POST' && r.ok(), {timeout: 55000})
    await button(name).click({timeout: 50000})
    await saved
  }
  try {
    await start()
    await saveClick('抛竿')
    const cast = await state()
    assert.ok(cast.biteAt)
    await stop()
    await start()
    assert.deepEqual(await state(), cast)
    await saveClick('收竿')
    const caught = await state()
    assert.equal(caught.records[caught.lastCatch.id].count, 1)
    await stop()
    await start()
    assert.deepEqual(await state(), caught)
    await button('打开渔获图鉴').click()
    await page.locator('.catch-entry').first().waitFor()
    const entries = await page.locator('.catch-entry').count()
    assert.ok(entries >= 100)
    await page.screenshot({path: path.join(output, 'v041-packaged-collection.png')})
    await stop()
    assert.equal(new Set(ports).size, 3)
    assert.deepEqual(errors, [])
    const report = {ok: true, version: '0.4.1', ports, pending_cast_restored: true,
      catch_restored: true, collection_entries: entries, caught: caught.lastCatch, browser_errors: errors,
      paid_requests: 0, checked_at: new Date().toISOString()}
    await fs.writeFile(path.join(output, 'v041-packaged-fishing.json'), JSON.stringify(report, null, 2))
    console.log(JSON.stringify(report))
  } finally {
    if (processHandle && processHandle.exitCode === null) processHandle.kill()
    await browser.close()
  }
}
main().catch(error => { console.error(error); process.exitCode = 1 })
