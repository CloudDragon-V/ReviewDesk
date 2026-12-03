import test from 'node:test'
import assert from 'node:assert/strict'
import { createFishingMusic } from '../src/fishing-music.js'

function deferred() {
  let resolve, reject
  const promise = new Promise((yes, no) => { resolve = yes; reject = no })
  return { promise, resolve, reject }
}
class FakeAudio extends EventTarget {
  paused = true
  currentTime = 0
  calls = 0
  pauses = 0
  loads = 0
  error = null
  queue = []
  play() {
    this.calls++
    const next = this.queue.shift()
    if (next instanceof Error) throw next
    this.paused = false
    return next || Promise.resolve()
  }
  pause() { this.paused = true; this.pauses++; this.dispatchEvent(new Event('pause')) }
  removeAttribute(name) { if (name === 'src') this.src = '' }
  load() { this.loads++; this.error = null; this.paused = true }
}
function fixture(saved, options = {}) {
  const page = new EventTarget()
  page.hidden = false
  const players = [], snapshots = [], writes = []
  const storage = { getItem: () => saved, setItem: (key, value) => writes.push({ key, value: JSON.parse(value) }) }
  const controller = createFishingMusic({ source: '/local/creek.wav', page, storage,
    createAudio: () => { const audio = new FakeAudio(); players.push(audio); return audio },
    onChange: state => snapshots.push(state), ...options })
  const visibility = hidden => { page.hidden = hidden; page.dispatchEvent(new Event('visibilitychange')) }
  return { controller, page, players, snapshots, writes, visibility }
}
const settle = async () => { await Promise.resolve(); await Promise.resolve() }

test('首次打开才同步请求播放，低音量循环；重复打开不叠加，收起保留位置', async () => {
  const { controller, players } = fixture()
  assert.equal(players.length, 0)
  assert.deepEqual(controller.snapshot(), { muted: false, volume: .25, playing: false, blocked: false })
  controller.open()
  assert.equal(players.length, 1)
  const audio = players[0]
  assert.equal(audio.calls, 1, 'play must occur synchronously inside the opening gesture')
  assert.equal(audio.preload, 'none'); assert.equal(audio.loop, true)
  assert.equal(audio.volume, .25); assert.equal(audio.src, '/local/creek.wav')
  controller.open(); assert.equal(audio.calls, 1)
  await settle()
  audio.currentTime = 12.5
  controller.close(); assert.equal(audio.paused, true)
  controller.open(); assert.equal(audio.calls, 2); assert.equal(audio.currentTime, 12.5)
  assert.equal(players.length, 1)
  controller.dispose()
})

test('静音和音量偏好保存，零音量暂停；静音打开不会创建或播放音频', async () => {
  const { controller, players, writes } = fixture('{"muted":true,"volume":0.4}')
  controller.open(); assert.equal(players.length, 0)
  controller.setMuted(false)
  assert.equal(players[0].volume, .4)
  await settle()
  controller.setVolume(0); assert.equal(players[0].paused, true)
  controller.setVolume(.5); await settle(); assert.equal(players[0].paused, false)
  controller.setMuted(true); assert.equal(players[0].muted, true); assert.equal(players[0].paused, true)
  assert.deepEqual(writes.at(-1).value, { muted: true, volume: .5 })
  controller.dispose()
})

test('坏偏好和受限localStorage不会阻止游戏配乐控制', () => {
  for (const saved of ['not json', '{"muted":"yes","volume":4}', 'null', '{"volume":"0.7"}']) {
    const { controller } = fixture(saved)
    assert.equal(controller.snapshot().volume, .25)
    assert.equal(controller.snapshot().muted, false)
    controller.dispose()
  }
  const { controller, players } = fixture(null, { storage: () => { throw new Error('denied') } })
  controller.open(); controller.setVolume(.3); controller.setMuted(true)
  assert.equal(players[0].paused, true)
  controller.dispose()
})

test('无效音量被忽略，数值边界被限制在0到1', () => {
  const { controller } = fixture()
  controller.setVolume(NaN); controller.setVolume(Infinity); controller.setVolume('0.4')
  assert.equal(controller.snapshot().volume, .25)
  controller.setVolume(2); assert.equal(controller.snapshot().volume, 1)
  controller.setVolume(-1); assert.equal(controller.snapshot().volume, 0)
  controller.dispose()
})

test('后台暂停；仅已打开且未静音时在返回页面后恢复', async () => {
  const { controller, players, visibility } = fixture()
  visibility(true); visibility(false); assert.equal(players.length, 0)
  controller.open(); await settle()
  visibility(true); assert.equal(players[0].paused, true)
  visibility(false); assert.equal(players[0].calls, 2)
  await settle()
  controller.setMuted(true); visibility(true); visibility(false)
  assert.equal(players[0].calls, 2)
  controller.close(); controller.setMuted(false); visibility(true); visibility(false)
  assert.equal(players[0].calls, 2)
  controller.dispose()
})

test('收起、静音或隐藏后才完成的play请求会再次被暂停', async () => {
  for (const action of ['close', 'mute', 'hide']) {
    const wait = deferred(), audio = new FakeAudio()
    audio.queue.push(wait.promise)
    const { controller, visibility } = fixture(null, { createAudio: () => audio })
    controller.open()
    if (action === 'close') controller.close()
    else if (action === 'mute') controller.setMuted(true)
    else visibility(true)
    audio.paused = false // Browser finally settles the old request after the state changed.
    wait.resolve(); await settle()
    assert.equal(audio.paused, true, action)
    assert.equal(controller.snapshot().playing, false)
    controller.dispose()
  }
})

test('关闭后重新打开，旧promise不会误停新的播放或把旧错误显示出来', async () => {
  for (const outcome of ['resolve', 'reject']) {
    const first = deferred(), second = deferred(), audio = new FakeAudio()
    audio.queue.push(first.promise, second.promise)
    const { controller } = fixture(null, { createAudio: () => audio })
    controller.open(); controller.close(); controller.open()
    first[outcome](new Error('old request')); await settle()
    assert.equal(audio.paused, false)
    assert.equal(controller.snapshot().blocked, false)
    second.resolve(); await settle()
    assert.equal(controller.snapshot().playing, true)
    assert.equal(audio.calls, 2)
    controller.dispose()
  }
})

test('播放被拒或同步失败仅显示重试状态，点击可再次播放', async () => {
  for (const failure of [new Error('blocked'), Promise.reject(new Error('blocked'))]) {
    const audio = new FakeAudio()
    audio.queue.push(failure)
    const { controller } = fixture(null, { createAudio: () => audio })
    controller.open(); await settle()
    assert.equal(controller.snapshot().blocked, true)
    audio.paused = true
    controller.retry(); await settle()
    assert.equal(audio.calls, 2)
    assert.equal(controller.snapshot().blocked, false)
    assert.equal(controller.snapshot().playing, true)
    controller.dispose()
  }
})

test('资源错误可重试，关闭后资源错误不弹出播放提示', async () => {
  const { controller, players } = fixture()
  controller.open(); await settle()
  players[0].error = { code: 4 }
  players[0].dispatchEvent(new Event('error'))
  assert.equal(players[0].paused, true); assert.equal(controller.snapshot().blocked, true)
  controller.retry(); await settle(); assert.equal(controller.snapshot().blocked, false)
  assert.equal(players[0].loads, 1, 'a resource error needs an explicit reload before play can recover')
  controller.close(); players[0].dispatchEvent(new Event('error'))
  assert.equal(controller.snapshot().blocked, false)
  controller.dispose()
})

test('没有可用Audio实现时给出重试状态，不抛出影响游戏的错误', () => {
  const { controller } = fixture(null, { createAudio: () => { throw new Error('audio unavailable') } })
  assert.doesNotThrow(() => controller.open())
  assert.equal(controller.snapshot().blocked, true)
  controller.dispose()
})

test('卸载移除监听、清空资源，晚到play不会重新发声或更新组件', async () => {
  const wait = deferred(), audio = new FakeAudio()
  audio.queue.push(wait.promise)
  const { controller, visibility, snapshots } = fixture(null, { createAudio: () => audio })
  controller.open(); controller.dispose()
  assert.equal(audio.paused, true); assert.equal(audio.src, ''); assert.equal(audio.loads, 1)
  const count = snapshots.length
  audio.paused = false; wait.resolve(); await settle()
  visibility(true); visibility(false)
  audio.dispatchEvent(new Event('playing')); audio.dispatchEvent(new Event('error'))
  controller.open(); controller.retry(); controller.dispose()
  assert.equal(audio.paused, true); assert.equal(audio.calls, 1)
  assert.equal(snapshots.length, count)
})
