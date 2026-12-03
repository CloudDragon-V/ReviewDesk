import test from 'node:test'
import assert from 'node:assert/strict'
import { streamEditorChat } from '../src/chat-stream.js'

const encode = text => new TextEncoder().encode(text)
const delta = text => JSON.stringify({ type: 'delta', text }) + '\r\n'

test('displays Chinese text before completion and handles arbitrary byte and event boundaries', async t => {
  let source, firstReceived
  const first = new Promise(resolve => { firstReceived = resolve })
  const body = new ReadableStream({ start(controller) { source = controller } })
  const payload = { question: '解释一下', content: 'x = 2' }
  const { signal } = new AbortController()
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    assert.equal(url, '/api/chat/stream')
    assert.equal(options.method, 'POST')
    assert.equal(options.headers['X-ReviewDesk-Token'], 'test')
    assert.deepEqual(JSON.parse(options.body), payload)
    assert.equal(options.signal, signal)
    return new Response(body)
  })
  const received = []
  const completed = streamEditorChat('test', payload, {
    signal, onDelta(text) { received.push(text); firstReceived() },
  })
  for (const byte of encode(delta('收到'))) source.enqueue(Uint8Array.of(byte))
  await first
  assert.deepEqual(received, ['收到'])
  source.enqueue(encode(delta('第二段') + '\n{"type":"done","usage":{"input_tokens":12}}'))
  source.close()
  assert.deepEqual(await completed, { type: 'done', usage: { input_tokens: 12 } })
  assert.deepEqual(received, ['收到', '第二段'])
})

test('reports a truncated response after displaying the text already received', async t => {
  t.mock.method(globalThis, 'fetch', async () => new Response(delta('保留这段')))
  const received = []
  await assert.rejects(streamEditorChat('test', {}, { onDelta: s => received.push(s) }), /连接已中断/)
  assert.deepEqual(received, ['保留这段'])
})

test('passes on server errors and discards malformed frames', async t => {
  const cases = [
    [delta('开头') + '{"type":"error","message":"模型暂时繁忙"}\n', /模型暂时繁忙/],
    ['{"type":"delta","text":42}\n', /数据格式/],
    ['garbled\n', /数据格式/],
  ]
  const fetchMock = t.mock.method(globalThis, 'fetch')
  for (const [body, error] of cases) {
    fetchMock.mock.mockImplementation(async () => new Response(body))
    await assert.rejects(streamEditorChat('test', {}, { onDelta() {} }), error)
  }
  fetchMock.mock.mockImplementation(async () => Response.json({ detail: '请配置模型密钥' }, { status: 400 }))
  await assert.rejects(streamEditorChat('test', {}, { onDelta() {} }), /请配置模型密钥/)
})

test('aborting an active fetch ends reading without waiting for a terminal frame', async t => {
  const request = new AbortController()
  t.mock.method(globalThis, 'fetch', async (_url, { signal }) => new Response(new ReadableStream({
    start(controller) {
      controller.enqueue(encode(delta('第一段')))
      signal.addEventListener('abort', () => controller.error(signal.reason), { once: true })
    },
  })))
  await assert.rejects(streamEditorChat('test', {}, { signal: request.signal, onDelta() { request.abort() } }), { name: 'AbortError' })
})
