// Isolated browser state regression. Generation requests are fulfilled locally;
// no server-side provider invocation or real API credential is needed.
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'C:/Users/hq/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')

async function main() {
  const base = process.env.REVIEWDESK_TEST_URL || 'http://127.0.0.1:8906'
  assert.ok(['127.0.0.1', 'localhost'].includes(new URL(base).hostname))
  const output = process.env.REVIEWDESK_TEST_OUTPUT || path.resolve(__dirname, '../../../其它/evaluation/v06-fix4/generation-failure-ui')
  fs.mkdirSync(output, { recursive: true })
  const evidence = { passed: false, source: 'browser-local failed-job fixtures; no paid requests', cases: [], model: 'gpt-6-astra', external_requests: [], page_errors: [], generate_requests: [], preview_requests: [], writes: [] }
  const browser = await chromium.launch({ headless: true, channel: process.env.PLAYWRIGHT_CHANNEL || 'msedge' })
  const page = await browser.newPage({ viewport: { width: 1480, height: 1000 }, deviceScaleFactor: 1 })
  page.setDefaultTimeout(30000)
  let failedMessage = '', jobs = 0
  page.on('pageerror', error => evidence.page_errors.push(error.message))
  await page.route('**/*', async route => {
    const request = route.request(), address = new URL(request.url()), name = address.pathname
    if (['http:', 'https:'].includes(address.protocol) && !['127.0.0.1', 'localhost'].includes(address.hostname)) {
      evidence.external_requests.push(address.origin); return route.abort('blockedbyclient')
    }
    if (name === '/api/bootstrap') {
      const response = await route.fetch(), body = await response.json()
      return route.fulfill({ response, json: { ...body, keys: { ...body.keys, openai: true } } })
    }
    if (name === '/api/generation/generate' && request.method() === 'POST') {
      evidence.generate_requests.push(request.postDataJSON())
      return route.fulfill({ json: { job_id: 'failure-ui-' + ++jobs } })
    }
    if (name.startsWith('/api/jobs/failure-ui-')) return route.fulfill({ json: { id: name.split('/').at(-1), kind: 'generation', status: 'failed', progress: 100, error: failedMessage, message: failedMessage } })
    if (name === '/api/generation/preview' && request.method() === 'POST') evidence.preview_requests.push(request.postDataJSON())
    if (['/api/editor/save', '/api/generation/apply'].includes(name)) { evidence.writes.push(name); return route.abort('blockedbyclient') }
    return route.continue()
  })
  async function api(route, method = 'GET', body) {
    return page.evaluate(async ({ route, method, body }) => {
      const bootstrap = await (await fetch('/api/bootstrap')).json()
      const response = await fetch('/api' + route, { method, headers: { 'X-ReviewDesk-Token': bootstrap.token, 'Content-Type': 'application/json' }, ...(body ? { body: JSON.stringify(body) } : {}) })
      if (!response.ok) throw new Error(await response.text())
      return response.json()
    }, { route, method, body })
  }
  async function importFixture(files) {
    const started = await api('/import', 'POST', { project_name: 'Generation failure UI fixture', files, new_project: true })
    for (let i = 0; i < 100; i++) {
      const result = await api('/jobs/' + started.job_id)
      if (['done', 'completed', 'succeeded'].includes(result.status)) return result.result
      if (['failed', 'error', 'cancelled', 'interrupted'].includes(result.status)) throw new Error(result.error || result.message)
      await new Promise(resolve => setTimeout(resolve, 100))
    }
    throw new Error('fixture import timed out')
  }
  const modal = () => page.getByRole('dialog', { name: '生成需求块', exact: true })
  async function settle() { await page.waitForFunction(() => !document.querySelector('.generation-dialog .generation-working')) }
  try {
    await page.goto(base, { waitUntil: 'networkidle' })
    const content = '## 为 render 增加风险筛选参数。 ##\ndef render(items):\n    return items\n'
    const imported = await importFixture([{ path: 'main.py', content }])
    await page.reload({ waitUntil: 'networkidle' })
    await page.locator('.explorer-row').filter({ hasText: 'main.py' }).first().click()
    const editor = page.locator('.cm-content[contenteditable="true"]').first()
    const draft = content + '# retained unsaved draft\n'
    await editor.fill(draft)
    await page.getByRole('button', { name: '生成需求块', exact: true }).click()
    await settle()
    await modal().getByRole('combobox', { name: '需求生成模型' }).selectOption(evidence.model)
    await settle()
    assert.equal(await modal().locator('.generation-block-list button').count(), 1)
    assert.equal(await modal().getByRole('spinbutton', { name: '需求生成费用上限（美元）' }).inputValue(), '10')
    for (const [name, message] of [
      ['01-generic-http-400', 'OpenAI 服务请求失败（HTTP 400）。'],
      ['02-specific-json-input-error', 'OpenAI 的 JSON 输出模式要求输入消息明确包含 JSON（HTTP 400）。'],
    ]) {
      failedMessage = message
      const before = evidence.generate_requests.length
      await modal().getByRole('button', { name: '生成代码', exact: true }).click()
      await modal().locator('.generation-error strong').filter({ hasText: '生成未完成' }).waitFor()
      await settle()
      assert.equal(evidence.generate_requests.length, before + 1)
      assert.equal(await modal().locator('[role="alert"]').count(), 1, 'only one actionable error is displayed')
      assert.equal(await modal().locator('.generation-alert').count(), 0)
      assert.equal(await modal().locator('.generation-block-list button').count(), 1)
      const text = await modal().innerText()
      assert.ok(text.includes(message))
      assert.doesNotMatch(text, /提案已结束|未能应用/)
      assert.equal(await modal().getByRole('button', { name: '应用全部改动', exact: true }).count(), 0)
      assert.equal(await modal().getByRole('combobox', { name: '需求生成模型' }).inputValue(), evidence.model)
      assert.equal(await modal().getByRole('spinbutton', { name: '需求生成费用上限（美元）' }).inputValue(), '10')
      await page.screenshot({ path: path.join(output, name + '.png') })
      const response = page.waitForResponse(r => new URL(r.url()).pathname === '/api/generation/preview')
      await modal().locator('.generation-footer').getByRole('button', { name: '重新预览', exact: true }).click()
      assert.equal((await response).status(), 200)
      await settle()
      assert.equal(evidence.generate_requests.length, before + 1, 're-preview is local and does not repeat generation')
      assert.equal(await modal().locator('[role="alert"]').count(), 0)
      assert.equal(await modal().locator('.generation-block-list button').count(), 1)
      assert.equal(await modal().getByRole('button', { name: '生成代码', exact: true }).isEnabled(), true)
      assert.equal(evidence.preview_requests.at(-1).model, evidence.model)
      assert.equal(evidence.preview_requests.at(-1).max_cost_usd, '10')
      assert.equal(evidence.preview_requests.at(-1).drafts[0].content, draft)
      evidence.cases.push({ name, error: message, requirement_count: 1, local_repreview_only: true, draft_preserved: true })
    }
    await page.screenshot({ path: path.join(output, '03-ready-after-local-repreview.png') })
    await modal().getByRole('button', { name: '继续编辑', exact: true }).click()
    assert.equal((await editor.innerText()).trimEnd(), draft.trimEnd())
    const project = (await api('/projects')).projects.find(item => item.id === imported.project_id)
    assert.equal(project.latest_revision_id, imported.revision_id)
    assert.equal((await api('/editor/open', 'POST', { revision_id: imported.revision_id, path: 'main.py' })).content, content)
    assert.deepEqual(evidence.writes, []); assert.deepEqual(evidence.external_requests, []); assert.deepEqual(evidence.page_errors, [])
    evidence.passed = true
    console.log('GENERATION_FAILURE_BROWSER_SMOKE_OK ' + output)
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
