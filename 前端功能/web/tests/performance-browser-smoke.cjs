// From the repository root: node 前端功能/web/tests/performance-browser-smoke.cjs <output-dir> [0.6.8|workspace] [rounds] [files]
// A new Edge context per sample. Only the isolated loopback server and synthetic projects are used.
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
import hashlib, json, sys, tempfile, threading, time, zipfile
from pathlib import Path
from unittest.mock import patch
import uvicorn

def offline(event, args):
    if event == 'socket.connect' and args[1][0] not in ('127.0.0.1', '::1'):
        raise AssertionError('External network disabled in performance tests')

def finish(job):
    limit = time.monotonic() + 90
    while time.monotonic() < limit:
        status = workspace.store.get_job(job)
        if status['status'] not in ('queued', 'running'):
            assert status['status'] == 'succeeded', status['error']
            return status['result']
        time.sleep(.02)
    raise TimeoutError('Synthetic fixture import did not finish')

def source(index):
    return f'# perf_{index:04}\n' + ''.join(
        f'def score_{index:04}_{j}(value):\n    adjusted = value + {index+j}\n    return adjusted * {j+1}\n\n'
        for j in range(8))

sys.addaudithook(offline)
version, count = sys.argv[1], int(sys.argv[2])
with tempfile.TemporaryDirectory(prefix='reviewdesk-perf-') as tmp:
    tmp = Path(tmp)
    base = Path.cwd()
    if version != 'workspace':
        stem = base / '其它' / '安装包' / ('ReviewDeskReading-' + version)
        archive = Path(str(stem) + '-Source.zip')
        sums = Path(str(stem) + '-SHA256SUMS.txt').read_text(encoding='utf-8-sig')
        with archive.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        assert [digest, archive.name] in [line.split() for line in sums.splitlines()], 'Bad source archive checksum'
        base = tmp / 'archive'
        with zipfile.ZipFile(archive) as release:
            for member in release.namelist():
                if member.startswith(('后端功能/reviewdesk/', '前端功能/web/dist/')):
                    release.extract(member, base)
    dist = base / '前端功能' / 'web' / 'dist'
    assert (dist / 'index.html').is_file()
    sys.path.insert(0, str(base / '后端功能'))
    from reviewdesk.web_api import create_app
    with (patch('reviewdesk.storage.CredentialStore.get_key', return_value=''),
          patch('reviewdesk.storage.CredentialStore.set_key', side_effect=AssertionError),
          patch('reviewdesk.storage.CredentialStore.delete_key', side_effect=AssertionError),
          patch('reviewdesk.api.DeepSeekClient._request', side_effect=AssertionError),
          patch('reviewdesk.openai_api.OpenAIClient._request', side_effect=AssertionError)):
        app = create_app(tmp / 'data', dist)
        workspace = app.state.workspace
        # Keep the project selector expanded from round one; no layout write during the measured open.
        workspace.store.save_preferences({'workspace_layout': {'projectExpanded': True}})
        large = tmp / 'large'
        large.mkdir()
        for i in range(count):
            (large / f'perf_{i:04}.py').write_bytes(source(i).encode('utf-8'))
        big = finish(workspace.import_folder('Benchmark', str(large)))
        first = finish(workspace.import_files('Starter', [{'path':'ready.py','content':'# ready\nready = True\n'}], new_project=True))
        assert len(workspace.get_revision(big['revision_id'])['sources']) == count
        assert workspace.knowledge.list_projects()[0]['latest_revision_id'] == first['revision_id']
        server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=0, log_level='error'))
        thread = threading.Thread(target=server.run)
        thread.start()
        try:
            while thread.is_alive() and not server.started:
                time.sleep(.02)
            assert server.started
            print(json.dumps(dict(port=server.servers[0].sockets[0].getsockname()[1], revision=big['revision_id'],
                 dist=hashlib.sha256((dist / 'index.html').read_bytes()).hexdigest())), flush=True)
            sys.stdin.buffer.read(1)
            assert (large / 'perf_0001.py').read_bytes() == source(1).encode()
            assert len(workspace.knowledge.list_revisions(big['project_id'])) == 1
        finally:
            server.should_exit = True
            thread.join()
`

const median = values => {
  const sorted = values.slice().sort((a, b) => a - b)
  const i = Math.floor(sorted.length / 2)
  return Number(((sorted[i] + sorted[sorted.length - 1 - i]) / 2).toFixed(2))
}

// Timings stay inside the browser. Exclude locator waits and Playwright round trips.
function instrument() {
  performance.setResourceTimingBufferSize(2000)
  window.pending = { phase: 'startup', file: 'ready', suffix: '', start: 0 }
  const measure = entry => {
    let frames = 0, longest = 0, previous = entry.start
    function check() {
      const now = performance.now()
      longest = Math.max(longest, now - previous)
      previous = now
      frames++
      const editor = document.querySelector('.editor-document .cm-content[contenteditable="true"]')
      if (!editor || !editor.getClientRects().length || document.querySelector('.editor-loading') ||
          document.querySelector('.source-file-picker select')?.value !== entry.file + '.py' ||
          editor.querySelector('.cm-line')?.textContent !== '# ' + entry.file + entry.suffix ||
          (entry.suffix && !document.querySelector('.editor-status')?.textContent.includes('未保存'))) {
        return requestAnimationFrame(check)
      }
      const ready = performance.now()
      // Wait a second frame to allow the verified editable view to paint before the next operation.
      requestAnimationFrame(() => {
        const resources = performance.getEntriesByType('resource').filter(e => e.startTime >= entry.start && e.responseEnd <= ready)
        const api = resources.filter(e => new URL(e.name).pathname.startsWith('/api/')).map(e => ({
          path: new URL(e.name).pathname.replace(/[a-f0-9]{32}/g, ':id'),
          dur: Math.round(e.duration), bytes: e.encodedBodySize, offset: Math.round(e.startTime - entry.start)
        }))
        entry.done = { phase: entry.phase, file: entry.file,
          ms: +(ready - entry.start).toFixed(2), frames, longest: +longest.toFixed(2), api,
          transferBytes: resources.reduce((total, e) => total + e.encodedBodySize, 0) }
      })
    }
    requestAnimationFrame(check)
  }
  measure(window.pending)
  for (const kind of ['click', 'keydown']) window.addEventListener(kind, event => {
    const entry = window.pending
    if (entry.kind !== event.type || entry.start !== undefined || !event.isTrusted) return
    entry.start = performance.now()
    measure(entry)
  }, true)
}

async function sample(page, setup, files, errors) {
  const origin = 'http://127.0.0.1:' + setup.port
  page.setDefaultTimeout(30000)
  page.on('pageerror', error => errors.push(error.message))
  page.on('response', res => { if (res.status() >= 400) errors.push(res.status() + ' ' + new URL(res.url()).pathname) })
  await page.route('**/*', route => {
    const req = route.request(), url = new URL(req.url())
    if (url.origin === origin && (req.method() === 'GET' ||
        (req.method() === 'POST' && ['/api/editor/open', '/api/settings/layout', '/api/fishing'].includes(url.pathname)))) {
      return route.continue()
    }
    errors.push('Blocked ' + url.pathname)
    return route.abort()
  })
  await page.addInitScript(instrument)
  const steps = []
  async function collect() {
    const done = await page.waitForFunction(() => window.pending?.done)
    steps.push(await done.jsonValue())
    await done.dispose()
  }
  async function operation(phase, file, perform, suffix = '') {
    await page.evaluate(entry => { window.pending = entry }, { phase, file, suffix, kind: phase === 'key' ? 'keydown' : 'click' })
    await perform()
    await collect()
  }
  await page.goto(origin, { waitUntil: 'commit' })
  await collect()
  const manager = page.locator('.project-manager[open]')
  await operation('project', 'perf_0000', () => manager.locator('.project-select').filter({ hasText: 'Benchmark' }).click())
  assert.equal(await page.locator('select[aria-label="切换代码版本"]').inputValue(), setup.revision)
  assert.equal(await page.locator('.explorer-switch button').first().locator('span').textContent(), String(files))
  const switchTo = (phase, file, suffix) => operation(phase, file,
    () => page.locator((phase === 'first' ? '.explorer-row' : '.editor-tab button') + '[title="' + file + '.py"]').click(), suffix)
  for (const index of [1, 2, 3]) await switchTo('first', 'perf_000' + index)
  for (const index of [2, 1, 3, 2, 1]) await switchTo('cached', 'perf_000' + index)
  const editor = page.locator('.editor-document .cm-content')
  await editor.focus()
  await page.keyboard.press('Control+Home')
  await page.keyboard.press('End')
  let suffix = ''
  for (const key of 'codex') {
    suffix += key
    await operation('key', 'perf_0001', () => page.keyboard.press(key), suffix)
  }
  await switchTo('cached', 'perf_0002')
  await switchTo('cached', 'perf_0001', suffix)
  assert.equal(await editor.locator('.cm-line').first().textContent(), '# perf_0001codex')
  assert.deepEqual(errors, [])
  const metrics = {}
  for (const name of ['startup', 'project', 'first', 'cached', 'key']) {
    metrics[name] = median(steps.filter(s => s.phase === name).map(s => s.ms))
  }
  return { metrics, steps }
}

// Exercise the far end of the tree after timing, including a dirty document which must remain intact.
async function verifyTree(page, files, keyboard) {
  const file = index => 'perf_' + String(index).padStart(4, '0') + '.py'
  const row = index => page.locator('.explorer-row[title="' + file(index) + '"]')
  const list = page.locator('.workspace-explorer .explorer-scroll')
  const search = page.locator('.workspace-explorer input[type=search]')
  const rendered = await list.locator('.explorer-row').count()
  if (keyboard && files >= 400) assert.ok(rendered > 0 && rendered < files, 'Large file tree should render only its viewport')
  const inView = (index, focused) => page.waitForFunction(({ title, focused }) => {
    const list = document.querySelector('.workspace-explorer .explorer-scroll')
    const button = list.querySelector('.explorer-row[title="' + title + '"]')
    if (!button || (focused && document.activeElement !== button)) return false
    const view = list.getBoundingClientRect(), rect = button.getBoundingClientRect()
    return rect.height > 0 && rect.bottom > view.top && rect.top < view.bottom
  }, { title: file(index), focused })
  const checkContent = expected => page.waitForFunction(text => {
    const first = document.querySelector('.editor-document .cm-content[contenteditable="true"] .cm-line')
    return first?.textContent === text && !document.querySelector('.editor-loading')
  }, expected)
  await list.evaluate(el => { el.scrollTop = el.scrollHeight })
  await inView(files - 1, false)
  await row(files - 1).focus()
  await page.keyboard.press('Enter')
  await checkContent('# ' + file(files - 1).slice(0, -3))
  if (keyboard) {
    await row(files - 1).focus()
    for (const [key, index] of [['Home', 0], ['End', files - 1], ['ArrowUp', files - 2], ['ArrowDown', files - 1]]) {
      await page.keyboard.press(key)
      await inView(index, true)
    }
  }
  await search.fill(file(1))
  await inView(1, false)
  assert.equal(await list.locator('.explorer-row').count(), 1)
  await row(1).click()
  await checkContent('# perf_0001codex')
  await search.clear()
  await page.waitForFunction(() => document.querySelectorAll('.workspace-explorer .explorer-row').length > 1)
  assert.equal(await row(1).getAttribute('aria-current'), 'true')
  return { rendered, lastOpened: file(files - 1), keyboard, draftRestoredFromSearch: true }
}

async function verifyLists(page, files) {
  const button = name => page.getByRole('button', { name, exact: true })
  const index = String(files - 1).padStart(4, '0')
  const functionName = 'score_' + index + '_0'
  const lastPath = 'perf_' + index + '.py'
  const stats = {}
  for (const [tab, label, selector, limit, search] of [
    ['模块与函数', '函数', '.symbol-picker button', 100, '搜索模块与函数'],
    ['变量变化', '变量', '.variable-card', 20, '搜索变量']
  ]) {
    if (!await button(tab).isVisible()) await button('展开更多功能').click()
    await button(tab).click()
    const rows = page.locator(selector)
    await rows.first().waitFor()
    const size = await rows.count()
    assert.ok(size > 0 && size <= limit, tab + ': ' + size)
    if (files >= 400) {
      const first = await rows.first().textContent()
      await button(label + '下一页').click()
      await page.waitForFunction(([selector, first]) => {
        const next = document.querySelector(selector)
        return next && next.textContent !== first
      }, [selector, first])
      assert.ok(await rows.count() <= limit)
      await button(label + '上一页').click()
      await page.waitForFunction(([selector, first]) => document.querySelector(selector)?.textContent === first,
        [selector, first])
    }
    await page.getByRole('searchbox', { name: search, exact: true }).fill(functionName)
    await rows.filter({ hasText: lastPath }).first().waitFor()
    const hits = await rows.allTextContents()
    assert.ok(hits.length && hits.every(text => text.includes(lastPath)))
    stats[tab] = { initialRows: size, paginationChecked: files >= 400, functionName, matches: hits.length }
  }
  return stats
}

async function main() {
  const [, , target, version = 'workspace', rounds = '5', files = '400'] = process.argv
  assert.ok(target && /^(workspace|\d+\.\d+\.\d+)$/.test(version))
  assert.ok(Number.isInteger(+rounds) && +rounds >= 3 && +rounds <= 30)
  assert.ok(Number.isInteger(+files) && +files >= 4 && +files <= 1500)
  const output = path.resolve(target)
  fs.mkdirSync(output, { recursive: true })
  const result = { passed: false, source: version, files: +files, functionsPerFile: 8, rounds: +rounds,
    definition: 'ms to first animation frame showing expected editable text, per-context medians, then median across contexts; startup is navigation to a 1-file project, server already running',
    samples: [], errors: [] }
  const backend = spawn(python, ['-I', '-B', '-X', 'utf8', '-c', fixture, version, files],
    { cwd: root, windowsHide: true, stdio: ['pipe', 'pipe', 'inherit'] })
  const stopped = once(backend, 'close')
  let browser, page
  try {
    const lines = createInterface({ input: backend.stdout })
    const [line] = await Promise.race([once(lines, 'line', { signal: AbortSignal.timeout(120000) }), stopped])
    assert.equal(typeof line, 'string', 'Isolated backend startup failed')
    const setup = JSON.parse(line)
    result.distIndexSha256 = setup.dist
    browser = await chromium.launch({ headless: true, channel: process.env.PLAYWRIGHT_CHANNEL || 'msedge' })
    result.browser = browser.version()
    for (let i = 0; i < +rounds; i++) {
      page = await browser.newPage({ viewport: { width: 1480, height: 1000 }, serviceWorkers: 'block' })
      const run = await sample(page, setup, +files, result.errors)
      const bootstrap = await (await page.request.get('http://127.0.0.1:' + setup.port + '/api/bootstrap')).json()
      assert.deepEqual(bootstrap.keys, { deepseek: false, openai: false })
      if (version !== 'workspace') assert.equal(bootstrap.version, version)
      result.version = bootstrap.version
      result.build = bootstrap.build_id
      const [major, minor, patch] = result.version.split('.').map(Number)
      const optimized = major > 0 || minor > 6 || (minor === 6 && patch >= 9)
      run.tree = await verifyTree(page, +files, optimized)
      if (optimized && i === +rounds - 1) result.lists = await verifyLists(page, +files)
      result.samples.push(run)
      console.log(i + 1, run.metrics)
      await page.close()
      page = null
    }
    result.medianMs = Object.fromEntries(Object.keys(result.samples[0].metrics)
      .map(k => [k, median(result.samples.map(run => run.metrics[k]))]))
    assert.deepEqual(result.errors, [])
    result.passed = true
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
  console.log('BROWSER_PERFORMANCE_VERIFIED', result.version, result.medianMs)
}
main().catch(error => { console.error(error); process.exitCode = 1 })
