// Usage: node blank-project-browser-smoke.cjs <isolated-loopback-url> <evidence-directory>
// Requires a fresh server data directory. Creates only its own fixtures; never runs Python or AI.
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'C:/Users/hq/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')

async function main() {
  const base = process.argv[2] || process.env.REVIEWDESK_TEST_URL
  const outputArg = process.argv[3] || process.env.REVIEWDESK_TEST_OUTPUT
  assert.ok(base && outputArg, 'Supply the isolated service URL and evidence directory')
  const address = new URL(base)
  assert.ok(address.protocol === 'http:' && ['127.0.0.1', 'localhost'].includes(address.hostname))
  assert.equal(address.username + address.password + address.search + address.hash, '')
  assert.equal(address.pathname, '/')
  const output = path.resolve(outputArg)
  fs.mkdirSync(output, { recursive: true })
  const evidence = { passed: false, url: base, checks: [], screenshots: [], createRequests: [], created_projects: [],
    localReviews: [], forbiddenRequests: [], externalRequests: [], pageErrors: [], apiErrors: [], no_paid_api: true, source_executed: false }
  const browser = await chromium.launch({ headless: true, channel: process.env.PLAYWRIGHT_CHANNEL || 'msedge' })
  const page = await browser.newPage({ viewport: { width: 1480, height: 1000 }, deviceScaleFactor: 1 })
  page.setDefaultTimeout(30000)
  let mockCreateFailure = false, delayCreate = false
  page.on('pageerror', error => evidence.pageErrors.push(error.message))
  await page.route('**/*', async route => {
    const request = route.request(), url = new URL(request.url())
    if (['http:', 'https:'].includes(url.protocol) && url.origin !== address.origin) {
      evidence.externalRequests.push(url.origin)
      return route.abort('blockedbyclient')
    }
    if (request.method() === 'POST') {
      const forbidden = /^\/api\/(?:chat(?:\/|$)|generation\/generate$|execution\/start$|manual(?:\/|$)|query-rewrite(?:\/|$))/.test(url.pathname)
      if (forbidden || (url.pathname === '/api/review' && request.postDataJSON()?.use_ai !== false)) {
        evidence.forbiddenRequests.push(url.pathname)
        return route.abort('blockedbyclient')
      }
      if (url.pathname === '/api/review') evidence.localReviews.push({ use_ai: false })
      if (url.pathname === '/api/projects') {
        evidence.createRequests.push({ name: request.postDataJSON()?.project_name, mocked_failure: mockCreateFailure })
        if (mockCreateFailure) {
          mockCreateFailure = false
          return route.fulfill({ status: 400, contentType: 'application/json',
            body: JSON.stringify({ detail: '本地验收：创建暂时失败，请重试。' }) })
        }
        if (delayCreate) {
          delayCreate = false
          await new Promise(resolve => setTimeout(resolve, 400))
        }
      }
    }
    await route.continue()
  })
  page.on('response', response => {
    const route = new URL(response.url()).pathname
    if (route.startsWith('/api/') && response.status() >= 400) evidence.apiErrors.push({ route, status: response.status() })
  })
  async function api(route) {
    // Read-only verification; mutation steps below all use real user-facing controls.
    return page.evaluate(async route => {
      const bootstrap = await (await fetch('/api/bootstrap')).json()
      const response = await fetch('/api' + route, { headers: { 'X-ReviewDesk-Token': bootstrap.token } })
      if (!response.ok) throw new Error('Local verification GET failed: ' + response.status)
      return response.json()
    }, route)
  }
  async function idle() {
    await page.waitForFunction(() => !document.querySelector('.status-job') && !document.querySelector('.task-progress'))
  }
  async function screenshot(name) {
    await page.screenshot({ path: path.join(output, name + '.png') })
    evidence.screenshots.push(name + '.png')
  }
  async function finishJob(identifier) {
    const deadline = Date.now() + 30000
    while (Date.now() < deadline) {
      const job = await api('/jobs/' + identifier)
      if (!['queued', 'running'].includes(job.status)) {
        assert.equal(job.status, 'succeeded', job.error || job.message)
        return job.result
      }
      await new Promise(resolve => setTimeout(resolve, 100))
    }
    throw new Error('Fixture job did not complete')
  }
  const dialog = () => page.getByRole('dialog', { name: '新建空白项目', exact: true })
  const editor = () => page.locator('.cm-content[contenteditable="true"]').first()
  async function newDialog() {
    await page.getByRole('button', { name: '＋ 新建项目', exact: true }).click()
    await dialog().waitFor()
  }
  async function create(name, doubleClick = false) {
    await dialog().getByRole('textbox', { name: '新项目名称', exact: true }).fill(name)
    const response = page.waitForResponse(r => new URL(r.url()).pathname === '/api/projects' && r.request().method() === 'POST')
    const submit = dialog().getByRole('button', { name: '创建项目', exact: true })
    if (doubleClick) { delayCreate = true; await submit.dblclick({ delay: 30 }) }
    else await submit.click()
    const returned = await response
    assert.equal(returned.status(), 200)
    const result = await finishJob((await returned.json()).job_id)
    evidence.created_projects.push({ project_id: result.project_id, revision_id: result.revision_id })
    await dialog().waitFor({ state: 'detached' })
    await page.getByText('这个项目还没有文件', { exact: true }).waitFor()
    await idle()
    assert.equal((await api('/revisions/' + result.revision_id)).sources.length, 0)
    assert.equal(await page.getByRole('button', { name: '生成需求块', exact: true }).isDisabled(), true)
    assert.equal(await page.getByRole('button', { name: '编译 / 运行', exact: true }).isDisabled(), true)
    assert.equal(await page.locator('#review-details').isVisible(), false)
    return result
  }
  async function selectProject(identifier) {
    const projects = (await api('/projects')).projects
    const index = projects.findIndex(project => project.id === identifier)
    assert.ok(index >= 0)
    const details = page.locator('.project-manager')
    if (!await details.evaluate(element => element.open)) await details.locator('summary').first().click()
    const response = page.waitForResponse(r => new URL(r.url()).pathname === '/api/revisions/' + projects[index].latest_revision_id)
    await page.locator('.project-select').nth(index).click()
    assert.equal((await response).status(), 200)
    await page.waitForFunction(index => document.querySelectorAll('.project-row')[index]?.classList.contains('active'), index)
    await idle()
  }
  try {
    await page.goto(base, { waitUntil: 'networkidle' })
    await page.locator('.status-connection').getByText('本地已连接', { exact: true }).waitFor()
    const bootstrap = await api('/bootstrap')
    Object.assign(evidence, { version: bootstrap.version, build_id: bootstrap.build_id })
    assert.deepEqual((await api('/projects')).projects, [], 'Use a fresh isolated server data directory; existing projects are never deleted')
    await page.getByRole('button', { name: '新建空白项目', exact: true }).waitFor()
    await screenshot('01-welcome')

    await page.getByRole('button', { name: '新建空白项目', exact: true }).click()
    await dialog().getByRole('textbox', { name: '新项目名称', exact: true }).fill('')
    assert.equal(await dialog().getByRole('button', { name: '创建项目', exact: true }).isDisabled(), true)
    await dialog().getByRole('button', { name: '取消', exact: true }).click()
    await dialog().waitFor({ state: 'detached' })
    assert.equal(evidence.createRequests.length, 0)
    assert.deepEqual((await api('/projects')).projects, [])
    evidence.checks.push('cancel and empty-name validation create no project')

    await newDialog()
    const name = '空白项目浏览器验收'
    const first = await create(name, true)
    assert.equal(evidence.createRequests.length, 1, 'double-click must submit once')
    assert.equal((await api('/projects')).projects.length, 1)
    assert.match(await page.locator('.project-context').innerText(), /0 个文件/)
    await screenshot('02-empty-project')
    await page.reload({ waitUntil: 'networkidle' })
    await page.getByText('这个项目还没有文件', { exact: true }).waitFor()
    const reopened = (await api('/projects')).projects[0]
    assert.equal(reopened.id, first.project_id)
    assert.equal(reopened.latest_revision_id, first.revision_id)
    assert.deepEqual((await api('/revisions/' + first.revision_id)).sources, [])
    evidence.checks.push('double-click creates one zero-file project; reload restores it')

    await newDialog()
    const second = await create(name)
    assert.notEqual(first.project_id, second.project_id)
    assert.notEqual(first.revision_id, second.revision_id)
    const sameNames = (await api('/projects')).projects
    assert.equal(sameNames.length, 2)
    assert.ok(sameNames.every(project => project.name === name))
    evidence.checks.push('same-name creation yields two independent projects')

    await page.getByRole('button', { name: '新建或添加第一个文件', exact: true }).click()
    const fileMenu = page.getByRole('dialog', { name: '项目文件操作', exact: true })
    await fileMenu.getByRole('button', { name: '新建文件', exact: true }).click()
    await fileMenu.getByRole('textbox', { name: '新文件名', exact: true }).fill('main.py')
    await fileMenu.getByRole('button', { name: '创建', exact: true }).click()
    await editor().waitFor()
    await idle()
    const source = 'def add(a, b):\n    return a + b\n\nresult = add(2, 3)\n'
    await editor().fill(source)
    await page.locator('.editor-toolbar').getByRole('button', { name: '保存', exact: true }).click()
    await page.waitForFunction(() => [...document.querySelectorAll('.editor-toolbar button')]
      .find(button => button.textContent === '保存')?.disabled && !document.querySelector('.status-job'))
    const saved = (await api('/projects')).projects.find(project => project.id === second.project_id)
    assert.equal((await api('/revisions/' + saved.latest_revision_id)).sources[0].content, source)
    assert.deepEqual((await api('/revisions/' + first.revision_id)).sources, [])
    await screenshot('03-first-file-editor')
    evidence.checks.push('empty-state action adds first Python file; editing saves a real revision')

    const draft = source + '# 尚未保存的项目草稿\n'
    await editor().fill(draft)
    // innerText adds an extra newline for CodeMirror's empty <div><br></div>.
    // Reconstruct the short, fully visible fixture from its actual editor lines.
    const visibleDraft = await editor().locator('.cm-line').evaluateAll(lines => lines.map(line => line.textContent).join('\n'))
    assert.equal(visibleDraft, draft)
    await selectProject(first.project_id)
    await page.getByText('这个项目还没有文件', { exact: true }).waitFor()
    await selectProject(second.project_id)
    await editor().waitFor()
    assert.equal(await editor().locator('.cm-line').evaluateAll(lines => lines.map(line => line.textContent).join('\n')), visibleDraft)
    assert.equal(await page.locator('.editor-toolbar').getByRole('button', { name: '保存', exact: true }).isDisabled(), false)
    assert.equal((await api('/revisions/' + saved.latest_revision_id)).sources[0].content, source)
    evidence.checks.push('switching between projects preserves an unsaved draft without saving it')

    const nav = page.getByRole('navigation', { name: '工作区功能', exact: true })
    await nav.getByRole('button', { name: '展开更多功能', exact: true }).click()
    assert.equal(await nav.getByRole('button', { name: /代码审查|审查与建议/ }).count(), 0)
    evidence.navigation = await nav.locator('button[aria-label]').evaluateAll(buttons => buttons.map(button => button.getAttribute('aria-label')))
    const reviewChoice = page.getByRole('button', { name: '审查与建议', exact: true })
    if (await reviewChoice.getAttribute('aria-pressed') !== 'true') await reviewChoice.click()
    const reviewPanel = page.locator('#review-details')
    await reviewPanel.waitFor({ state: 'visible' })
    const tools = reviewPanel.locator('.review-tools')
    if (!await tools.evaluate(element => element.open)) await tools.locator('summary').first().click()
    const reviewResponse = page.waitForResponse(r => new URL(r.url()).pathname === '/api/review' && r.request().method() === 'POST')
    await tools.getByRole('button', { name: '本地复查并保存', exact: true }).click()
    const reviewed = await reviewResponse
    assert.equal(reviewed.status(), 200)
    const reportResult = await finishJob((await reviewed.json()).job_id)
    assert.equal((await api('/reviews/' + reportResult.review_id)).report.mode, 'local')
    const reviewedProject = (await api('/projects')).projects.find(project => project.id === second.project_id)
    assert.equal((await api('/revisions/' + reviewedProject.latest_revision_id)).sources[0].content, draft)
    await idle()
    await screenshot('04-navigation-and-local-review')
    evidence.checks.push('duplicate review navigation is absent; embedded local review still saves a local report')

    const beforeFailure = (await api('/projects')).projects
    const breadcrumb = await page.locator('.breadcrumb').innerText()
    mockCreateFailure = true
    await newDialog()
    await dialog().getByRole('textbox', { name: '新项目名称', exact: true }).fill('失败应保留输入')
    await dialog().getByRole('button', { name: '创建项目', exact: true }).click()
    await dialog().getByRole('alert').filter({ hasText: '创建暂时失败' }).waitFor()
    assert.equal(await dialog().getByRole('textbox', { name: '新项目名称', exact: true }).inputValue(), '失败应保留输入')
    assert.equal(await page.locator('.breadcrumb').innerText(), breadcrumb)
    assert.deepEqual((await api('/projects')).projects, beforeFailure)
    await screenshot('05-create-error-retains-dialog')
    await dialog().getByRole('button', { name: '取消', exact: true }).click()
    evidence.checks.push('mocked creation failure retains dialog input and previously selected project')

    assert.equal(evidence.localReviews.length, 1)
    assert.deepEqual(evidence.apiErrors, [{ route: '/api/projects', status: 400 }])
    assert.deepEqual(evidence.pageErrors, [])
    assert.deepEqual(evidence.forbiddenRequests, [])
    assert.deepEqual(evidence.externalRequests, [])
    assert.equal(evidence.createRequests.length, 3)
    Object.assign(evidence, { passed: true, project_ids: [first.project_id, second.project_id], first_empty_revision: first.revision_id })
  } catch (error) {
    evidence.error = String(error.stack || error)
    await page.screenshot({ path: path.join(output, 'failure.png') }).catch(() => {})
    throw error
  } finally {
    fs.writeFileSync(path.join(output, 'result.json'), JSON.stringify(evidence, null, 2))
    await browser.close()
  }
  console.log('BLANK_PROJECT_BROWSER_VERIFIED ' + path.join(output, 'result.json'))
}
main().catch(error => { console.error(error); process.exitCode = 1 })
