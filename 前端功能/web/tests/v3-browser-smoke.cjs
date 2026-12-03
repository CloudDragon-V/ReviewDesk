/* Isolated server only. Real local workflow; paid AI request is intercepted explicitly. */
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'C:/Users/hq/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')

async function main() {
  assert.ok(process.env.REVIEWDESK_TEST_URL, 'Set REVIEWDESK_TEST_URL to an isolated server with credentials and real model calls disabled.')
  const base = process.env.REVIEWDESK_TEST_URL
  const output = process.env.REVIEWDESK_TEST_OUTPUT || path.resolve(__dirname, '../../../其它/verification/v3-ui')
  fs.mkdirSync(output, { recursive: true })
  const fixtureRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'reviewdesk-v3-ui-'))
  const projectDir = path.join(fixtureRoot, 'folder_project')
  fs.mkdirSync(path.join(projectDir, '.venv'), { recursive: true })
  fs.mkdirSync(path.join(projectDir, 'node_modules'), { recursive: true })
  fs.writeFileSync(path.join(projectDir, 'main.py'), 'from logic import collect\ncollect()\n')
  fs.writeFileSync(path.join(projectDir, 'logic.py'), 'def collect(items=[]):\n    items.append("V3_SOURCE_MARKER")\n    return items\n')
  fs.writeFileSync(path.join(projectDir, '.venv', 'ignored.py'), 'def ignored(): pass\n')
  fs.writeFileSync(path.join(projectDir, 'node_modules', 'ignored.py'), 'def ignored(): pass\n')
  fs.writeFileSync(path.join(projectDir, 'encoded.py'), Buffer.from([...Buffer.from('# coding: gbk\nname = "'), 0xd6, 0xd0, 0xce, 0xc4, ...Buffer.from('"\n')]))
  const browser = await chromium.launch({ headless: true, channel: process.env.PLAYWRIGHT_CHANNEL || 'msedge' })
  const page = await browser.newPage({ viewport: { width: 1500, height: 1000 }, acceptDownloads: true })
  const errors = [], actions = [], imports = []
  let interceptedAi = 0
  page.on('pageerror', error => errors.push(error.message))
  page.on('request', req => { if (req.url().endsWith('/api/import') && req.method() === 'POST') imports.push(req.postDataJSON()) })
  async function tab(name) { await page.getByRole('navigation', { name: '代码阅读功能' }).getByRole('button', { name, exact: false }).click() }
  try {
    // Fake only the display of configured credentials; no secret is read or stored.
    await page.route('**/api/bootstrap', async route => {
      const response = await route.fetch(), json = await response.json()
      await route.fulfill({ response, json: { ...json, has_key: true } })
    })
    await page.goto(base, { waitUntil: 'networkidle' })
    await page.getByRole('button', { name: '导入 Python 项目', exact: false }).click()
    const dialog = page.getByRole('dialog', { name: '导入 Python 项目' })
    await dialog.locator('input[webkitdirectory]').setInputFiles(projectDir)
    await dialog.getByText('已选择 3 个 Python 文件', { exact: true }).waitFor()
    await dialog.getByRole('button', { name: '导入并建立阅读地图', exact: false }).click()
    await dialog.waitFor({ state: 'hidden', timeout: 30000 })
    await page.getByRole('heading', { name: '先检查问题，再对照代码处理' }).waitFor()
    assert.equal(imports.at(-1).root_prefix, 'folder_project')
    assert.equal(imports.at(-1).new_project, true)
    assert.ok(imports.at(-1).files.find(file => file.path.endsWith('encoded.py')).content.includes('中文'))
    const bootstrap = await (await page.request.get(`${base}/api/bootstrap`)).json()
    const headers = { 'X-ReviewDesk-Token': bootstrap.token }
    async function api(route) {
      const response = await page.request.get(base + route, { headers })
      assert.equal(response.status(), 200, await response.text())
      return response.json()
    }
    const projects = (await api('/api/projects')).projects
    const project = projects.find(item => item.name === 'folder_project')
    const revision = await api(`/api/revisions/${project.latest_revision_id}`)
    assert.equal(revision.sources.length, 3)
    assert.ok(revision.sources.some(file => file.path === 'main.py'))
    assert.ok(revision.program.calls.some(call => call.callee === 'collect' && call.resolved))
    actions.push('real directory upload filters environment files, strictly decodes declared GBK, normalizes root and resolves cross-file import')

    await page.getByRole('button', { name: '本地复查并保存', exact: true }).click()
    await page.getByRole('link', { name: '下载审查 JSON', exact: true }).waitFor({ timeout: 30000 })
    const cards = page.locator('.review-finding')
    await cards.first().getByRole('button', { name: '已确认', exact: true }).click()
    await cards.first().getByRole('button', { name: '已确认', exact: true }).waitFor({ state: 'visible' })
    await page.waitForFunction(() => document.querySelector('.review-finding .button.primary')?.textContent === '已确认')
    await cards.first().getByRole('button', { name: '定位源码', exact: false }).click()
    assert.ok(await page.locator('.source-panel .code-line.selected').count() > 0)
    await page.reload({ waitUntil: 'networkidle' })
    await cards.first().getByRole('button', { name: '已确认', exact: true }).waitFor()
    assert.ok(await cards.first().getByRole('button', { name: '已确认', exact: true }).isDisabled())
    await page.getByLabel('筛选处理状态').selectOption('accepted')
    assert.ok(await cards.count() > 0)
    await page.getByLabel('筛选处理状态').selectOption('ignored')
    assert.equal(await cards.count(), 0)
    await page.getByLabel('筛选处理状态').selectOption('')
    for (const format of ['JSON', 'Markdown']) {
      const pending = page.waitForEvent('download')
      await page.getByRole('link', { name: `下载审查 ${format}`, exact: true }).click()
      const download = await pending
      await download.saveAs(path.join(output, format === 'JSON' ? 'review.json' : 'review.md'))
    }
    assert.ok(JSON.parse(fs.readFileSync(path.join(output, 'review.json'), 'utf8')).findings.some(item => item.status === 'accepted'))
    actions.push('real local review, immutable source location, persisted disposition after reload, status filters and MD/JSON downloads')
    await page.screenshot({ path: path.join(output, 'review.png') })

    await page.getByRole('button', { name: 'DeepSeek 审查 · 先预览', exact: true }).click()
    const preview = page.getByRole('dialog', { name: '确认本次发送范围' })
    await preview.waitFor()
    assert.ok((await preview.locator('.preview-context').innerText()).includes('collect'))
    // Completing an AI flow is a UI-only fixture, never a real provider call.
    const reports = (await api(`/api/reviews?revision_id=${revision.revision_id}`)).reviews
    const saved = await api(`/api/reviews/${reports[0].id}`)
    await page.route('**/api/review', async route => {
      if (!route.request().postDataJSON()?.use_ai) return route.continue()
      assert.ok(route.request().postDataJSON().preview_id)
      interceptedAi++
      await route.fulfill({ json: { job_id: 'explicit-ai-ui-fixture' } })
    })
    await page.route('**/api/jobs/explicit-ai-ui-fixture', route => route.fulfill({ json: { id: 'explicit-ai-ui-fixture', status: 'succeeded', result: { revision_id: revision.revision_id, review_id: saved.id } } }))
    await page.route(`**/api/reviews/${saved.id}`, route => route.fulfill({ json: { ...saved, report: { ...saved.report, mode: 'deepseek' } } }))
    await preview.getByRole('button', { name: '确认范围并发送给 DeepSeek', exact: true }).click()
    await page.getByText('DeepSeek 审查报告', { exact: true }).waitFor()
    assert.equal(interceptedAi, 1)
    await page.unroute('**/api/review')
    await page.unroute('**/api/jobs/explicit-ai-ui-fixture')
    await page.unroute(`**/api/reviews/${saved.id}`)
    actions.push('real review preview; explicit intercepted AI completion fixture with preview_id; zero provider requests')

    await page.locator('.job-history summary').click()
    await page.locator('.job-history').getByRole('button', { name: '打开任务结果', exact: false }).first().click()
    await page.getByRole('heading', { name: '先检查问题，再对照代码处理' }).waitFor()
    await page.getByRole('button', { name: '重新检查快照', exact: true }).click()
    await page.getByText('已重新检查保存的代码快照；上传文件无法自动读取本机改动，请用“导入新版本”更新源码。', { exact: true }).waitFor({ timeout: 30000 })
    actions.push('real task result reopening and explicit upload-snapshot refresh boundary')

    await tab('详细说明书')
    await page.getByLabel('说明深度', { exact: true }).selectOption('summary')
    await page.getByLabel('文件范围', { exact: true }).selectOption('logic.py')
    await page.getByRole('button', { name: '生成本地说明', exact: false }).click()
    await page.locator('.markdown-body').waitFor({ timeout: 30000 })
    await page.locator('.source-reference').first().click()
    assert.ok(await page.locator('.source-panel .code-line.selected').count() > 0)
    actions.push('real file-scoped summary and report-to-source locator')
    assert.deepEqual(errors, [])
    const results = { ok: true, checked_at: new Date().toISOString(), actions, errors, intercepted_ai_fixture_requests: interceptedAi, real_provider_requests: 0 }
    fs.writeFileSync(path.join(output, 'v3-results.json'), JSON.stringify(results, null, 2))
    console.log(JSON.stringify(results, null, 2))
  } catch (error) {
    await page.screenshot({ path: path.join(output, 'failure.png'), fullPage: true })
    fs.writeFileSync(path.join(output, 'v3-results.json'), JSON.stringify({ ok: false, actions, errors, failure: error.stack }, null, 2))
    throw error
  } finally {
    await browser.close()
    // fixtureRoot was allocated by this test, outside user projects.
    assert.equal(path.dirname(path.resolve(fixtureRoot)), path.resolve(os.tmpdir()))
    assert.ok(path.basename(fixtureRoot).startsWith('reviewdesk-v3-ui-'))
    fs.rmSync(fixtureRoot, { recursive: true, force: true })
  }
}
main().catch(error => { console.error(error); process.exitCode = 1 })
