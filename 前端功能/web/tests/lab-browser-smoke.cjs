// Offline UI integration: controlled model protocol, real project analysis, cProfile and SQLite.
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { main, fixture } = require('./natural-browser-smoke.cjs')
const local = String.raw`
def local_reply(endpoint, payload=None):
    if endpoint == '/api/tags':
        return {'models': [{'name':'fixture-code:1'}, {'name':'fixture-vector:1'}, {'name':'blocked:cloud'}]}
    if endpoint == '/api/embed':
        assert payload['model'] == 'fixture-vector:1'
        return {'embeddings': [[1,0] if 'discount' in s or '折扣' in s else [0,1] for s in payload['input']]}
    assert endpoint == '/api/chat' and payload['model'] == 'fixture-code:1'
    raw = json.loads(payload['messages'][-1]['content'])
    assert list(raw['files']) == ['main.py']
    proposal = {'summary':'离线夹具，拆分购物折扣模块','edits':[
        {'path':'main.py', 'action':'replace','old':raw['files']['main.py'],
         'new':'from shop import discount\n\ndef main():\n    print(sum(discount(n) for n in range(1250)))\n\nif __name__ == "__main__":\n    main()\n',
         'reason':'主程序计算合计'},
        {'path':'shop.py','action':'create','old':'','new':'def discount(n):\n    return n / 2\n','reason':'新增折扣函数'}]}
    return {'message':{'content':json.dumps(proposal)},'done':True,'prompt_eval_count':123,'eval_count':45}
`
const source = fixture.replace('dist = Path.cwd()', local + '\ndist = Path.cwd()')
  .replace('    app = create_app(', "    patch('reviewdesk.ollama_client._request', side_effect=local_reply).start()\n    app = create_app(")

async function scenario(page, setup, output, result) {
  const origin = 'http://127.0.0.1:' + setup.port
  const shot = async name => {
    await page.screenshot({ path: path.join(output, name + '.png') })
    result.screenshots.push(name + '.png')
  }
  const gen = page.locator('.generation-dialog'), lab = page.locator('.lab-dialog')
  const button = (name, box = page) => box.getByRole('button', { name, exact: true })
  const tab = name => lab.locator('.lab-tabs button').filter({ hasText: name }).click()
  page.setDefaultTimeout(17000)
  page.on('pageerror', e => result.errors.push(e.message))
  page.on('response', r => { if (r.status() >= 400) result.errors.push(r.status() + ' ' + new URL(r.url()).pathname) })
  await page.route('**/*', route => {
    const req = route.request(), url = new URL(req.url())
    if (url.origin !== origin) return route.abort()
    if (req.method() === 'POST') result.posts.push(url.pathname)
    if (url.pathname === '/api/lab/profile') {
      const body = req.postDataJSON()
      if (body.confirmed !== true || body.entry_path !== 'main.py') return route.abort()
    }
    return route.continue()
  })
  const boot = await (await page.request.get(origin + '/api/bootstrap')).json()
  result.version = boot.version
  result.transport = 'simulated Ollama chat and embeddings, no model'
  result.dist_sha256 = setup.dist
  const api = async url => {
    const response = await page.request.get(origin + '/api' + url, { headers: { 'X-ReviewDesk-Token': boot.token } })
    assert.ok(response.ok(), url)
    return response.json()
  }
  await page.goto(origin)
  await page.locator('.welcome-intent').click()
  await page.locator('.intent-dialog textarea').fill('在 shop.py 增加折扣函数，主程序调用它计算总价。')
  await page.locator('.intent-submit').click()
  await button('设置模型密钥', gen).waitFor()
  await gen.locator('[aria-label="需求生成方式"]').selectOption('ollama')
  await gen.locator('.ollama-load').click()
  await gen.locator('.ollama-model').selectOption('fixture-code:1')
  assert.equal(await gen.locator('.ollama-model option').count(), 3)
  await gen.getByText(/仅发送至本机/).waitFor()
  assert.ok(!result.posts.includes('/api/generation/generate'))
  await shot('01-local-model')
  await button('生成代码', gen).click()
  await gen.getByText(/输入 123.*输出 45/).first().waitFor()
  await button('应用全部改动', gen).click()
  await gen.waitFor({state:'hidden'})
  await page.locator('.lab-entry').click()
  await lab.locator('.architecture-graph').waitFor()
  await shot('02-architecture')
  const id = (await api('/projects')).projects[0].latest_revision_id
  const graph = await api('/lab/architecture/' + id)
  assert.equal(graph.nodes.length, 2)
  assert.ok(graph.edges.some(e => e.source === 'main.py' && e.target === 'shop.py' && e.calls && e.imports))
  await tab('语义检索')
  await lab.locator('.semantic-query').fill('哪里计算折扣')
  await lab.locator('.semantic-submit').click()
  await lab.locator('.semantic-result').filter({hasText:'discount'}).first().waitFor()
  await lab.locator('.semantic-model-load').click()
  await lab.locator('.semantic-model').selectOption('fixture-vector:1')
  await lab.locator('.semantic-submit').click()
  await lab.getByText(/本机向量检索/).first().waitFor()
  assert.match(await lab.locator('.semantic-result').first().textContent(), /discount/)
  await shot('03-search')
  await tab('性能热点')
  await lab.locator('.profile-entry').selectOption('main.py')
  await lab.locator('.profile-run').click()
  assert.ok(!result.posts.includes('/api/lab/profile'))
  await lab.locator('.profile-confirm').click()
  const hot = lab.locator('tr').filter({hasText:'discount'})
  await hot.waitFor()
  assert.equal((await hot.locator('td').nth(1).innerText()).trim(), '1250')
  result.hotspot = await hot.innerText()
  await shot('04-profile')
  await tab('生成评价')
  await lab.locator('.metric-row').first().waitFor()
  assert.match(await lab.locator('.metric-row').first().innerText(), /123 \/ 45/)
  const [download] = await Promise.all([page.waitForEvent('download'), lab.locator('.export-metrics').click()])
  const raw = fs.readFileSync(await download.path(), 'utf8')
  const exported = JSON.parse(raw)
  assert.ok(!raw.includes('在 shop.py') && !raw.includes('def discount'))
  assert.equal(exported.attempts.length, 1)
  assert.equal(exported.attempts[0].files, 2)
  assert.equal(exported.attempts[0].version, id)
  assert.equal(exported.attempts[0].mode, 'ollama')
  await shot('05-metrics')
  assert.deepEqual(result.errors, [])
  result.checks.push('无云端密钥的两文件提案与应用、调用和导入架构、中文概念与模拟向量、真实 1250 次函数调用、评价导出')
  result.passed = true
}
main(scenario, source, 'v08-lab-ui').catch(error => { console.error(error); process.exitCode = 1 })
