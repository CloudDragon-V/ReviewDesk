// Real UI execution against a dedicated loopback backend and disposable fixtures.
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'C:/Users/hq/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { spawnSync } = require('node:child_process')

async function main() {
  const base = process.env.REVIEWDESK_TEST_URL || 'http://127.0.0.1:8901'
  assert.ok(['127.0.0.1', 'localhost'].includes(new URL(base).hostname), 'dedicated loopback backend required')
  const root = path.resolve(__dirname, '../../..')
  const output = process.env.REVIEWDESK_TEST_OUTPUT || path.join(root, '其它/evaluation/v06/source-execution-ui')
  const fixture = path.join(root, 'tmp/execution-v06-fixtures', new Date().toISOString().replace(/[:.]/g, '-'))
  fs.mkdirSync(output, { recursive: true }); fs.mkdirSync(fixture, { recursive: true })
  const marker = path.join(fixture, 'executed-marker.txt')
  const customPython = process.env.REVIEWDESK_CUSTOM_PYTHON || path.join(root, '其它/.venv/Scripts/python.exe')
  assert.ok(fs.existsSync(customPython), 'custom interpreter fixture must exist')
  const mainSource = `from pathlib import Path\nimport sys\nfrom helper import LABEL\nPath(${JSON.stringify(marker)}).write_text("executed", encoding="utf-8")\nprint("ARGV:" + repr(sys.argv[1:]), flush=True)\nprint("STDIN:" + sys.stdin.read(), flush=True)\nprint("LABEL:" + LABEL, flush=True)\n`
  const pendingSource = '## 根据风险等级筛选结果，未指定时显示全部。 ##\n' + mainSource
  const files = [{ path: 'main.py', content: pendingSource }, { path: 'helper.py', content: 'LABEL = "uploaded fixture"\n' },
    { path: 'error.py', content: 'print("before error", flush=True)\nraise RuntimeError("execution fixture failure")\n' },
    { path: 'slow.py', content: 'import time\nprint("slow started", flush=True)\ntime.sleep(60)\nprint("slow finished")\n' }]
  const evidence = { base, fixture, version: '', checks: [], runs: [], page_errors: [], external_requests: [], screenshots: [] }
  const createdRuns = new Set()
  const browser = await chromium.launch({ headless: true, channel: process.env.PLAYWRIGHT_CHANNEL || 'msedge' })
  const page = await browser.newPage({ viewport: { width: 1480, height: 1000 }, deviceScaleFactor: 1 })
  page.setDefaultTimeout(30000)
  page.on('pageerror', error => evidence.page_errors.push(error.message))
  await page.route('**/*', route => {
    const address = new URL(route.request().url())
    if (['http:', 'https:'].includes(address.protocol) && !['127.0.0.1', 'localhost'].includes(address.hostname)) {
      evidence.external_requests.push(address.origin); return route.abort('blockedbyclient')
    }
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
  async function job(route, body) {
    const started = await api(route, 'POST', body)
    for (let attempt = 0; attempt < 150; attempt++) {
      const status = await api('/jobs/' + started.job_id)
      if (['done', 'completed', 'succeeded'].includes(status.status)) return status.result
      if (['failed', 'error', 'cancelled'].includes(status.status)) throw new Error(JSON.stringify(status))
      await new Promise(resolve => setTimeout(resolve, 200))
    }
    throw new Error('fixture import/save timed out')
  }
  const modal = () => page.getByRole('dialog', { name: '编译 / 运行', exact: true })
  async function openRun() {
    await page.getByRole('button', { name: '编译 / 运行', exact: true }).click()
    await modal().waitFor()
    await page.waitForFunction(() => !document.querySelector('.run-dialog')?.textContent.includes('正在读取当前会话的运行状态'))
    await page.waitForFunction(() => !document.querySelector('.run-dialog')?.textContent.includes('正在检查内置 Python'))
  }
  async function closeRun() { await modal().getByRole('button', { name: '关闭编译运行', exact: true }).click(); await modal().waitFor({ state: 'detached' }) }
  async function compile() {
    const response = page.waitForResponse(r => new URL(r.url()).pathname === '/api/execution/compile')
    await modal().getByRole('button', { name: '编译检查', exact: true }).click()
    const result = await response
    assert.equal(result.status(), 200)
    await modal().getByRole('region', { name: '编译结果', exact: true }).waitFor()
    return result.json()
  }
  async function screenshot(name) {
    evidence.screenshots.push(name)
    await page.screenshot({ path: path.join(output, name) })
  }
  async function startAndWait(expected) {
    const response = page.waitForResponse(r => new URL(r.url()).pathname === '/api/execution/start')
    await modal().getByRole('button', { name: '运行', exact: true }).click()
    const started = await response
    assert.equal(started.status(), 200, await started.text())
    const { run_id: id } = await started.json(); createdRuns.add(id)
    await page.waitForFunction(status => document.querySelector('.run-output-heading h3')?.textContent === status, expected)
    const result = await api('/execution/runs/' + id)
    evidence.runs.push(result)
    return result
  }
  async function chooseFile(file) {
    await page.locator('.explorer-row').filter({ hasText: file }).first().click()
    await page.locator('.cm-content[contenteditable="true"]').first().waitFor()
  }
  try {
    await page.goto(base, { waitUntil: 'networkidle' })
    evidence.version = (await api('/bootstrap')).version
    const imported = await job('/import', { project_name: 'Execution UI uploaded fixture', files, new_project: true })
    await page.reload({ waitUntil: 'networkidle' })
    await chooseFile('main.py')
    const original = await api('/revisions/' + imported.revision_id)
    await openRun()
    assert.match(await modal().innerText(), /语法检查使用 Python/)
    assert.equal((await compile()).status, 'blocked')
    assert.equal(fs.existsSync(marker), false)
    const blockedResponse = page.waitForResponse(r => new URL(r.url()).pathname === '/api/execution/start')
    await modal().getByRole('button', { name: '运行', exact: true }).click()
    assert.equal((await blockedResponse).status(), 400)
    await modal().locator('.run-error').filter({ hasText: /需求/ }).waitFor()
    await screenshot('01-pending-requirement-blocked.png')
    await closeRun()

    const editor = page.locator('.cm-content[contenteditable="true"]').first()
    await editor.fill(mainSource + 'def broken(:\n')
    await openRun()
    assert.equal(await modal().getByRole('button', { name: '运行', exact: true }).isDisabled(), true)
    const dirty = await compile()
    assert.equal(dirty.status, 'failed'); assert.equal(dirty.includes_drafts, true)
    assert.ok(dirty.diagnostics.some(item => item.path === 'main.py'))
    assert.equal(fs.existsSync(marker), false, 'compilation cannot execute source')
    assert.deepEqual((await api('/revisions/' + imported.revision_id)).sources, original.sources)
    assert.equal((await api('/projects')).projects.find(p => p.id === imported.project_id).latest_revision_id, imported.revision_id)
    await screenshot('02-dirty-compile-no-write.png')
    evidence.checks.push('pending requirements rejected; dirty compilation preserves saved source and never executes')
    await closeRun()
    await editor.fill(mainSource)
    await openRun()
    assert.equal((await compile()).status, 'passed')
    assert.equal(await modal().getByRole('button', { name: '运行', exact: true }).isDisabled(), true)
    await closeRun()
    await page.locator('.editor-toolbar').getByRole('button', { name: '保存', exact: true }).click()
    await page.waitForFunction(() => !document.querySelector('.status-job'))
    await page.waitForFunction(() => [...document.querySelectorAll('.editor-toolbar button')].find(button => button.textContent === '保存')?.disabled)
    const savedProject = (await api('/projects')).projects.find(p => p.id === imported.project_id)
    assert.notEqual(savedProject.latest_revision_id, imported.revision_id)
    await openRun()
    await modal().getByRole('combobox', { name: '运行入口文件' }).selectOption('main.py')
    await modal().getByRole('textbox', { name: '运行参数每行一项' }).fill('--name\n中文 value\n; echo NOT_SHELL')
    await modal().locator('.run-stdin summary').click()
    await modal().getByRole('textbox', { name: '程序标准输入', exact: true }).fill('用户输入\nsecond line')
    const success = await startAndWait('已完成')
    assert.equal(success.status, 'succeeded'); assert.equal(success.exit_code, 0)
    assert.equal(success.source_mode, 'workspace_copy')
    assert.match(success.stdout, /中文 value/); assert.match(success.stdout, /; echo NOT_SHELL/)
    assert.match(success.stdout, /用户输入/); assert.match(success.stdout, /uploaded fixture/)
    assert.equal(fs.readFileSync(marker, 'utf8'), 'executed')
    await screenshot('03-uploaded-argv-stdin-output.png')
    evidence.checks.push('saved upload runs in temporary copy with literal argv and supplied stdin')

    await modal().getByRole('combobox', { name: '运行入口文件' }).selectOption('error.py')
    const failure = await startAndWait('运行失败')
    assert.notEqual(failure.exit_code, 0); assert.match(failure.stderr, /execution fixture failure/)
    await modal().getByRole('button', { name: /错误输出/ }).click()
    await screenshot('04-error-exit-stderr.png')
    await modal().getByRole('combobox', { name: '运行入口文件' }).selectOption('slow.py')
    await modal().getByRole('spinbutton', { name: '运行超时秒数' }).fill('1')
    const timed = await startAndWait('运行超时')
    assert.equal(timed.status, 'timed_out'); assert.match(timed.stdout, /slow started/)
    await screenshot('05-timeout.png')

    await modal().getByRole('spinbutton', { name: '运行超时秒数' }).fill('30')
    const active = await startAndWait('运行中')
    assert.equal(await modal().getByRole('button', { name: '关闭编译运行' }).isDisabled(), true)
    await page.reload({ waitUntil: 'networkidle' })
    await openRun()
    await modal().getByRole('heading', { name: '运行中', exact: true }).waitFor()
    assert.match(await modal().locator('.run-scope').innerText(), new RegExp(active.revision_id))
    assert.match(await modal().locator('.run-scope').innerText(), /slow\.py/)
    assert.equal(await modal().getByRole('combobox', { name: '运行入口文件' }).inputValue(), 'slow.py')
    await screenshot('06-restored-active-run.png')
    await modal().getByRole('button', { name: '停止并关闭', exact: true }).click()
    await modal().waitFor({ state: 'detached' })
    assert.equal((await api('/execution/runs/' + active.run_id)).status, 'cancelled')
    evidence.checks.push('runtime failures and timeouts are visible; active run survives reload and explicit stop closes it')

    const localFolder = path.join(fixture, 'local-project')
    fs.mkdirSync(localFolder)
    fs.writeFileSync(path.join(localFolder, 'local.py'), 'from pathlib import Path\nimport sys\nprint("CWD:" + str(Path.cwd()), flush=True)\nprint("DATA:" + Path("resource.txt").read_text(encoding="utf-8"), flush=True)\nprint("PREFIX:" + sys.prefix, flush=True)\n', 'utf8')
    fs.writeFileSync(path.join(localFolder, 'resource.txt'), 'local fixture resource', 'utf8')
    const local = await job('/import-folder', { project_name: 'Execution UI local folder fixture', path: localFolder })
    await page.reload({ waitUntil: 'networkidle' }); await openRun()
    await modal().getByRole('combobox', { name: '运行入口文件' }).selectOption('local.py')
    await modal().getByRole('combobox', { name: '运行Python解释器' }).selectOption('custom')
    await modal().getByRole('textbox', { name: '自定义Python解释器路径' }).fill(customPython)
    const localRun = await startAndWait('已完成')
    assert.equal(localRun.status, 'succeeded'); assert.equal(localRun.source_mode, 'local_folder')
    assert.equal(path.resolve(localRun.cwd), path.resolve(localFolder))
    assert.match(localRun.stdout, /local fixture resource/)
    assert.match(localRun.stdout, /\.venv/)
    assert.equal(localRun.revision_id, local.revision_id)
    await modal().locator('.run-location summary').click()
    await screenshot('07-local-folder-custom-python.png')
    evidence.checks.push('local folder uses actual project cwd and explicitly selected virtualenv interpreter')
    await closeRun()
    await page.setViewportSize({ width: 1280, height: 900 })
    const toolbar = page.locator('.editor-toolbar').first()
    const bounds = await toolbar.evaluate(el => ({ width: el.clientWidth, scroll: el.scrollWidth, right: el.getBoundingClientRect().right,
      childrenRight: Math.max(...[...el.children].map(child => child.getBoundingClientRect().right)) }))
    evidence.toolbar_1280 = bounds
    await screenshot('08-toolbar-1280.png')
    assert.ok(bounds.childrenRight <= bounds.right + 1, 'execution entry must not overflow the editor toolbar')
    assert.deepEqual(evidence.page_errors, []); assert.deepEqual(evidence.external_requests, [])
    evidence.execution_passed = true
  } catch (error) {
    evidence.error = error.message; evidence.stack = error.stack
    await screenshot('failure.png').catch(() => {})
    try { const runs = await api('/execution/runs'); if (createdRuns.has(runs.active_id)) await api('/execution/runs/' + runs.active_id + '/stop', 'POST', {}) } catch {}
    throw error
  } finally {
    fs.writeFileSync(path.join(output, 'browser-results.json'), JSON.stringify(evidence, null, 2))
    await browser.close()
  }
  try {
    if (process.env.REVIEWDESK_SKIP_GENERATION_REGRESSION !== '1') {
      for (const [script, subdir, phase] of [['generation-browser-smoke.cjs', 'generation-regression', ''], ['generation-model-switch-smoke.cjs', 'notebook-journal-regression', 'notebook']]) {
        const result = spawnSync(process.execPath, [path.join(__dirname, script)], { cwd: path.resolve(__dirname, '..'), encoding: 'utf8', timeout: 180000,
          env: { ...process.env, REVIEWDESK_TEST_URL: base, REVIEWDESK_TEST_OUTPUT: path.join(output, subdir), REVIEWDESK_MODEL_SWITCH_PHASE: phase } })
        fs.writeFileSync(path.join(output, subdir + '.log'), (result.stdout || '') + (result.stderr || ''))
        assert.equal(result.status, 0, result.error?.message || result.stderr || result.stdout)
      }
      evidence.generation_notebook_journal_regression = true
    }
    evidence.passed = true
  } catch (error) { evidence.passed = false; evidence.error = error.message; throw error }
  finally { fs.writeFileSync(path.join(output, 'browser-results.json'), JSON.stringify(evidence, null, 2)) }
  console.log('EXECUTION_BROWSER_SMOKE_OK ' + output)
}
main().catch(error => { console.error(error); process.exitCode = 1 })
