// Real browser + isolated loopback backend; fixed demo only, no model request.
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'C:/Users/hq/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')

async function main() {
  const base = process.env.REVIEWDESK_TEST_URL || 'http://127.0.0.1:8897'
  assert.ok(['127.0.0.1', 'localhost'].includes(new URL(base).hostname), 'isolated loopback service required')
  const output = process.env.REVIEWDESK_TEST_OUTPUT || path.resolve(__dirname, '../../../tmp/generation-v1-ui-results')
  fs.mkdirSync(output, { recursive: true })
  const browser = await chromium.launch({ headless: true, channel: process.env.PLAYWRIGHT_CHANNEL || 'msedge' })
  const page = await browser.newPage({ viewport: { width: 1480, height: 1000 }, deviceScaleFactor: 1 })
  page.setDefaultTimeout(30000)
  const errors = [], failures = [], externalRequests = [], generationCalls = [], responses = []
  page.on('pageerror', error => errors.push(error.message))
  page.on('request', request => {
    const address = new URL(request.url())
    if (!['127.0.0.1', 'localhost'].includes(address.hostname)) externalRequests.push(address.origin)
    if (request.method() === 'POST' && address.pathname.startsWith('/api/generation/')) {
      const payload = request.postDataJSON()
      generationCalls.push({ route: address.pathname, payload })
    }
  })
  page.on('response', async response => {
    const route = new URL(response.url()).pathname
    if (response.status() >= 400) failures.push({ status: response.status(), route })
    if (route.startsWith('/api/generation/') || route.startsWith('/api/jobs/')) {
      try { responses.push({ route, data: await response.json() }) } catch { }
    }
  })
  async function api(route) {
    return page.evaluate(async route => {
      const bootstrap = await (await fetch('/api/bootstrap')).json()
      const response = await fetch('/api' + route, { headers: { 'X-ReviewDesk-Token': bootstrap.token } })
      if (!response.ok) throw new Error(await response.text())
      return response.json()
    }, route)
  }
  const sourceMap = revision => Object.fromEntries(revision.sources.map(source => [source.path, source.content]))
  async function screenshot(name) { await page.screenshot({ path: path.join(output, name) }) }
  try {
    await page.goto(base, { waitUntil: 'networkidle' })
    await page.locator('.status-connection').getByText('本地已连接', { exact: true }).waitFor()
    const entry = page.getByRole('button', { name: '生成需求块', exact: true })
    if (await entry.count()) await entry.click()
    else await page.getByRole('button', { name: '体验需求块生成', exact: true }).click()
    let modal = page.getByRole('dialog', { name: '生成需求块', exact: true })
    await page.waitForFunction(() => {
      const button = [...document.querySelectorAll('.generation-dialog button')].find(item => item.textContent === '体验生成示例')
      return button && !button.disabled
    })
    // Re-running against this isolated directory opens its previously generated
    // project first. "No requirements" is an expected local preflight response.
    const initialPreflightFailures = failures.splice(0)
    for (const item of initialPreflightFailures) assert.deepEqual(item, { status: 400, route: '/api/generation/preview' })
    await modal.getByRole('button', { name: '体验生成示例', exact: true }).click()
    // The first modal closes while the demo is imported, then reopens in demo mode.
    await page.waitForFunction(() => document.querySelector('.generation-dialog select[aria-label="需求生成方式"]')?.value === 'demo')
    modal = page.getByRole('dialog', { name: '生成需求块', exact: true })
    await modal.getByRole('button', { name: '生成示例代码', exact: true }).waitFor({ state: 'visible' })
    await page.waitForFunction(() => !document.querySelector('.generation-dialog .generation-working'))
    assert.ok(await modal.locator('.generation-block-list button').count() >= 1)
    const projects = await api('/projects')
    const latest = projects.projects[0]
    const beforeId = latest.latest_revision_id
    const before = await api('/revisions/' + beforeId)
    assert.equal(before.sources.length, 3)
    assert.ok(Object.values(sourceMap(before)).some(content => content.includes('##')))
    await screenshot('01-requirements-scanned.png')
    const afterScan = await api('/revisions/' + beforeId)
    assert.deepEqual(sourceMap(afterScan), sourceMap(before), 'scan must not modify sources')
    assert.equal((await api('/projects')).projects.find(project => project.id === latest.id).latest_revision_id, beforeId)

    await modal.getByRole('button', { name: '生成示例代码', exact: true }).click()
    modal = page.getByRole('dialog', { name: '检查这次代码改动', exact: true })
    await modal.getByRole('button', { name: '应用全部改动', exact: true }).waitFor()
    await page.waitForFunction(() => !document.querySelector('.generation-dialog .generation-working'))
    assert.equal(await modal.locator('.generation-diff-files button').count(), 3)
    assert.ok(await modal.locator('.generation-diff .added').count() > 0)
    assert.ok(await modal.locator('.generation-diff .removed').count() > 0)
    assert.equal((await api('/projects')).projects.find(project => project.id === latest.id).latest_revision_id, beforeId, 'generation must not create a code revision')
    assert.deepEqual(sourceMap(await api('/revisions/' + beforeId)), sourceMap(before))
    await screenshot('02-code-diff.png')

    await modal.getByRole('button', { name: '函数与参数', exact: true }).click()
    await modal.locator('.generation-symbols table').waitFor()
    const symbolText = await modal.locator('.generation-symbols').innerText()
    assert.match(symbolText, /risk/)
    assert.match(symbolText, /matches_risk|visible_findings|show_results/)
    await screenshot('03-functions-parameters.png')

    await modal.getByRole('button', { name: '调用关系', exact: true }).click()
    assert.equal(await modal.locator('.generation-graph-pair svg').count(), 2)
    assert.ok(await modal.locator('.generation-graph-pair svg g').count() > 0)
    const graphCounts = await modal.locator('.generation-graph-pair svg').evaluateAll(items => items.map(svg => ({ nodes: svg.querySelectorAll('g').length, edges: svg.querySelectorAll('path[marker-end]').length })))
    assert.ok(graphCounts[1].edges > graphCounts[0].edges, 'the new helper must add a real static call edge')
    await screenshot('04-before-after-calls.png')

    await modal.getByRole('button', { name: '最小记事本', exact: true }).click()
    const memories = await modal.locator('.generation-memory-pair pre').allTextContents()
    assert.equal(memories.length, 2)
    assert.notEqual(memories[0], memories[1])
    assert.match(memories[1], /risk|matches_risk/)
    await screenshot('05-before-after-notebook.png')
    await modal.getByRole('button', { name: '应用全部改动', exact: true }).click()
    await page.locator('.generation-dialog').waitFor({ state: 'detached' })
    await page.waitForFunction(() => !document.querySelector('.status-job'))
    await page.getByText('需求块已生成，源码与最小记事本已保存为新版本。仅完成编译与静态检查，未运行项目。', { exact: true }).waitFor()
    const afterProject = (await api('/projects')).projects.find(project => project.id === latest.id)
    assert.notEqual(afterProject.latest_revision_id, beforeId)
    const after = await api('/revisions/' + afterProject.latest_revision_id)
    const afterFiles = sourceMap(after)
    assert.match(afterFiles['controller.py'], /risk/)
    assert.match(afterFiles['models.py'], /def matches_risk/)
    assert.match(afterFiles['result_view.py'], /matches_risk/)
    assert.notDeepEqual(afterFiles, sourceMap(before))
    assert.deepEqual(sourceMap(await api('/revisions/' + beforeId)), sourceMap(before), 'old revision remains immutable')
    const notebook = await api('/generation/notebook/' + afterProject.latest_revision_id)
    assert.match(notebook.memory, /risk|matches_risk/)
    assert.deepEqual(notebook.requirements, [])
    await screenshot('06-applied-workspace.png')
    const generateRequests = generationCalls.filter(item => item.route.endsWith('/generate'))
    assert.equal(generateRequests.length, 1)
    const consumedPreview = responses.find(item => item.route === '/api/generation/preview' && item.data.preview_id === generateRequests[0].payload.preview_id)
    assert.equal(consumedPreview?.data.mode, 'demo', 'only fixed offline demo may be generated')
    assert.deepEqual(errors, [])
    assert.deepEqual(failures, [])
    assert.deepEqual(externalRequests, [])
    fs.writeFileSync(path.join(output, 'browser-results.json'), JSON.stringify({ ok: true, checked_at: new Date().toISOString(),
      before_revision: beforeId, after_revision: afterProject.latest_revision_id,
      files: Object.keys(afterFiles), graph_counts: graphCounts, generated_mode: 'demo', real_provider_requests: 0,
      scan_preserved_sources: true, generate_preserved_sources: true, historical_revision_preserved: true,
      notebook_updated: true, remaining_requirements: 0, errors, failures, initial_preflight_failures: initialPreflightFailures, external_requests: externalRequests,
      screenshots: ['01-requirements-scanned.png', '02-code-diff.png', '03-functions-parameters.png', '04-before-after-calls.png', '05-before-after-notebook.png', '06-applied-workspace.png'] }, null, 2))
    console.log('GENERATION_BROWSER_SMOKE_OK ' + output)
  } catch (error) {
    await screenshot('failure.png').catch(() => {})
    fs.writeFileSync(path.join(output, 'failure.json'), JSON.stringify({ message: error.message, errors, failures, generationCalls, externalRequests }, null, 2))
    throw error
  } finally { await browser.close() }
}
main().catch(error => { console.error(error); process.exitCode = 1 })
