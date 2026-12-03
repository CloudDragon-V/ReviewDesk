// Real media playback on an explicitly isolated loopback service; no external/AI requests.
// Usage: node fishing-music-smoke.cjs <loopback-url> <evidence-directory>
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'C:/Users/hq/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright')
const assert = require('node:assert/strict'), fs = require('node:fs'), path = require('node:path')

async function main() {
  const address = new URL(process.argv[2] || process.env.REVIEWDESK_TEST_URL)
  assert.ok(address.protocol === 'http:' && ['127.0.0.1', 'localhost'].includes(address.hostname))
  assert.equal(address.username + address.password + address.search + address.hash, '')
  assert.equal(address.pathname, '/')
  const output = path.resolve(process.argv[3] || process.env.REVIEWDESK_TEST_OUTPUT)
  fs.mkdirSync(output, { recursive: true })
  assert.equal(fs.existsSync(path.join(output, 'browser-results.json')), false)
  const evidence = { passed: false, url: address.origin, checks: [], media_requests: [],
    forbidden_requests: [], external_requests: [], page_errors: [], screenshots: [],
    simulated_visibility_events: true, no_paid_api: true, source_executed: false }
  const browser = await chromium.launch({ headless: true, channel: process.env.PLAYWRIGHT_CHANNEL || 'msedge' })
  const context = await browser.newContext({ viewport: { width: 1440, height: 960 }, reducedMotion: 'reduce' })
  let failAudio = false
  await context.route('**/*', route => {
    const request = route.request(), url = new URL(request.url())
    if (['http:', 'https:'].includes(url.protocol) && url.origin !== address.origin) {
      evidence.external_requests.push(url.origin); return route.abort('blockedbyclient')
    }
    if (url.pathname.startsWith('/api/') && !['GET', 'HEAD'].includes(request.method()) && !(url.pathname === '/api/fishing' && request.method() === 'POST')) {
      evidence.forbidden_requests.push(url.pathname); return route.abort('blockedbyclient')
    }
    if (/\.wav$/i.test(url.pathname)) {
      evidence.media_requests.push({ path: url.pathname, intentionally_failed: failAudio })
      if (failAudio) return route.abort('blockedbyclient')
    }
    return route.continue()
  })
  await context.addInitScript(() => {
    const NativeAudio = window.Audio, nativePlay = HTMLMediaElement.prototype.play
    const probe = window.__pondAudioProbe = { players: [], playCalls: 0, rejectNext: false, delayNext: false, pending: [] }
    function TrackedAudio(...args) { const audio = new NativeAudio(...args); probe.players.push(audio); return audio }
    TrackedAudio.prototype = NativeAudio.prototype
    Object.setPrototypeOf(TrackedAudio, NativeAudio)
    window.Audio = TrackedAudio
    HTMLMediaElement.prototype.play = function () {
      probe.playCalls++
      if (probe.rejectNext) { probe.rejectNext = false; return Promise.reject(new DOMException('Synthetic permission rejection', 'NotAllowedError')) }
      if (probe.delayNext) {
        probe.delayNext = false
        return new Promise((resolve, reject) => probe.pending.push(async () => {
          try { await nativePlay.call(this); resolve() } catch (error) { reject(error) }
        }))
      }
      return nativePlay.call(this)
    }
  })
  const page = await context.newPage()
  page.setDefaultTimeout(20000)
  page.on('pageerror', error => evidence.page_errors.push(error.message))
  const button = name => page.getByRole('button', { name, exact: true })
  async function api(route) {
    return page.evaluate(async route => {
      const info = await (await fetch('/api/bootstrap')).json()
      const response = await fetch('/api' + route, { headers: { 'X-ReviewDesk-Token': info.token } })
      if (!response.ok) throw new Error('Local fixture read failed: ' + response.status)
      return response.json()
    }, route)
  }
  const media = () => page.evaluate(() => {
    const probe = window.__pondAudioProbe, audio = probe.players.at(-1)
    return { count: probe.players.length, calls: probe.playCalls, ...(audio ? {
      paused: audio.paused, time: audio.currentTime, volume: audio.volume, muted: audio.muted,
      loop: audio.loop, preload: audio.preload, duration: Number.isFinite(audio.duration) ? audio.duration : null,
      source: audio.getAttribute('src'), error_code: audio.error?.code || null,
    } : {}) }
  })
  const playing = () => page.waitForFunction(() => {
    const audio = window.__pondAudioProbe.players.at(-1)
    return audio && !audio.paused && audio.currentTime > .1 && audio.readyState >= 2
  })
  const open = () => button('打开像素鱼塘').click()
  const close = () => button('收起鱼塘').click()
  async function screenshot(name) {
    await page.locator('.pond-panel').screenshot({ path: path.join(output, name + '.png') })
    evidence.screenshots.push(name + '.png')
  }
  async function visibility(hidden) {
    await page.evaluate(hidden => {
      Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden })
      document.dispatchEvent(new Event('visibilitychange'))
    }, hidden)
  }
  try {
    await page.goto(address.origin, { waitUntil: 'networkidle' })
    Object.assign(evidence, await page.evaluate(async () => { const info = await (await fetch('/api/bootstrap')).json(); return { version: info.version, build_id: info.build_id } }))
    if (process.env.REVIEWDESK_EXPECT_VERSION) assert.equal(evidence.version, process.env.REVIEWDESK_EXPECT_VERSION)
    assert.deepEqual((await api('/projects')).projects, [], 'requires an isolated fixture store without user projects')
    assert.equal((await media()).count, 0)
    assert.equal(evidence.media_requests.length, 0, 'closed initial UI must not preload or play music')
    await open(); await playing()
    const initial = await media()
    assert.equal(initial.count, 1); assert.equal(initial.volume, .25); assert.equal(initial.loop, true); assert.equal(initial.preload, 'none')
    assert.ok(initial.duration > 45 && initial.duration < 65)
    evidence.decoded_audio = await page.evaluate(async () => {
      const source = window.__pondAudioProbe.players[0].currentSrc
      const audio = await new OfflineAudioContext(1, 1, 22050).decodeAudioData(await (await fetch(source)).arrayBuffer())
      const samples = audio.getChannelData(0)
      let peak = 0, squares = 0
      for (const sample of samples) { peak = Math.max(peak, Math.abs(sample)); squares += sample * sample }
      return { duration: audio.duration, channels: audio.numberOfChannels, sample_rate: audio.sampleRate, peak, rms: Math.sqrt(squares / samples.length) }
    })
    assert.ok(evidence.decoded_audio.peak > .01 && evidence.decoded_audio.rms > .005)
    evidence.loop_boundary = await page.evaluate(() => {
      const audio = window.__pondAudioProbe.players[0]
      audio.currentTime = audio.duration - .25
      return { duration: audio.duration, seek_from: audio.currentTime }
    })
    await page.waitForFunction(() => {
      const audio = window.__pondAudioProbe.players[0]
      return !audio.paused && !audio.seeking && audio.currentTime < 2
    })
    Object.assign(evidence.loop_boundary, { crossed_boundary: true, time_after: (await media()).time })
    await screenshot('01-music-playing')
    await close()
    const paused = await media()
    assert.equal(paused.paused, true)
    await open(); await playing()
    const resumed = await media()
    assert.equal(resumed.count, 1); assert.ok(resumed.time >= paused.time)
    evidence.checks.push('no audio before click; real local WAV decodes nonzero PCM, plays at 25%, crosses its native loop boundary and resumes one player after fold')

    const volume = page.getByRole('slider', { name: '鱼塘配乐音量' })
    await volume.press('Home')
    for (let step = 0; step < 9; step++) await volume.press('ArrowRight')
    assert.equal((await media()).volume, .45)
    await button('静音鱼塘配乐').click(); assert.equal((await media()).paused, true)
    await page.reload({ waitUntil: 'networkidle' })
    assert.equal((await media()).count, 0)
    await open()
    assert.equal(await page.getByRole('slider', { name: '鱼塘配乐音量' }).inputValue(), '45')
    assert.equal((await media()).count, 0, 'saved mute must not create an audio stream')
    await button('开启鱼塘配乐').click(); await playing()
    assert.equal((await media()).volume, .45)
    await visibility(true); assert.equal((await media()).paused, true)
    await visibility(false); await playing()
    await button('静音鱼塘配乐').click()
    const mutedCalls = (await media()).calls
    await visibility(true); await visibility(false)
    assert.equal((await media()).calls, mutedCalls)
    await button('开启鱼塘配乐').click(); await playing()
    evidence.checks.push('volume/mute survive reload; visibility events pause real media and only restore an open unmuted pond')

    await close()
    await page.evaluate(() => { window.__pondAudioProbe.rejectNext = true })
    await open(); await button('点此开启配乐').waitFor()
    assert.equal(await button('抛竿').isEnabled(), true)
    await screenshot('02-permission-retry')
    await button('点此开启配乐').click(); await playing()
    await close()
    await page.evaluate(() => { window.__pondAudioProbe.delayNext = true })
    await open(); await close()
    await page.evaluate(async () => { await Promise.all(window.__pondAudioProbe.pending.splice(0).map(start => start())) })
    assert.equal((await media()).paused, true)
    assert.equal((await media()).count, 1)
    evidence.checks.push('synthetic permission denial exposes retry; a delayed native play request cannot keep a closed pond playing')

    failAudio = true
    await page.reload({ waitUntil: 'networkidle' })
    await open(); await button('点此开启配乐').waitFor()
    evidence.resource_error_code = (await media()).error_code
    assert.ok(evidence.resource_error_code > 0, 'must exercise a real media loading failure, not only a play mock')
    assert.equal(await button('抛竿').isEnabled(), true)
    await screenshot('03-resource-retry')
    const before = await api('/fishing')
    assert.equal(before.state.biteAt, null, 'fixture must have no pending cast')
    await page.clock.install({ time: new Date() })
    const save = name => {
      const response = page.waitForResponse(r => new URL(r.url()).pathname === '/api/fishing' && r.request().method() === 'POST')
      return button(name).click().then(() => response).then(async response => { assert.equal(response.status(), 200); return response.json() })
    }
    const cast = await save('抛竿')
    const now = await page.evaluate(() => Date.now())
    await page.clock.fastForward(Math.max(1, cast.state.biteAt - now + 50))
    const caught = await save('收竿')
    const total = state => Object.values(state.records).reduce((sum, record) => sum + record.count, 0)
    assert.equal(total(caught.state), total(before.state) + 1)
    failAudio = false
    await button('点此开启配乐').click(); await playing()
    assert.equal((await media()).error_code, null)
    evidence.checks.push('aborted WAV gives actual media error; fishing still saves a catch; explicit retry reloads the resource and resumes native playback')
    await page.setViewportSize({ width: 320, height: 540 })
    await screenshot('04-narrow-music-controls')
    assert.ok(await page.locator('.pond-panel').evaluate(element => element.scrollWidth <= element.clientWidth + 1))
    await page.evaluate(() => {
      const app = document.querySelector('#app').__vue_app__
      if (!app) throw new Error('Mounted Vue application unavailable for lifecycle check')
      app.unmount()
    })
    const disposed = await media()
    assert.equal(disposed.paused, true); assert.equal(disposed.source, null)
    await visibility(true); await visibility(false)
    assert.equal((await media()).calls, disposed.calls)
    evidence.checks.push('320px controls fit; Vue unmount pauses, releases media source and removes visibility playback behavior')
    assert.deepEqual(evidence.external_requests, []); assert.deepEqual(evidence.forbidden_requests, []); assert.deepEqual(evidence.page_errors, [])
    evidence.passed = true
    console.log('FISHING_MUSIC_SMOKE_OK ' + output)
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
