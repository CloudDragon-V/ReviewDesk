// Isolated browser regression: scanning/options only. Paid generation is blocked.
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'C:/Users/hq/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')

async function main() {
  const phase = process.env.REVIEWDESK_MODEL_SWITCH_PHASE || 'after'
  assert.ok(['before', 'after', 'notebook'].includes(phase))
  const base = process.env.REVIEWDESK_TEST_URL || 'http://127.0.0.1:8899'
  assert.ok(['127.0.0.1', 'localhost'].includes(new URL(base).hostname))
  const output = process.env.REVIEWDESK_TEST_OUTPUT || path.resolve(__dirname, '../../../tmp/generation-model-switch-' + phase + '-results')
  fs.mkdirSync(output, { recursive: true })
  const evidence = { phase, url: base, previewResponses: [], snapshots: [], externalRequests: [], forbiddenGenerationCalls: [], pageErrors: [] }
  const browser = await chromium.launch({ headless: true, channel: process.env.PLAYWRIGHT_CHANNEL || 'msedge' })
  const page = await browser.newPage({ viewport: { width: 1480, height: 1000 }, deviceScaleFactor: 1 })
  let delayNextModel = ''
  page.setDefaultTimeout(30000)
  page.on('pageerror', error => evidence.pageErrors.push(error.message))
  await page.route('**/*', async route => {
    const request = route.request(), address = new URL(request.url())
    if (['http:', 'https:'].includes(address.protocol) && !['127.0.0.1', 'localhost'].includes(address.hostname)) {
      evidence.externalRequests.push(address.origin)
      return route.abort('blockedbyclient')
    }
    if (request.method() === 'POST' && address.pathname === '/api/generation/generate') {
      evidence.forbiddenGenerationCalls.push({ route: address.pathname })
      return route.abort('blockedbyclient')
    }
    if (delayNextModel && request.method() === 'POST' && address.pathname === '/api/generation/preview'
      && request.postDataJSON()?.model === delayNextModel) {
      delayNextModel = ''
      const response = await route.fetch()
      await new Promise(resolve => setTimeout(resolve, 450))
      return route.fulfill({ response })
    }
    await route.continue()
  })
  page.on('response', async response => {
    if (new URL(response.url()).pathname !== '/api/generation/preview') return
    try {
      const body = await response.json(), request = response.request().postDataJSON()
      evidence.previewResponses.push({ status: response.status(), model: request.model, mode: request.mode, max_cost_cny: request.max_cost_cny, max_cost_usd: request.max_cost_usd,
        requirement_count: body.requirements?.length, generation_allowed: body.generation_allowed, budget_error: body.budget_error,
        estimated_cost_cny: body.estimated_cost_cny, detail: body.detail })
    } catch (error) { evidence.previewResponses.push({ status: response.status(), error: error.message }) }
  })
  async function api(route, method = 'GET', body) {
    return page.evaluate(async ({ route, method, body }) => {
      const bootstrap = await (await fetch('/api/bootstrap')).json()
      const response = await fetch('/api' + route, { method, headers: { 'X-ReviewDesk-Token': bootstrap.token, 'Content-Type': 'application/json' }, ...(body ? { body: JSON.stringify(body) } : {}) })
      if (!response.ok) throw new Error(await response.text())
      return response.json()
    }, { route, method, body })
  }
  const modal = () => page.getByRole('dialog', { name: '生成需求块', exact: true })
  const modelSelect = () => modal().getByRole('combobox', { name: '需求生成模型', exact: true })
  const costInput = () => modal().getByRole('spinbutton', { name: phase === 'before' ? '需求生成费用上限' : '需求生成费用上限（美元）', exact: true })
  async function settle() { await page.waitForFunction(() => !document.querySelector('.generation-dialog .generation-working')) }
  async function scan() {
    const response = page.waitForResponse(r => new URL(r.url()).pathname === '/api/generation/preview')
    await modal().locator('.generation-options').getByRole('button', { name: /^(重新扫描|扫描需求块)$/ }).click()
    const result = await response
    await settle()
    return result.status()
  }
  async function changeCostAutomatically(value) {
    const response = page.waitForResponse(r => new URL(r.url()).pathname === '/api/generation/preview'
      && String(r.request().postDataJSON()?.max_cost_usd) === value)
    await costInput().fill(value)
    assert.equal(await modal().locator('.generation-block-list button').count(), 1, 'cost change must retain requirements')
    const result = await response
    assert.equal(result.status(), 200)
    const body = await result.json()
    await settle()
    return body
  }
  async function snapshot(name) {
    const value = { name, model: await modelSelect().inputValue(), count: await modal().locator('.generation-block-list button').count(),
      text: await modal().innerText() }
    evidence.snapshots.push(value)
    await page.screenshot({ path: path.join(output, name + '.png') })
    return value
  }
  async function verifyNotebookJournal() {
    const projects = await api('/projects')
    const project = projects.projects[0]
    assert.ok(project?.latest_revision_id, 'run the fixed demo apply smoke first')
    const journal = await api('/projects/' + project.id + '/journal')
    const event = journal.events.find(item => item.kind === 'generation')
    assert.ok(event, 'an applied generation must have a journal event')
    assert.equal(event.revision_id, project.latest_revision_id)
    assert.notEqual(event.source_revision_id, event.revision_id)
    assert.equal(event.requirement_count, 1)
    assert.equal(event.requirements.length, 1)
    assert.match(event.requirements[0].text, /风险/)
    assert.deepEqual([...event.changed_paths].sort(), ['controller.py', 'models.py', 'result_view.py'])
    assert.equal(event.mode, 'demo')
    assert.equal(event.checked, 'python-compile-only')
    const beforeNotebook = await api('/generation/notebook/' + event.source_revision_id)
    const afterNotebook = await api('/generation/notebook/' + event.revision_id)
    assert.equal(beforeNotebook.requirements.length, 1)
    assert.deepEqual(afterNotebook.requirements, [])
    assert.notEqual(afterNotebook.memory, beforeNotebook.memory)
    assert.match(afterNotebook.memory, /matches_risk/)

    await page.getByRole('button', { name: '生成需求块', exact: true }).click()
    await modal().locator('.generation-notebook summary').filter({ hasText: '已保存的最小项目记事本' }).waitFor()
    await settle()
    assert.equal(await modal().locator('.generation-block-list button').count(), 0)
    assert.equal(await modal().locator('.generation-notebook pre').textContent(), afterNotebook.memory)
    assert.match(await modal().locator('.generation-notebook').innerText(), new RegExp(event.revision_id))
    await page.screenshot({ path: path.join(output, '01-saved-notebook-without-requirements.png') })
    await modal().getByRole('button', { name: '关闭需求生成', exact: true }).click()
    await page.getByRole('button', { name: '审查日记', exact: true }).click()
    const item = page.locator('.journal-event[data-kind="generation"]').first()
    await item.locator('summary').click()
    assert.match(await item.innerText(), /风险/)
    for (const name of event.changed_paths) assert.ok((await item.innerText()).includes(name))
    await page.screenshot({ path: path.join(output, '02-generation-journal.png') })
    const [beforeResponse] = await Promise.all([
      page.waitForResponse(r => new URL(r.url()).pathname === '/api/revisions/' + event.source_revision_id),
      item.getByRole('button', { name: '打开生成前的版本', exact: true }).click(),
    ])
    assert.equal(beforeResponse.status(), 200)
    await page.waitForFunction(id => document.querySelector('select[aria-label="切换代码版本"]')?.value === id, event.source_revision_id)
    assert.equal(await page.getByRole('button', { name: '生成需求块', exact: true }).count(), 0, 'historical versions stay read-only')
    assert.ok((await page.locator('main').innerText()).includes(event.requirements[0].text))
    await page.screenshot({ path: path.join(output, '03-opened-before-version.png') })
    if (await item.getAttribute('open') === null) await item.locator('summary').click()
    const [afterResponse] = await Promise.all([
      page.waitForResponse(r => new URL(r.url()).pathname === '/api/revisions/' + event.revision_id),
      item.getByRole('button', { name: /^打开应用后的版本/ }).click(),
    ])
    assert.equal(afterResponse.status(), 200)
    await page.getByRole('button', { name: '生成需求块', exact: true }).click()
    await modal().locator('.generation-notebook summary').filter({ hasText: '已保存的最小项目记事本' }).waitFor()
    assert.equal(await modal().locator('.generation-notebook pre').textContent(), afterNotebook.memory)
    assert.equal((await api('/projects')).projects.find(item => item.id === project.id).latest_revision_id, event.revision_id)
    assert.deepEqual((await api('/projects/' + project.id + '/journal')).events, journal.events)
    assert.deepEqual(evidence.forbiddenGenerationCalls, [])
    assert.deepEqual(evidence.externalRequests, [])
    assert.deepEqual(evidence.pageErrors, [])
    evidence.notebook_journal = { project_id: project.id, before_revision: event.source_revision_id, after_revision: event.revision_id,
      requirements_before: 1, requirements_after: 0, changed_paths: event.changed_paths, journal_mode: event.mode,
      preserved_history: true, navigated_both_versions: true, saved_notebook_visible_without_requirements: true }
    evidence.passed = true
    fs.writeFileSync(path.join(output, 'browser-results.json'), JSON.stringify(evidence, null, 2))
    console.log(JSON.stringify({ phase, passed: true, evidence: path.join(output, 'browser-results.json') }))
  }
  try {
    await page.goto(base, { waitUntil: 'networkidle' })
    await page.locator('.status-connection').getByText('本地已连接', { exact: true }).waitFor()
    if (phase === 'notebook') { await verifyNotebookJournal(); return }
    const entry = page.getByRole('button', { name: '生成需求块', exact: true })
    if (await entry.count()) await entry.click()
    else await page.getByRole('button', { name: '体验需求块生成', exact: true }).click()
    await modal().getByRole('button', { name: '体验生成示例', exact: true }).click()
    await page.waitForFunction(() => document.querySelector('.generation-dialog select[aria-label="需求生成方式"]')?.value === 'demo')
    await settle()
    await modal().getByRole('button', { name: '生成示例代码', exact: true }).waitFor()
    const projectsBefore = await api('/projects')
    evidence.revisions_before = projectsBefore.projects.map(project => ({ id: project.id, revision: project.latest_revision_id }))
    await modal().getByRole('combobox', { name: '需求生成方式', exact: true }).selectOption('ai')
    if (phase === 'after') {
      assert.equal(await costInput().inputValue(), '10', 'default ceiling must be USD 10')
      assert.equal(await costInput().getAttribute('max'), '10')
    }
    const options = await modelSelect().locator('option').evaluateAll(items => items.map(item => ({ value: item.value, label: item.textContent })))
    evidence.models = options
    const deepseek = options.find(option => /deepseek/i.test(option.value + option.label))
    const gpt = options.find(option => option.value === 'gpt-6-astra')
    assert.ok(deepseek && gpt, 'DeepSeek and GPT-6 Astra options must be available')
    await modelSelect().selectOption(deepseek.value)
    await costInput().fill(phase === 'before' ? '0.20' : '10')
    assert.equal(await scan(), 200)
    assert.equal((await snapshot('01-deepseek-scanned')).count, 1)
    await modelSelect().selectOption(gpt.value)
    const switched = await snapshot('02-gpt-selected')
    if (phase === 'before') {
      assert.equal(switched.count, 0, 'old UI must reproduce requirement loss on model switch')
      assert.equal(await scan(), 400, 'old backend must reproduce GPT budget rejection at scan')
      const rejected = await snapshot('03-gpt-budget-rejected')
      assert.equal(rejected.count, 0)
      assert.match(rejected.text, /预算|费用|上限/)
      evidence.reproduced = true
    } else {
      assert.equal(switched.count, 1, 'model switch must retain recognized requirements')
      const latest = await changeCostAutomatically('0.01')
      const overBudget = await snapshot('03-gpt-budget-explained')
      assert.equal(overBudget.count, 1)
      assert.match(overBudget.text, /预算|费用|上限/)
      assert.equal(latest.generation_allowed, false)
      assert.ok(latest.budget_error)
      // Supply only synthetic, session-local credentials; server transport is
      // separately disabled by generation_model_switch_server.py.
      await api('/settings/key', 'POST', { provider: 'deepseek', key: 'model-switch-synthetic-test-key', remember: false })
      await api('/settings/key', 'POST', { provider: 'openai', key: 'model-switch-synthetic-test-key', remember: false })
      evidence.keys = 'synthetic session-only; no credential-store writes'
      // Bootstrap is refreshed by reopening the app so the button can be tested.
      await page.reload({ waitUntil: 'networkidle' })
      await page.getByRole('button', { name: '生成需求块', exact: true }).click()
      await settle()
      await modelSelect().selectOption(gpt.value)
      await settle()
      assert.equal((await changeCostAutomatically('0.01')).generation_allowed, false)
      assert.equal(await modal().getByRole('button', { name: '生成代码', exact: true }).isEnabled(), false)
      assert.equal((await changeCostAutomatically('10')).generation_allowed, true)
      assert.equal((await snapshot('04-budget-restored')).count, 1)
      assert.equal(await modal().getByRole('button', { name: '生成代码', exact: true }).isEnabled(), true)
      evidence.switches = []
      await page.evaluate(() => {
        window.__requirementCounts = []
        window.__requirementObserver = new MutationObserver(() => {
          window.__requirementCounts.push(document.querySelectorAll('.generation-dialog .generation-block-list button').length)
        })
        window.__requirementObserver.observe(document.querySelector('.generation-dialog'), { subtree: true, childList: true, characterData: true })
      })
      for (const option of options) {
        await modelSelect().selectOption(option.value)
        const immediate = await modal().locator('.generation-block-list button').count()
        assert.equal(immediate, 1, option.label + ' must retain recognized requirement immediately')
        assert.equal(await scan(), 200)
        const count = await modal().locator('.generation-block-list button').count()
        assert.equal(count, 1)
        evidence.switches.push({ model: option.value, immediate_count: immediate, scanned_count: count })
      }
      // Force an older scan to finish after the user's newer model selection.
      delayNextModel = deepseek.value
      const slowResponse = page.waitForResponse(r => new URL(r.url()).pathname === '/api/generation/preview' && r.request().postDataJSON()?.model === deepseek.value)
      const slowRequest = page.waitForRequest(r => new URL(r.url()).pathname === '/api/generation/preview' && r.postDataJSON()?.model === deepseek.value)
      await modelSelect().selectOption(deepseek.value)
      await slowRequest
      const fastResponse = page.waitForResponse(r => new URL(r.url()).pathname === '/api/generation/preview' && r.request().postDataJSON()?.model === gpt.value)
      await modelSelect().selectOption(gpt.value)
      assert.equal(await modal().locator('.generation-block-list button').count(), 1)
      assert.equal((await fastResponse).status(), 200)
      assert.equal((await slowResponse).status(), 200)
      await settle()
      assert.equal(await modelSelect().inputValue(), gpt.value)
      assert.equal(await modal().locator('.generation-block-list button').count(), 1)
      assert.match(await modal().locator('.generation-context').innerText(), /GPT|OpenAI/)
      assert.equal(await modal().getByRole('button', { name: '生成代码', exact: true }).isEnabled(), true)
      evidence.concurrent_switch = { delayed_model: deepseek.value, final_model: gpt.value, retained_requirements: 1, generation_enabled: true }
      evidence.observed_requirement_counts = await page.evaluate(() => { window.__requirementObserver.disconnect(); return [...new Set(window.__requirementCounts)] })
      assert.deepEqual(evidence.observed_requirement_counts, [1], 'requirements must not briefly disappear during automatic or manual refresh')
      await snapshot('05-all-models-scanned')
      evidence.passed = true
    }
    evidence.revisions_after = (await api('/projects')).projects.map(project => ({ id: project.id, revision: project.latest_revision_id }))
    assert.deepEqual(evidence.revisions_after, evidence.revisions_before, 'scanning and switching must not create versions')
    assert.deepEqual(evidence.forbiddenGenerationCalls, [], 'must not even attempt generation')
    assert.deepEqual(evidence.externalRequests, [], 'browser must not contact external endpoints')
    assert.deepEqual(evidence.pageErrors, [])
    fs.writeFileSync(path.join(output, 'browser-results.json'), JSON.stringify(evidence, null, 2))
    console.log(JSON.stringify({ phase, passed: true, evidence: path.join(output, 'browser-results.json'), model_count: options.length }))
  } catch (error) {
    evidence.error = error.stack
    await page.screenshot({ path: path.join(output, 'failure.png') }).catch(() => {})
    fs.writeFileSync(path.join(output, 'browser-results.json'), JSON.stringify(evidence, null, 2))
    throw error
  } finally { await browser.close() }
}
main().catch(error => { console.error(error); process.exitCode = 1 })
