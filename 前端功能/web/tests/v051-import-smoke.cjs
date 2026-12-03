// Verify the real 1500-file browser upload against an isolated frozen app.
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'C:/Users/hq/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')

async function main() {
  const base = process.env.REVIEWDESK_TEST_URL
  assert.ok(base && ['127.0.0.1', 'localhost'].includes(new URL(base).hostname), 'isolated loopback service required')
  const fixture = JSON.parse(fs.readFileSync(process.env.REVIEWDESK_TEST_FIXTURE, 'utf8'))
  const output = process.env.REVIEWDESK_TEST_OUTPUT
  assert.equal(fixture.files.length, 1501)
  fs.mkdirSync(output, { recursive: true })
  const browser = await chromium.launch({ headless: true, channel: process.env.PLAYWRIGHT_CHANNEL || 'msedge' })
  const page = await browser.newPage({ viewport: { width: 1500, height: 1050 } })
  page.setDefaultTimeout(30000)
  const errors = [], failures = [], uploads = []
  let modelRequests = 0
  page.on('pageerror', error => errors.push(error.message))
  page.on('response', response => { if (response.status() >= 400) failures.push({ status: response.status(), path: new URL(response.url()).pathname }) })
  page.on('request', request => {
    const route = new URL(request.url()).pathname
    if (request.method() !== 'POST') return
    if (route === '/api/import') uploads.push(request.postDataJSON().files.length)
    if (['/api/review', '/api/manual'].includes(route) && request.postDataJSON()?.use_ai) modelRequests++
  })
  async function get(route) {
    return page.evaluate(async route => {
      const bootstrap = await (await fetch('/api/bootstrap')).json()
      const response = await fetch('/api' + route, { headers: { 'X-ReviewDesk-Token': bootstrap.token } })
      if (!response.ok) throw new Error(await response.text())
      return response.json()
    }, route)
  }
  try {
    await page.goto(base, { waitUntil: 'networkidle' })
    await page.locator('.import-button').click()
    let modal = page.getByRole('dialog')
    await modal.getByLabel('项目名称', { exact: true }).fill('0.5.1 · 1500 文件边界验收')
    await modal.locator('input[type=file]:not([webkitdirectory])').setInputFiles(fixture.files.slice(0, 1500))
    await modal.getByText('已选择 1500 个 Python 文件', { exact: true }).waitFor()
    await page.screenshot({ path: path.join(output, '01-selected-1500.png') })
    await modal.getByRole('button', { name: '导入并建立阅读地图 →', exact: true }).click()
    await page.locator('.project-heading').getByText('1500 个文件', { exact: false }).waitFor({ timeout: 120000 })
    await page.waitForFunction(() => !document.querySelector('.task-progress'))
    assert.deepEqual(uploads, [1500], 'browser must send all 1500 files once')
    const revisionId = await page.getByLabel('切换代码版本').inputValue()
    const revision = await get('/revisions/' + revisionId)
    assert.equal(revision.sources.length, 1500)
    assert.equal(revision.program.files.length, 1500)
    const finalPath = path.basename(fixture.files[1499])
    const last = revision.sources.find(source => source.path === finalPath)
    assert.ok(last?.content.includes('entry_1499'), 'last source must survive import and persistence')
    assert.equal(await page.getByLabel('选择源码文件').locator('option').count(), 1500)
    await page.getByLabel('选择源码文件').selectOption(finalPath)
    await page.getByLabel('Python 源代码').getByText('entry_1499', { exact: false }).waitFor()
    await page.screenshot({ path: path.join(output, '02-imported-last-file.png') })

    await page.locator('.import-button').click()
    modal = page.getByRole('dialog')
    await modal.locator('input[type=file]:not([webkitdirectory])').setInputFiles(fixture.files)
    await modal.getByRole('alert').filter({ hasText: '超过 1500 个 Python 文件' }).waitFor()
    assert.equal(await modal.locator('.upload-list').count(), 0)
    await page.screenshot({ path: path.join(output, '03-rejected-1501.png') })
    await modal.getByRole('button', { name: '导入并建立阅读地图 →', exact: true }).click()
    await modal.getByRole('alert').filter({ hasText: '请先选择代码文件' }).waitFor()
    assert.deepEqual(uploads, [1500], '1501-file selection must not submit an import')
    assert.equal((await get('/revisions/' + revisionId)).sources.length, 1500)
    assert.equal(modelRequests, 0)
    assert.deepEqual(errors, [])
    assert.deepEqual(failures, [])
    assert.equal(fs.existsSync(fixture.sentinel), false)
    fs.writeFileSync(path.join(output, 'browser-results.json'), JSON.stringify({
      ok: true, checked_at: new Date().toISOString(), revision_id: revisionId,
      imported_files: 1500, displayed_files: 1500, source_options: 1500,
      last_file: finalPath, last_file_readable: true,
      over_limit_selection: 1501, over_limit_rejected_before_submit: true,
      import_request_file_counts: uploads, errors, failures, real_provider_requests: 0,
      source_sentinel_executed: false,
      steps: ['真实浏览器选择并提交1500文件', '界面显示与版本API均完整1500文件',
              '末文件能在源码面板读取', '1501文件在界面拒绝且未新增导入请求']
    }, null, 2))
  } catch (error) {
    await page.screenshot({ path: path.join(output, 'failure.png') }).catch(() => {})
    throw error
  } finally { await browser.close() }
}
main().catch(error => { console.error(error); process.exitCode = 1 })
