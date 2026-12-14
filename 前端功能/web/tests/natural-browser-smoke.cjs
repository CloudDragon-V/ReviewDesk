// From the repository root: node 前端功能/web/tests/natural-browser-smoke.cjs 其它/verification/v07-natural-ui
// Real Edge, local backend, temporary workspace. Only the built-in demo and a synthetic exception may run.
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
import hashlib, json, sys, tempfile, threading, time
from pathlib import Path
from unittest.mock import patch
import uvicorn

def offline(event, args):
    if event == 'socket.connect' and args[1][0] not in ('127.0.0.1', '::1'):
        raise AssertionError('External network disabled')

sys.addaudithook(offline)
sys.path.insert(0, str(Path.cwd() / '后端功能'))
from reviewdesk.web_api import create_app
from reviewdesk.intent_precompile import DEMO_FILES, demo_response

dist = Path.cwd() / '前端功能' / 'web' / 'dist'
with (tempfile.TemporaryDirectory(prefix='reviewdesk-natural-') as tmp,
      patch('reviewdesk.storage.CredentialStore.get_key', return_value=''),
      patch('reviewdesk.storage.CredentialStore.set_key', side_effect=AssertionError),
      patch('reviewdesk.storage.CredentialStore.delete_key', side_effect=AssertionError),
      patch('reviewdesk.api.DeepSeekClient._request', side_effect=AssertionError) as deepseek,
      patch('reviewdesk.openai_api.OpenAIClient._request', side_effect=AssertionError) as openai):
    app = create_app(Path(tmp) / 'data', dist)
    expected = {e['path']: e['new'] for e in demo_response(DEMO_FILES)['edits']}
    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=0, log_level='error'))
    thread = threading.Thread(target=server.run)
    thread.start()
    try:
        while thread.is_alive() and not server.started:
            time.sleep(.02)
        assert server.started
        print(json.dumps(dict(port=server.servers[0].sockets[0].getsockname()[1],
              dist=hashlib.sha256((dist / 'index.html').read_bytes()).hexdigest(),
              before=DEMO_FILES, after=expected)), flush=True)
        sys.stdin.buffer.read(1)
    finally:
        server.should_exit = True
        thread.join()
    deepseek.assert_not_called()
    openai.assert_not_called()
`

async function smoke(page, setup, output, result) {
  const origin = 'http://127.0.0.1:' + setup.port
  const button = (name, where = page) => where.getByRole('button', { name, exact: true })
  const dialog = page.locator('dialog.intent-dialog')
  const description = dialog.locator('textarea[aria-label="需求描述"]')
  const submit = dialog.locator('.intent-submit')
  const editor = page.locator('.editor-document .cm-content[contenteditable="true"]')
  const generation = page.locator('.generation-dialog')
  const run = page.locator('.run-dialog')
  const entry = run.locator('[aria-label="运行入口文件"]')
  const broken = "raise ValueError('PRIVATE-' + 'DETAIL')"
  const passive = new Set(['/api/editor/open', '/api/settings/layout', '/api/fishing'])
  const regular = new Set(['/api/import', '/api/generation/preview', '/api/generation/demo', '/api/execution/compile'])
  let permit
  page.setDefaultTimeout(18000)
  page.on('pageerror', error => result.errors.push(error.message))
  page.on('response', response => {
    if (response.status() >= 400) result.errors.push(response.status() + ' ' + new URL(response.url()).pathname)
  })
  // Save, generate, apply and execute require an explicit click and matching payload.
  await page.route('**/*', async route => {
    const req = route.request()
    const { origin: site, pathname } = new URL(req.url())
    if (site === origin && req.method() === 'GET') return route.continue()
    if (site === origin && req.method() === 'POST') {
      if (passive.has(pathname)) return route.continue()
      result.posts.push(pathname)
      if (pathname.startsWith('/api/generation/') && /ONLY-IN-(ARGS|STDIN)/.test(req.postData())) {
        result.errors.push('Local run settings leaked to ' + pathname)
        return route.abort('blockedbyclient')
      }
      if (regular.has(pathname)) return route.continue()
      if (permit?.pathname === pathname && permit.accept(req.postDataJSON())) {
        permit = null
        return route.continue()
      }
    }
    result.errors.push('Blocked ' + req.method() + ' ' + pathname)
    return route.abort('blockedbyclient')
  })
  async function clickFor(control, pathname, accept) {
    if (accept) permit = { pathname, accept }
    const [response] = await Promise.all([
      page.waitForResponse(r => new URL(r.url()).pathname === pathname && r.request().method() === 'POST'),
      control.click()
    ])
    assert.equal(response.status(), 200, pathname)
    if (accept) assert.equal(permit, null, pathname)
    return response.json()
  }
  async function screenshot(name) {
    await page.screenshot({ path: path.join(output, name) })
    result.screenshots.push(name)
  }
  const bootstrap = await (await page.request.get(origin + '/api/bootstrap')).json()
  assert.deepEqual(bootstrap.keys, { deepseek: false, openai: false })
  result.version = bootstrap.version
  result.dist_sha256 = setup.dist
  async function get(pathname) {
    const response = await page.request.get(origin + '/api' + pathname, { headers: { 'X-ReviewDesk-Token': bootstrap.token } })
    assert.equal(response.status(), 200, pathname)
    return response.json()
  }
  const project = async id => (await get('/projects')).projects.find(p => p.id === id)
  const revision = id => get('/revisions/' + id)
  const sources = rev => Object.fromEntries(rev.sources.map(file => [file.path, file.content]))
  async function preview(control, count, mode = 'ai') {
    const value = await clickFor(control, '/api/generation/preview')
    assert.equal(value.mode, mode)
    assert.equal(value.requirements.length, count)
    const { plan } = value
    assert.equal(plan.source, 'local')
    assert.ok(plan.steps.length && plan.files.length)
    assert.deepEqual(plan.items.map(item => item.id), value.requirements.map(item => item.id))
    const panel = generation.locator('.generation-plan')
    await panel.locator('h3').filter({ hasText: '需求理解与实现计划' }).waitFor()
    const items = generation.locator('.generation-block-list button')
    assert.equal(await items.count(), count)
    assert.deepEqual(await panel.locator('ol li').allTextContents(), plan.steps)
    for (const [i, item] of plan.items.entries()) {
      await items.nth(i).click()
      assert.equal(await generation.locator('.generation-block-detail pre').textContent(), value.requirements[i].text)
      assert.equal(await panel.locator('b').textContent(), item.intent)
      assert.ok(item.intent && item.path === value.requirements[i].path)
      const displayed = await panel.innerText()
      for (const text of [...item.targets, ...item.constraints, ...item.acceptance]) assert.ok(displayed.includes(text), text)
    }
    result.previews.push({ mode, count, files: plan.files.map(file => file.path), steps: plan.steps.length })
    return value
  }
  async function execute(revisionId, file, expected) {
    assert.equal(await entry.inputValue(), file)
    const { run_id } = await clickFor(button('运行', run), '/api/execution/start', body =>
      body.revision_id === revisionId && body.entry_path === file && !body.interpreter_path && !body.args.length && !body.stdin)
    await run.locator('.run-output-heading h3').filter({ hasText: expected }).waitFor()
    const data = await get('/execution/runs/' + run_id)
    assert.equal(data.source_mode, 'workspace_copy')
    assert.equal(data.revision_id, revisionId)
    result.runs.push({ entry: file, status: data.status, exit_code: data.exit_code, stdout: data.stdout })
    return data
  }

  await page.goto(origin)
  assert.deepEqual((await get('/projects')).projects, [])
  await page.locator('.welcome-intent').click()
  assert.ok(await submit.isDisabled())
  const request = '计算一组成绩的平均值。\n约束：不得联网。\n验收：输入 60 和 80 时输出 70。'
  const block = '##\n# ' + request.replaceAll('\n', '\n# ') + '\n##'
  await description.fill(request)
  assert.equal(await dialog.locator('.intent-preview').textContent(), block)
  await screenshot('01-create.png')
  const first = await preview(submit, 1)
  assert.match(first.plan.items[0].constraints.join(), /不得联网/)
  assert.match(first.plan.items[0].acceptance.join(), /输出 70/)
  assert.ok(first.context_stats.estimated_tokens > 0 && Number(first.estimated_cost_usd) > 0)
  await button('设置模型密钥', generation).waitFor()
  const original = await revision(first.revision_id)
  assert.deepEqual(Object.keys(sources(original)), ['main.py'])
  assert.equal(sources(original)['main.py'].trim(), block)
  await screenshot('02-local-plan.png')
  await button('继续编辑', generation).click()

  await editor.locator('.cm-intent').filter({ hasText: '平均值' }).first().waitFor()
  await editor.press('Control+Home')
  await editor.press('Control+Alt+i')
  const extra = '过滤空成绩，若没有有效成绩则提示重新输入。'
  await description.fill(extra)
  assert.equal(await dialog.locator('.intent-preview').textContent(), '## ' + extra + ' ##')
  await submit.click()
  await editor.locator('.cm-intent').filter({ hasText: extra }).first().waitFor()
  await editor.press('Control+z')
  await editor.locator('.cm-intent').filter({ hasText: extra }).first().waitFor({ state: 'detached' })
  assert.ok((await editor.textContent()).includes('平均值'))
  await editor.press('Control+y')
  await editor.locator('.cm-intent').filter({ hasText: extra }).first().waitFor()
  await screenshot('03-highlighted-draft.png')
  await button('编译 / 运行').click()
  await run.locator('[aria-label="运行参数每行一项"]').fill('ONLY-IN-ARGS')
  await run.locator('.run-stdin summary').click()
  await run.locator('[aria-label="程序标准输入"]').fill('ONLY-IN-STDIN')
  const blocked = await clickFor(button('编译检查', run), '/api/execution/compile')
  assert.equal(blocked.status, 'blocked')
  assert.equal(blocked.includes_drafts, true)
  assert.equal(blocked.requirements.length, 2)
  assert.ok(await button('运行', run).isDisabled())
  await run.locator('.run-to-generation').waitFor()
  await screenshot('04-compile-blocked.png')
  const both = await preview(run.locator('.run-to-generation'), 2)
  assert.equal(both.revision_id, first.revision_id)
  assert.ok(both.requirements.some(item => item.text === extra))
  assert.equal((await project(original.project_id)).latest_revision_id, first.revision_id)
  assert.deepEqual(sources(await revision(first.revision_id)), sources(original))
  assert.deepEqual((await get('/execution/runs')).runs, [])
  await screenshot('05-two-requirements.png')
  await button('继续编辑', generation).click()
  result.checks.push('中文创建、规范注释、高亮、快捷插入和撤销重做、编译转预览、两条需求均保留、运行参数与输入未传入生成接口')

  // Restrict the negative path to a saved one-line fixture. Its exception text must stay out of the repair request.
  await editor.fill(broken)
  await clickFor(button('保存', page.locator('.editor-toolbar')), '/api/editor/save',
    body => body.revision_id === first.revision_id && body.path === 'main.py' && body.content.trim() === broken)
  await page.locator('.editor-toolbar button:disabled').filter({ hasText: /^保存$/ }).waitFor()
  await button('编译 / 运行').click()
  const saved = (await project(original.project_id)).latest_revision_id
  assert.notEqual(saved, first.revision_id)
  const failedSource = sources(await revision(saved))
  assert.deepEqual(Object.keys(failedSource), ['main.py'])
  assert.equal(failedSource['main.py'].trim(), broken)
  const failure = await execute(saved, 'main.py', '运行失败')
  assert.equal(failure.status, 'failed')
  assert.notEqual(failure.exit_code, 0)
  assert.match(failure.stderr, /ValueError: PRIVATE-DETAIL/)
  await run.locator('.run-repair').click()
  const repair = await description.inputValue()
  assert.match(repair, /ValueError/)
  assert.doesNotMatch(repair, /PRIVATE|DETAIL|Traceback|main\.py|[\\/]/)
  await screenshot('06-safe-repair.png')
  await description.fill(repair + ' 修改后输出成功。')
  await submit.click()
  await editor.locator('.cm-intent').filter({ hasText: '修改后输出成功' }).first().waitFor()
  assert.ok((await editor.textContent()).includes(broken))
  const repaired = await preview(page.locator('.generate-run'), 1)
  assert.match(repaired.requirements[0].text, /ValueError.*修改后输出成功/)
  assert.doesNotMatch(repaired.requirements[0].text, /PRIVATE|DETAIL|Traceback/)
  assert.equal((await project(original.project_id)).latest_revision_id, saved)
  assert.deepEqual(sources(await revision(saved)), failedSource)
  result.checks.push('实际运行抛错、修复草稿仅携带错误类型、用户补充文字后可预览且未自动保存')

  const demo = await preview(button('体验生成示例', generation), 1, 'demo')
  assert.equal(Number(demo.estimated_cost_usd), 0)
  assert.ok(demo.plan.items[0].targets.includes('controller.py · show_results'))
  assert.match(demo.plan.items[0].acceptance.join(), /未指定风险时展示全部结果/)
  assert.deepEqual(demo.plan.files.map(file => file.path).sort(), Object.keys(setup.before).sort())
  const before = await revision(demo.revision_id)
  assert.notEqual(before.project_id, original.project_id)
  assert.deepEqual(sources(before), setup.before)
  await screenshot('07-free-demo.png')
  await clickFor(button('生成示例代码', generation), '/api/generation/generate', body => body.preview_id === demo.preview_id)
  const files = generation.locator('.generation-diff-files button')
  const panes = generation.locator('.proposal-merge .cm-editor .cm-content[contenteditable="false"]')
  await panes.nth(1).waitFor()
  assert.equal(await files.count(), 3)
  for (const file of ['models.py', 'result_view.py', 'controller.py']) {
    await files.filter({ hasText: file }).click()
    await generation.locator('.generation-diff-title h3').filter({ hasText: file }).waitFor()
    await panes.nth(1).waitFor()
    assert.equal(await panes.count(), 2)
    const [left, right] = await panes.evaluateAll(elements => elements.map(el => el.getBoundingClientRect().left))
    assert.ok(left < right, 'Before and after must appear side by side')
    assert.doesNotMatch(await panes.nth(0).textContent(), /matches_risk|全部结果:/)
    assert.match(await panes.nth(1).textContent(), file === 'controller.py' ? /全部结果:/ : /matches_risk/)
  }
  await screenshot('08-side-by-side.png')
  await button('逐行差异', generation).click()
  await generation.locator('.generation-diff .added').first().waitFor()
  await generation.locator('.generation-diff .removed').first().waitFor()
  await button('双栏对照', generation).click()
  await panes.nth(1).waitFor()
  await generation.locator('.generation-tabs button').filter({ hasText: '自动审查' }).click()
  const automatic = generation.locator('.generation-checks')
  await automatic.getByRole('heading', { name: '生成前后检查' }).waitFor()
  const categoryCounts = []
  for (const label of ['本次新增', '原有问题', '已解决']) {
    const group = automatic.locator('nav button').filter({ hasText: label })
    await group.click()
    assert.equal(await group.getAttribute('aria-pressed'), 'true')
    const count = Number((await group.innerText()).split('·').at(-1).trim())
    assert.equal(await automatic.locator('article').count(), count)
    categoryCounts.push(count)
  }
  await screenshot('13-automatic-checks.png')
  assert.equal((await project(before.project_id)).latest_revision_id, demo.revision_id)
  await clickFor(button('应用并去运行', generation), '/api/generation/apply', body => body.revision_id === demo.revision_id)
  await entry.waitFor()
  const applied = (await project(before.project_id)).latest_revision_id
  assert.notEqual(applied, demo.revision_id)
  const appliedVersion = await revision(applied)
  assert.deepEqual(sources(appliedVersion), setup.after)
  const checks = appliedVersion.program.generation.checks
  assert.deepEqual(categoryCounts, [checks.new.length, checks.existing.length, checks.resolved.length])
  result.automaticChecks = { categoryCounts, complete: checks.complete, warnings: checks.warnings }
  assert.deepEqual(sources(await revision(demo.revision_id)), setup.before)
  assert.deepEqual((await get('/generation/notebook/' + applied)).requirements, [])
  assert.equal((await get('/execution/runs')).runs.length, 1, 'Apply must wait for explicit Run approval')
  const compiled = await clickFor(button('编译检查', run), '/api/execution/compile')
  assert.equal(compiled.status, 'passed')
  assert.equal(compiled.files_checked, 3)
  assert.equal(compiled.revision_id, applied)
  const success = await execute(applied, 'controller.py', '已完成')
  assert.equal(success.status, 'succeeded')
  assert.equal(success.exit_code, 0)
  const expected = '全部结果: 2\n高风险: 1\n低风险: 1'
  assert.equal(success.stdout.trim().replaceAll('\r\n', '\n'), expected)
  assert.equal(await run.locator('.run-output').textContent(), success.stdout)
  await screenshot('09-demo-output.png')
  assert.equal((await project(original.project_id)).latest_revision_id, saved)
  assert.deepEqual(result.errors, [])
  result.checks.push('三文件演示、本地生成、只读双栏及逐行切换、应用后独立确认运行、控制器输出与历史版本不变')
  await button('关闭', run).click()
  const memory = page.locator('.project-memory-dialog')
  const optIn = memory.locator('.memory-enabled')
  const history = memory.locator('.memory-history')
  const business = '显示结果时保留风险等级。'
  const convention = '只使用标准库。'
  const appliedText = demo.requirements[0].text
  const memoryPost = '/api/generation/memory'
  await page.locator('.project-memory-entry').click()
  await history.locator('article').first().waitFor()
  assert.equal(await optIn.isChecked(), false)
  assert.ok((await history.textContent()).includes(appliedText))
  assert.match(await history.textContent(), /controller\.py/)
  await history.locator('.memory-continue').first().click()
  assert.ok(await submit.isDisabled())
  assert.ok((await dialog.innerText()).includes('风险'))
  await description.fill('保留筛选条件并支持按文件名排序')
  await submit.click()
  await editor.locator('.cm-intent').filter({ hasText: '保留筛选条件' }).first().waitFor()
  assert.equal((await project(before.project_id)).latest_revision_id, applied)
  await editor.press('Control+z')
  await editor.locator('.cm-intent').filter({ hasText: '保留筛选条件' }).first().waitFor({state:'hidden'})
  await page.locator('.project-memory-entry').click()
  await memory.getByLabel('项目业务要求').fill(business)
  assert.ok(await history.locator('.memory-continue').first().isDisabled())
  result.checks.push('从已应用需求继续修改、只写草稿、可撤销，编辑记忆设置时保护未保存内容')
  await memory.getByLabel('开发约定').fill(convention + '\npassword="SYNTHETIC-ONLY"')
  await screenshot('10-history-and-settings.png')
  const stored = await clickFor(memory.locator('.memory-save'), memoryPost, body =>
    body.revision_id === applied && body.version === 0 && body.requirements === business && !body.enabled)
  assert.equal(stored.version, 1)
  assert.doesNotMatch(stored.conventions, /SYNTHETIC-ONLY/)
  assert.equal(stored.history[0].revision_id, applied)
  await memory.waitFor({ state: 'detached' })
  // Keep real checker results above. A separate response fixture exercises the
  // editor even when the demo intentionally has no findings. No DB data changes.
  const issue = { tool: 'ty', code: 'fixture', line: 1, column: 6, end_line: 1, end_column: 17,
    message: '界面测试诊断', severity: 'error', suggestion: '核对引用', path: 'models.py' }
  const fixture = { new: [issue], existing: [{ ...issue, path: 'result_view.py', tool: 'Ruff', severity: 'warning', end_column: 12 }],
    resolved: [{ ...issue, path: 'controller.py' }], warnings: [], complete: true }
  await page.route(origin + '/api/revisions/' + applied, async route => {
    const response = await route.fetch()
    const json = await response.json()
    json.program.generation.checks = fixture
    await route.fulfill({ response, json })
  }, { times: 1 })
  // Reopen in normal (preview-only) AI mode. Make both optional files large enough
  // that only one can fit alongside controller.py in the default context window.
  await page.reload()
  const picker = page.locator('.source-file-picker select')
  async function selectFile(name, fragment) {
    await picker.selectOption(name, { force: true })
    await editor.filter({ hasText: fragment }).waitFor()
  }
  const strip = page.locator('.diagnostic-strip')
  const diagnostic = strip.getByLabel('选择生成诊断')
  const mark = editor.locator('.cm-generation-diagnostic')
  await selectFile('models.py', 'class Finding')
  await strip.locator('.diagnostic-locate').click()
  await mark.filter({ hasText: 'dataclasses' }).waitFor()
  assert.equal(await diagnostic.locator('option').count(), 2)
  await diagnostic.selectOption('1')
  await mark.filter({ hasText: 'models' }).waitFor()
  assert.equal(await picker.inputValue(), 'result_view.py')
  assert.equal(await mark.count(), 1)
  await screenshot('14-diagnostic-fixture.png')
  const initialPosts = result.posts.length
  await strip.locator('.diagnostic-repair').click()
  assert.match(await description.inputValue(), /Ruff fixture.*\n界面测试诊断\n核对引用/)
  assert.equal(await editor.locator('.cm-intent').count(), 0)
  await description.fill('检查导入并保留现有功能。')
  await submit.click()
  await editor.locator('.cm-intent').filter({ hasText: '检查导入' }).waitFor()
  await strip.waitFor({ state: 'detached' })
  assert.equal(await mark.count(), 0)
  assert.equal(result.posts.length, initialPosts)
  await editor.press('Control+z')
  await mark.filter({ hasText: 'models' }).waitFor()
  await selectFile('controller.py', 'def show_results')
  assert.equal(await mark.count(), 0)
  assert.deepEqual((await revision(applied)).program.generation.checks, checks)
  result.checks.push('真实自动审查三分类与应用记录一致；独立合成诊断验证跨文件波浪线、定位、确认修复草稿、编辑失效和撤销恢复')
  for (const [name, fragment] of [['models.py', 'class Finding'], ['result_view.py', 'def visible_findings']]) {
    await selectFile(name, fragment)
    await editor.press('Control+End')
    await editor.press('Enter')
    await page.keyboard.insertText('# temporary fixture ' + 'x'.repeat(13500))
  }
  await selectFile('controller.py', 'def show_results')
  await editor.press('Control+Home')
  await editor.press('Control+Alt+i')
  await description.fill('为风险筛选增加中文帮助。')
  await submit.click()
  const base = await preview(page.locator('.generation-entry'), 1)
  assert.equal(base.revision_id, applied)
  assert.doesNotMatch(base.memory, /已应用需求：|显示结果时保留风险等级|SYNTHETIC-ONLY/)
  const comparison = generation.locator('.context-comparison')
  async function checkComparison(value) {
    const { full_estimated_tokens: full, estimated_tokens: current } = value.context_stats
    assert.ok(full > current && current > 0)
    await comparison.filter({ hasText: '全部源码 ' + full + ' → 当前 ' + current + ' Token' }).waitFor()
    assert.ok((await comparison.textContent()).includes('减少 ' + (full - current)))
    return { full, current }
  }
  result.context = { disabled: await checkComparison(base) }
  async function refreshWith(action) {
    const [response] = await Promise.all([
      page.waitForResponse(r => new URL(r.url()).pathname === '/api/generation/preview'),
      action(),
    ])
    assert.equal(response.status(), 200, await response.text())
    return response.json()
  }
  const manage = button('管理项目记忆与约定', generation)
  await manage.click()
  await optIn.check()
  const enabled = await refreshWith(() => clickFor(memory.locator('.memory-save'), memoryPost,
    body => body.revision_id === applied && body.version === 1 && body.enabled))
  assert.notEqual(enabled.preview_id, base.preview_id)
  assert.ok(enabled.memory.includes(business) && enabled.memory.includes(convention))
  assert.ok(enabled.memory.includes('已应用需求：' + appliedText))
  assert.doesNotMatch(enabled.memory, /SYNTHETIC-ONLY/)
  result.context.enabled = await checkComparison(enabled)
  assert.ok(result.context.enabled.current > result.context.disabled.current)
  await generation.locator('.generation-notebook pre').filter({ hasText: business }).waitFor()
  await screenshot('11-opt-in-recalculated.png')
  const omitted = enabled.context_map.find(item => !item.selected && !item.required)
  assert.ok(omitted)
  await generation.locator('.context-map summary').click()
  const manual = generation.getByLabel('固定携带 ' + omitted.path)
  const pinned = await refreshWith(() => manual.check())
  const picked = pinned.context_map.find(item => item.path === omitted.path)
  assert.ok(picked.manual && picked.selected)
  assert.ok(pinned.files.some(item => item.path === omitted.path))
  assert.notEqual(pinned.preview_id, enabled.preview_id)
  result.context.pinned = { path: omitted.path, ...await checkComparison(pinned) }
  await manual.scrollIntoViewIfNeeded()
  assert.ok(await manual.isChecked())
  await screenshot('12-pinned-context.png')
  const auto = await refreshWith(() => manual.uncheck())
  assert.deepEqual(auto.files, enabled.files)
  await manage.click()
  await memory.locator('.memory-clear').click()
  const cleared = await refreshWith(() => clickFor(memory.locator('.memory-clear-confirm'), memoryPost,
    body => body.revision_id === applied && body.version === 2 && !body.enabled && !body.requirements && !body.conventions))
  assert.equal(cleared.memory, base.memory)
  const record = await get('/generation/memory/' + applied)
  assert.equal(record.history[0].text, appliedText)
  assert.equal(record.enabled, false)
  assert.equal(record.version, 3)
  assert.equal((await get('/generation/memory/' + saved)).history.length, 0)
  assert.deepEqual(sources(await revision(applied)), setup.after)
  assert.equal(result.posts.filter(route => route === '/api/generation/generate').length, 1)
  assert.deepEqual(result.errors, [])
  result.checks.push('项目记忆默认关闭、脱敏存储、启用重算、已应用历史、手动固定与取消、Token 对比、清空后保留历史和项目隔离')
  result.passed = true
}

async function main(scenario = smoke, source = fixture, folder = 'v07-natural-ui') {
  const output = path.resolve(process.argv[2] || path.join(root, '其它/verification', folder))
  fs.mkdirSync(output, { recursive: true })
  const result = { passed: false, checks: [], screenshots: [], previews: [], runs: [], posts: [], errors: [] }
  const backend = spawn(python, ['-I', '-B', '-X', 'utf8', '-c', source], {
    cwd: root, windowsHide: true, stdio: ['pipe', 'pipe', 'inherit']
  })
  const stopped = once(backend, 'close')
  let browser, page
  try {
    const lines = createInterface({ input: backend.stdout })
    const [line] = await Promise.race([once(lines, 'line', { signal: AbortSignal.timeout(30000) }), stopped])
    assert.equal(typeof line, 'string', 'Isolated backend startup failed')
    browser = await chromium.launch({ headless: true, channel: process.env.PLAYWRIGHT_CHANNEL || 'msedge' })
    result.browser = browser.version()
    page = await browser.newPage({ viewport: { width: 1480, height: 1000 }, serviceWorkers: 'block' })
    await scenario(page, JSON.parse(line), output, result)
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
  console.log('NATURAL_BROWSER_VERIFIED', path.join(output, 'result.json'))
}
module.exports = { main, fixture }
if (require.main === module) main().catch(error => { console.error(error); process.exitCode = 1 })
