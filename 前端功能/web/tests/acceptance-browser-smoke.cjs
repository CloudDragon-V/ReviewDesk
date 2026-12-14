// Run from the root. The transport is stubbed. All generation validation, writes and test execution are real.
const assert = require('node:assert/strict')
const path = require('node:path')
const { main, fixture } = require('./natural-browser-smoke.cjs')
const controlled = String.raw`
from reviewdesk.generation_workflow import usage_for_model
answers = []
def grade_model(system, raw, model, limit, **options):
    request = json.loads(raw)
    assert list(request['files']) == ['main.py']
    original = request['files']['main.py']
    assert '##' in original and '60' in original and len(answers) < 2
    if answers:
        assert 'def grade' in original, 'repair must use the actual previous version'
    op = '>=' if answers else '>'
    answers.append(op)
    code = ("def grade(score: int) -> str:\n"
            "    if not 0 <= score <= 100:\n        return '输入错误'\n"
            "    if score >= 90:\n        return '优秀'\n"
            "    if score >= 80:\n        return '良好'\n"
            f"    if score {op} 60:\n        return '及格'\n"
            "    return '不及格'\n")
    response = dict(summary='离线夹具，生成成绩判断函数', edits=[dict(path='main.py', old=original, new=code,
                    reason='实现分数边界')])
    return response, usage_for_model(model, note='Synthetic fixture, no paid call.')
`
const source = fixture.replace('dist = Path.cwd()', controlled + '\ndist = Path.cwd()')
  .replace("return_value=''", "return_value='local-synthetic-credential'")
  .replace('    app = create_app(', "    patch('reviewdesk.generation_workflow.DeepSeekClient.complete', side_effect=grade_model).start()\n    app = create_app(")
const request = ['编写函数 grade(score) 判断成绩等级，超出范围时提示输入错误。', '验收要求',
  '输入95，返回优秀', '输入80，返回良好', '输入60，返回及格', '输入59，返回不及格', '输入101，返回输入错误'].join('\n')

async function scenario(page, setup, output, result) {
  const origin = 'http://127.0.0.1:' + setup.port
  const shot = async name => {
    await page.screenshot({ path: path.join(output, name + '.png') })
    result.screenshots.push(name + '.png')
  }
  const button = (name, where = page) => where.getByRole('button', { name, exact: true })
  const form = page.locator('.intent-dialog')
  const gen = page.locator('.generation-dialog')
  const acceptance = page.locator('dialog.acceptance-dialog')
  page.setDefaultTimeout(24000)
  page.on('pageerror', e => result.errors.push(e.message))
  page.on('response', r => { if (r.status() >= 400) result.errors.push(r.status() + ' ' + new URL(r.url()).pathname) })
  await page.route('**/*', route => {
    const req = route.request(), url = new URL(req.url())
    if (url.origin !== origin) return route.abort()
    if (req.method() === 'POST') {
      result.posts.push(url.pathname)
      if (['/api/execution/start', '/api/acceptance/run'].includes(url.pathname)) {
        if (url.pathname !== '/api/acceptance/run' || req.postDataJSON().confirmed !== true) return route.abort()
      }
    }
    return route.continue()
  })
  const post = async (control, url) => {
    const [response] = await Promise.all([page.waitForResponse(r => r.request().method() === 'POST' &&
      r.url() === origin + '/api' + url), control.click()])
    assert.ok(response.ok(), url + ' ' + response.status())
    return response.json()
  }
  const bootstrap = await (await page.request.get(origin + '/api/bootstrap')).json()
  const get = async url => {
    const response = await page.request.get(origin + '/api' + url, { headers: { 'X-ReviewDesk-Token': bootstrap.token } })
    assert.ok(response.ok(), url)
    return response.json()
  }
  const job = async submission => {
    for (let i = 0; i < 240; ++i) {
      const item = await get('/jobs/' + submission.job_id)
      if (item.status === 'succeeded') return item.result
      if (['queued', 'running'].includes(item.status)) await new Promise(resolve => setTimeout(resolve, 100))
      else throw Error('Job failed ' + JSON.stringify(item).slice(0, 450))
    }
    throw Error('Job timeout')
  }
  async function apply() {
    const proposal = await job(await post(button('生成代码', gen), '/generation/generate'))
    assert.equal(proposal.checks.complete, true)
    assert.equal(proposal.edits.length, 1)
    assert.equal(proposal.edits[0].path, 'main.py')
    assert.match(proposal.edits[0].after, /^def grade/)
    const revision = await job(await post(button('应用全部改动', gen), '/generation/apply'))
    await gen.waitFor({ state: 'hidden' })
    await page.locator('.acceptance-entry').click()
    await acceptance.waitFor()
    return revision.revision_id
  }
  async function run(id, suite, count) {
    await acceptance.locator('.acceptance-run').click()
    await acceptance.locator('.acceptance-run-confirm').waitFor()
    assert.equal(result.posts.filter(x => x === '/api/acceptance/run').length, count)
    const run = await job(await post(acceptance.locator('.acceptance-run-confirm'), '/acceptance/run'))
    assert.equal(run.revision_id, id)
    assert.equal(run.suite_id, suite.id)
    assert.equal(run.total, 5)
    await acceptance.locator('.acceptance-result').nth(4).waitFor()
    result.runs.push({ revision: id, passed: run.passed, total: run.total, actual: run.results.map(x => x.actual) })
    return run
  }
  result.version = bootstrap.version
  result.dist_sha256 = setup.dist
  result.transport = 'fixed offline test responses'
  await page.goto(origin)
  await page.locator('.welcome-intent').click()
  await form.locator('textarea').fill(request)
  await form.locator('.intent-submit').click()
  const before = await apply()
  await acceptance.locator('.acceptance-case').nth(4).waitFor()
  assert.deepEqual(await acceptance.locator('.case-input').evaluateAll(elements => elements.map(e => e.value)),
    ['95', '80', '60', '59', '101'])
  await shot('01-confirm')
  const suite = await post(acceptance.locator('.acceptance-confirm'), '/acceptance/confirm')
  assert.equal(suite.cases[2].expected, '及格')
  const first = await run(before, suite, 0)
  assert.equal(first.passed, 4)
  assert.equal(first.results[2].passed, false)
  assert.equal(first.results[2].actual, '不及格')
  await shot('02-failed-boundary')
  await acceptance.locator('.acceptance-repair').first().click()
  const repair = await form.locator('textarea').inputValue()
  for (const text of ['60', '及格', '不及格']) assert.ok(repair.includes(text), text)
  assert.equal(result.posts.filter(x => x === '/api/generation/generate').length, 1)
  await shot('03-review-repair')
  await form.locator('.intent-submit').click()
  await page.locator('.generation-entry').click()
  const after = await apply()
  assert.notEqual(before, after)
  const second = await run(after, suite, 1)
  assert.equal(second.passed, 5)
  assert.equal(second.previous.passed, 4)
  await acceptance.locator('.acceptance-previous').waitFor()
  await shot('04-passed-retest')
  const state = await get('/acceptance/' + after)
  const evaluation = await get('/lab/metrics/' + after)
  assert.equal(evaluation.attempts.length, 2)
  assert.equal(evaluation.attempts[0].tests.fixed, 1)
  assert.equal(evaluation.attempts[0].tests.regressed, 0)
  assert.equal(evaluation.attempts[0].input, null)
  assert.equal(evaluation.attempts[1].tests.passed, 4)
  assert.equal(state.suites.length, 1)
  assert.deepEqual(state.suites[0].cases, suite.cases)
  assert.deepEqual(state.runs.map(x => x.passed), [5, 4])
  assert.equal(result.posts.filter(x => x === '/api/acceptance/confirm').length, 1)
  assert.equal(result.posts.filter(x => x === '/api/acceptance/run').length, 2)
  assert.deepEqual(result.errors, [])
  result.checks.push('中文用例提取，人工确认，真实执行，定位 60 分错误，独立修复草稿，同套件重测')
  result.passed = true
}
if (require.main === module) main(scenario, source, 'v073-acceptance-ui').catch(error => { console.error(error); process.exitCode = 1 })
module.exports = { source, scenario }
