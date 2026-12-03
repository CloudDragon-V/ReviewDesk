// Exercise a real directory picker against the frozen 0.5.2 application.
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'C:/Users/hq/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')

async function main() {
  const base = process.env.REVIEWDESK_TEST_URL
  assert.ok(base && ['127.0.0.1', 'localhost'].includes(new URL(base).hostname), 'isolated loopback service required')
  const fixture = JSON.parse(fs.readFileSync(process.env.REVIEWDESK_TEST_FIXTURE, 'utf8'))
  const output = process.env.REVIEWDESK_TEST_OUTPUT
  fs.mkdirSync(output, { recursive: true })
  const browser = await chromium.launch({ headless: true, channel: process.env.PLAYWRIGHT_CHANNEL || 'msedge' })
  const page = await browser.newPage({ viewport: { width: 1500, height: 1050 } })
  page.setDefaultTimeout(30000)
  const errors = [], failures = [], uploads = [], externalRequests = []
  let modelRequests = 0
  page.on('pageerror', error => errors.push(error.message))
  page.on('response', response => { if (response.status() >= 400) failures.push({ status: response.status(), path: new URL(response.url()).pathname }) })
  page.on('request', request => {
    const address = new URL(request.url())
    if (!['127.0.0.1', 'localhost'].includes(address.hostname)) externalRequests.push(address.origin)
    if (request.method() !== 'POST') return
    if (address.pathname === '/api/import') {
      const payload = request.postDataJSON()
      uploads.push({ files: payload.files.map(file => file.path), root: payload.root_prefix })
    }
    if (['/api/review', '/api/manual'].includes(address.pathname) && request.postDataJSON()?.use_ai) modelRequests++
  })
  async function api(route, payload) {
    return page.evaluate(async ({ route, payload }) => {
      const bootstrap = await (await fetch('/api/bootstrap')).json()
      const response = await fetch('/api' + route, {
        method: payload === undefined ? 'GET' : 'POST',
        headers: { 'X-ReviewDesk-Token': bootstrap.token, 'Content-Type': 'application/json' },
        ...(payload === undefined ? {} : { body: JSON.stringify(payload) })
      })
      if (!response.ok) throw new Error(await response.text())
      return response.json()
    }, { route, payload })
  }
  function checkRevision(revision) {
    assert.deepEqual(revision.sources.map(source => source.path).sort(), fixture.expected_paths)
    assert.equal(revision.program.files.length, fixture.expected_paths.length)
    assert.ok(revision.sources.find(source => source.path === fixture.model_path)?.content.includes('class BuildOrder'))
    for (const excluded of fixture.excluded_paths) assert.ok(!revision.sources.some(source => source.path === excluded))
  }
  try {
    await page.goto(base, { waitUntil: 'networkidle' })
    await page.locator('.import-button').click()
    const modal = page.getByRole('dialog')
    await modal.locator('input[type=file][webkitdirectory]').setInputFiles(fixture.directory)
    await modal.getByText('已选择 4 个 Python 文件', { exact: true }).waitFor()
    await modal.getByText('将读取 4 个 Python 文件，已跳过 3 个环境、构建、敏感或非 Python 文件。', { exact: true }).waitFor()
    await modal.getByLabel('项目名称', { exact: true }).fill('0.5.2 · 制造业务包完整导入')
    await page.screenshot({ path: path.join(output, '01-directory-selected.png') })
    await modal.getByRole('button', { name: '导入并建立阅读地图 →', exact: true }).click()
    await page.locator('.project-heading').getByText('4 个文件', { exact: false }).waitFor()
    await page.waitForFunction(() => !document.querySelector('.task-progress'))
    assert.equal(uploads.length, 1)
    assert.equal(uploads[0].files.length, 4)
    assert.equal(uploads[0].root, path.basename(fixture.directory))
    const uploadRevision = await page.getByLabel('切换代码版本').inputValue()
    checkRevision(await api('/revisions/' + uploadRevision))
    assert.equal(await page.getByLabel('选择源码文件').locator('option').count(), 4)
    await page.getByLabel('选择源码文件').selectOption(fixture.model_path)
    await page.getByLabel('Python 源代码').getByText('BuildOrder', { exact: false }).waitFor()
    await page.screenshot({ path: path.join(output, '02-build-model-readable.png') })

    const submitted = await api('/import-folder', {
      path: fixture.directory, project_name: '0.5.2 · 本机目录一致性', new_project: true
    })
    let localJob
    const deadline = Date.now() + 30000
    do {
      localJob = await api('/jobs/' + submitted.job_id)
      if (!['queued', 'running'].includes(localJob.status)) break
      await page.waitForTimeout(100)
    } while (Date.now() < deadline)
    assert.equal(localJob.status, 'succeeded', JSON.stringify(localJob))
    const folderRevision = localJob.result.revision_id
    const local = await api('/revisions/' + folderRevision)
    checkRevision(local)
    const uploaded = await api('/revisions/' + uploadRevision)
    const contentMap = revision => Object.fromEntries(revision.sources.map(source => [source.path, source.content]))
    assert.deepEqual(contentMap(local), contentMap(uploaded), 'browser upload and filesystem snapshots must match')
    assert.equal(modelRequests, 0)
    assert.deepEqual(externalRequests, [])
    assert.deepEqual(errors, [])
    assert.deepEqual(failures, [])
    assert.equal(fs.existsSync(fixture.sentinel), false)
    fs.writeFileSync(path.join(output, 'browser-results.json'), JSON.stringify({
      ok: true, checked_at: new Date().toISOString(), revisions: { browser_upload: uploadRevision, local_folder: folderRevision },
      included_paths: fixture.expected_paths, excluded_paths: fixture.excluded_paths,
      imported_files: 4, displayed_files: 4, source_options: 4,
      model_path: fixture.model_path, business_model_readable: true, local_folder_matches_browser: true,
      uploads, errors, failures, external_requests: externalRequests, real_provider_requests: modelRequests,
      source_sentinel_executed: false,
      steps: ['真实浏览器选择目录并保留 build 业务包', '普通 build 产物与 venv 目录被排除',
              '界面与版本 API 显示全部 4 个源码文件', '源码面板可读取制造工单类', '本机目录导入与浏览器上传内容一致']
    }, null, 2))
  } catch (error) {
    await page.screenshot({ path: path.join(output, 'failure.png') }).catch(() => {})
    throw error
  } finally { await browser.close() }
}
main().catch(error => { console.error(error); process.exitCode = 1 })
