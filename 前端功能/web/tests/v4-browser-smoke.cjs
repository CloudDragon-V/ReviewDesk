// Run via 其它/tests/v4_browser_server.py; only the model transport is simulated.
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'C:/Users/hq/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')

async function main() {
  const base = process.env.REVIEWDESK_TEST_URL
  assert.ok(base && new URL(base).hostname === '127.0.0.1')
  const output = process.env.REVIEWDESK_TEST_OUTPUT || path.resolve(__dirname, '../../../其它/verification/v4-ui')
  fs.mkdirSync(output, {recursive: true})
  const browser = await chromium.launch({headless: true, channel: process.env.PLAYWRIGHT_CHANNEL || 'msedge'})
  const page = await browser.newPage({viewport: {width: 1500, height: 1000}, acceptDownloads: true})
  const errors = [], steps = []
  page.setDefaultTimeout(12000)
  page.on('pageerror', error => errors.push(error.message))
  const tab = name => page.getByRole('navigation', {name: '代码阅读功能'}).getByRole('button', {name}).click()
  const button = name => page.getByRole('button', {name, exact: true})
  const modal = page.getByRole('dialog')
  const confirm = () => modal.getByRole('button', {name: '确认范围并发送给 DeepSeek'}).click()
  try {
    await page.goto(base)
    await tab('知识检索')
    const question = '为什么改变价格后报价仍然不变？'
    await page.getByLabel('知识库查询').fill(question)
    await button('用 AI 补充搜索词').click()
    assert.equal(await modal.locator('.preview-context').innerText(), question)
    await confirm()
    await page.getByText(/本次补充词 · quote cache/).waitFor()
    const cards = page.locator('.search-result')
    await cards.first().waitFor()
    for (const card of await cards.all()) {
      const symbol = await card.getByRole('heading').innerText()
      await card.getByRole('checkbox').setChecked(['amount.quote', 'policy.set_price'].includes(symbol))
    }
    await page.getByText('已选 2 个片段', {exact: false}).waitFor()
    steps.push('用户确认问题后获取两组搜索词，从不同文件选择两个函数')
    await button('用这些源码生成说明').click()
    const context = await modal.locator('.preview-context').innerText()
    assert.ok(context.includes(question) && context.includes('@cache') && context.includes('current_price = amount'))
    assert.ok(!context.includes('unrelated.py'))
    await confirm()
    await page.locator('.markdown-body').getByText('价格变更与缓存', {exact: true}).waitFor()
    await tab('知识检索')
    await button('用这些源码核查').click()
    assert.equal(await modal.locator('.preview-context').innerText(), context)
    await confirm()
    const finding = page.locator('.review-finding').filter({hasText: '变价后仍返回缓存价格'})
    await finding.waitFor()
    await finding.getByRole('button', {name: /定位源码/}).click()
    await page.locator('.source-panel .code-line.selected').getByText('@cache', {exact: false}).first().waitFor()
    await finding.getByRole('button', {name: /第二处证据/}).click()
    assert.equal(await page.locator('.source-panel .code-line.selected').getAttribute('data-line'), '8')
    assert.ok((await page.locator('.source-panel .code-line.selected').innerText()).includes('current_price = amount'))
    const note = '已核对缓存键和价格更新行。'
    await finding.getByRole('textbox').fill(note)
    await finding.getByRole('button', {name: '已确认', exact: true}).click()
    await page.waitForFunction(() => !!document.querySelector('.review-finding button.primary[disabled]'))
    steps.push('两次预览正文相同；点击主证据和第二处证据，记录判断依据')
    for (const format of ['JSON', 'Markdown']) {
      const download = page.waitForEvent('download')
      await page.getByRole('link', {name: '下载审查 ' + format, exact: true}).click()
      const file = path.join(output, format === 'JSON' ? 'review.json' : 'review.md')
      await (await download).saveAs(file)
      const saved = fs.readFileSync(file, 'utf8')
      assert.ok(saved.includes(note) && saved.includes('policy.py'))
    }
    await page.reload()
    await page.locator('.job-history summary').click()
    const record = page.locator('.job-history-list li').filter({hasText: '代码审查'}).first()
    await record.getByRole('button', {name: /打开任务结果/}).click()
    await finding.waitFor()
    assert.equal(await finding.getByRole('textbox').inputValue(), note)
    assert.equal(await finding.getByRole('button', {name: '已确认', exact: true}).isDisabled(), true)
    steps.push('真实下载 Markdown/JSON，重载后从任务历史重开并恢复确认状态和依据')
    assert.deepEqual(errors, [])
    await page.screenshot({path: path.join(output, 'review.png')})
    const result = {ok: true, steps, errors, checked_at: new Date().toISOString(), real_provider_requests: 0}
    fs.writeFileSync(path.join(output, 'v4-results.json'), JSON.stringify(result, null, 2))
    console.log(JSON.stringify(result))
  } catch (error) {
    console.error('Steps completed:', steps, '\nPage text:', (await page.locator('body').innerText()).slice(-3500))
    throw error
  } finally {
    await browser.close()
  }
}
main().catch(error => { console.error(error); process.exitCode = 1 })
