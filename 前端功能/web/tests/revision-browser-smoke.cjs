// Usage from the project root: node 前端功能/web/tests/revision-browser-smoke.cjs <evidence-directory>
// Starts its own temporary loopback service. No existing profile or workspace URL is accepted.
const assert = require('node:assert/strict')
const { spawn } = require('node:child_process')
const { once } = require('node:events')
const fs = require('node:fs')
const path = require('node:path')
const { createInterface } = require('node:readline')
const { chromium } = require(process.env.PLAYWRIGHT_PATH || require.resolve('playwright', {
  paths: [__dirname, path.join(require('node:os').homedir(), '.cache/codex-runtimes/codex-primary-runtime/dependencies/node')]
}))

const root = path.resolve(__dirname, '../../..')
const python = process.env.REVIEWDESK_TEST_PYTHON || path.join(root, '其它/.venv/Scripts/python.exe')
const fixture = String.raw`
import json, sys, tempfile, threading, time
from pathlib import Path
from unittest.mock import patch
import uvicorn
from reviewdesk.web_api import create_app

def finish(job):
    for _ in range(1000):
        record = workspace.store.get_job(job)
        if record['status'] not in {'queued', 'running'}:
            assert record['status'] == 'succeeded', record['error']
            return record['result']
        time.sleep(.02)
    raise TimeoutError('Import did not finish')

def offline(event, args):
    if event == 'socket.connect' and args[1][0] not in ('127.0.0.1', '::1'):
        raise AssertionError('External network disabled for revision smoke test')

sys.addaudithook(offline)
with (tempfile.TemporaryDirectory(prefix='reviewdesk-revision-') as tmp,
      patch('reviewdesk.storage.CredentialStore.get_key', return_value=''),
      patch('reviewdesk.storage.CredentialStore.set_key', side_effect=AssertionError),
      patch('reviewdesk.storage.CredentialStore.delete_key', side_effect=AssertionError),
      patch('reviewdesk.api.DeepSeekClient._request', side_effect=AssertionError),
      patch('reviewdesk.openai_api.OpenAIClient._request', side_effect=AssertionError)):
    folder = Path(tmp) / 'project'
    folder.mkdir()
    (folder / 'main.py').write_bytes(b'value = 1\r\nprint(missing)\r\nlabel = b"%d" % 0\r\n')
    app = create_app(Path(tmp) / 'data')
    workspace = app.state.workspace
    other = finish(workspace.import_files('Other', [{'path': 'other.py', 'content': 'other = 4\n'}], new_project=True))
    first = finish(workspace.import_folder('Drafts', str(folder)))
    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=0, log_level='error'))
    thread = threading.Thread(target=server.run)
    thread.start()
    try:
        while thread.is_alive() and not server.started:
            time.sleep(.02)
        assert server.started
        port = server.servers[0].sockets[0].getsockname()[1]
        print(json.dumps(dict(port=port, folder=str(folder), other=other['project_id'],
                              project=first['project_id'], r1=first['revision_id'])), flush=True)
        sys.stdin.buffer.read(1)
    finally:
        server.should_exit = True
        thread.join()
`

async function smoke(page, setup, output, result) {
  const { port, folder, project, r1, other } = setup
  const origin = 'http://127.0.0.1:' + port
  const file = path.join(folder, 'main.py')
  const editor = page.locator('.editor-document .cm-content[contenteditable="true"]')
  const menu = page.locator('.project-tools')
  const choice = page.locator('select[aria-label="切换代码版本"]')
  const button = (name, where = page) => where.getByRole('button', { name, exact: true })
  const saved = 'value = 2\nprint(value)\n'
  const draft = 'value = 3\nprint(value)\n'
  const disk = saved.replaceAll('\n', '\r\n')
  page.setDefaultTimeout(15000)
  page.on('pageerror', error => result.errors.push(error.message))
  page.on('response', response => {
    if (response.status() >= 400) result.errors.push(response.status() + ' ' + new URL(response.url()).pathname)
  })
  await page.route('**/*', async route => {
    const request = route.request()
    const url = new URL(request.url())
    const localPosts = ['/api/editor/open', '/api/editor/save', '/api/review', '/api/settings/layout', '/api/fishing']
    if (url.origin !== origin || (request.method() !== 'GET' &&
        (request.method() !== 'POST' || !localPosts.includes(url.pathname))) ||
        (url.pathname === '/api/review' && request.postDataJSON()?.use_ai !== false)) {
      result.errors.push('Blocked ' + url.pathname)
      return route.abort('blockedbyclient')
    }
    if (url.pathname === '/api/editor/save') result.saves.push(request.postDataJSON().revision_id)
    if (url.pathname === '/api/review') result.reviews.push(request.postDataJSON().revision_id)
    await route.continue()
  })
  async function open(details) {
    if (!await details.evaluate(el => el.open)) await details.locator('summary').first().click()
  }
  async function checkDraft() {
    await editor.waitFor()
    assert.equal(await editor.locator('.cm-line').evaluateAll(lines => lines.map(el => el.textContent).join('\n')), draft)
    assert.ok(await button('保存', page.locator('.editor-toolbar')).isEnabled())
    assert.equal(fs.readFileSync(file, 'utf8'), disk)
  }
  await page.goto(origin, { waitUntil: 'networkidle' })
  const bootstrap = await (await page.request.get(origin + '/api/bootstrap')).json()
  result.version = bootstrap.version
  assert.deepEqual(bootstrap.keys, { deepseek: false, openai: false })
  async function get(route) {
    const response = await page.request.get(origin + '/api' + route, { headers: { 'X-ReviewDesk-Token': bootstrap.token } })
    assert.equal(response.status(), 200, route)
    return response.json()
  }

  // Use the real save endpoint exactly once, preserving CRLF on disk.
  await editor.fill(saved)
  await button('保存', page.locator('.editor-toolbar')).click()
  await page.waitForFunction(id => document.querySelector('select[aria-label="切换代码版本"]')?.value !== id &&
    document.querySelectorAll('select[aria-label="切换代码版本"] option').length === 2, r1)
  const r2 = await choice.inputValue()
  assert.notEqual(r2, r1)
  await editor.fill(draft)
  await checkDraft()
  Object.assign(result, { r1, r2 })
  await open(menu)
  await choice.selectOption(r1)
  await page.locator('.latest-editor-link').waitFor()
  assert.equal(await page.locator('.source-view [data-line="2"] code').textContent(), 'print(missing)')
  const side = button('审查与建议')
  if (await side.getAttribute('aria-pressed') !== 'true') await side.click()
  const tools = page.locator('#review-details .review-tools')
  await open(tools)
  await button('本地复查并保存', tools).click()
  await page.getByText('审查报告已保存，可逐条核对、标记处理状态并导出。', { exact: true }).waitFor()
  assert.deepEqual(result.saves, [r1])
  assert.deepEqual(result.reviews, [r1])
  assert.equal(await choice.inputValue(), r1)
  const reports = (await get('/reviews?revision_id=' + r1)).reviews
  assert.equal(reports.length, 1)
  const report = await get('/reviews/' + reports[0].id)
  assert.equal(report.revision_id, r1)
  assert.equal(report.report.mode, 'local')
  const issue = report.report.findings.find(f => f.rule_id === 'F821')
  assert.equal(issue?.start_line, 2)
  assert.equal(issue.evidence, 'print(missing)')
  assert.ok(!report.report.findings.some(f => f.rule_id === 'PY006'))
  result.review = { revision_id: report.revision_id, rule: issue.rule_id, line: issue.start_line, evidence: issue.evidence }
  assert.deepEqual((await get('/reviews?revision_id=' + r2)).reviews, [])
  await page.screenshot({ path: path.join(output, 'historical-review.png') })
  await page.locator('.latest-editor-link').click()
  await checkDraft()
  assert.equal(await choice.inputValue(), r2)
  await page.screenshot({ path: path.join(output, 'restored-draft.png') })
  result.checks.push('r1 local report with correct CRLF evidence, r2 unchanged on disk, draft restored')

  await open(menu)
  await button('导入新版本', menu).click()
  const dialog = page.getByRole('dialog', { name: '导入 Python 项目' })
  await button('重新扫描原目录', dialog).waitFor()
  assert.equal(await dialog.locator('input[readonly]').inputValue(), folder)
  assert.equal(await button('粘贴源码', dialog).count(), 0)
  await button('另建项目', dialog).click()
  await button('粘贴源码', dialog).waitFor()
  await button('关闭导入窗口', dialog).click()
  result.checks.push('bound folder only allows rescanning, detached import requires a new project')

  // Delay just the old history reply until the later project selection has finished.
  const manager = page.locator('.project-manager')
  await open(manager)
  const delayed = origin + '/api/projects/' + other + '/revisions'
  let release
  const gate = new Promise(resolve => { release = resolve })
  await page.route(delayed, async route => { await gate; await route.fallback() }, { times: 1 })
  const slow = page.waitForRequest(delayed)
  await manager.locator('.project-select').filter({ hasText: 'Other' }).click()
  await slow
  const returned = page.waitForResponse(delayed)
  try {
    const latest = page.waitForResponse(origin + '/api/projects/' + project + '/revisions')
    await manager.locator('.project-select').filter({ hasText: 'Drafts' }).click()
    await latest
    await checkDraft()
  } finally {
    release()
  }
  assert.equal(await (await returned).finished(), null)
  // Wait for the delayed fetch and Vue's render before inspecting the active project.
  await page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))))
  await checkDraft()
  assert.equal(await manager.locator('.project-row.active strong').textContent(), 'Drafts')
  assert.deepEqual(await choice.locator('option').evaluateAll(options => options.map(o => o.value)), [r2, r1])
  assert.equal(await choice.inputValue(), r2)
  const latest = (await get('/projects')).projects.find(p => p.id === project)
  assert.equal(latest.latest_revision_id, r2)
  assert.equal(latest.revision_count, 2)
  assert.equal((await get('/revisions/' + r2)).sources[0].content, disk)
  assert.deepEqual(result.saves, [r1])
  assert.deepEqual(result.errors, [])
  result.checks.push('delayed history response leaves latest selection and draft intact')
  result.passed = true
}

async function main() {
  assert.ok(process.argv[2], 'Supply a directory for screenshots and result.json')
  const output = path.resolve(process.argv[2])
  fs.mkdirSync(output, { recursive: true })
  const result = { passed: false, saves: [], reviews: [], checks: [], errors: [] }
  const backend = spawn(python, ['-B', '-c', fixture], {
    cwd: root, windowsHide: true, stdio: ['pipe', 'pipe', 'inherit'],
    env: { ...process.env, PYTHONPATH: path.join(root, '后端功能'), PYTHONIOENCODING: 'utf-8' }
  })
  const stopped = once(backend, 'close')
  let browser, page
  try {
    const lines = createInterface({ input: backend.stdout })
    const [line] = await Promise.race([once(lines, 'line', { signal: AbortSignal.timeout(30000) }), stopped])
    assert.equal(typeof line, 'string', 'Isolated backend startup failed')
    browser = await chromium.launch({ headless: true, channel: process.env.PLAYWRIGHT_CHANNEL || 'msedge' })
    page = await browser.newPage({ viewport: { width: 1480, height: 1000 }, serviceWorkers: 'block' })
    await smoke(page, JSON.parse(line), output, result)
  } catch (error) {
    result.error = String(error.stack || error)
    await page?.screenshot({ path: path.join(output, 'failure.png') }).catch(() => {})
    throw error
  } finally {
    await browser?.close()
    backend.stdin.end()
    const [status] = await stopped
    result.passed = result.passed && status === 0
    fs.writeFileSync(path.join(output, 'result.json'), JSON.stringify(result, null, 2))
    assert.equal(status, 0)
  }
  console.log('REVISION_BROWSER_VERIFIED', path.join(output, 'result.json'))
}
main().catch(error => { console.error(error); process.exitCode = 1 })
