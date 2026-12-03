import test from 'node:test'
import assert from 'node:assert/strict'
import { createSSRApp, effectScope, reactive } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { component } from './load-component.js'

const model = 'gpt-6.2-sol'
const options = [{ id: model, name: 'GPT' }, { id: 'deepseek-flash', name: 'DeepSeek' }]
const context = (key, path, content = '') => ({ key, path, content, dirty: true })
function panel(t, stream) {
  const props = reactive({ context: context('p1:app.py', 'app.py'), model, models: options,
    hasKey: true, maxCost: 2, sessions: new Map(), stream })
  const scope = effectScope()
  t.after(() => scope.stop())
  const state = scope.run(() => component('CodeChatPanel', false).setup(props, { emit() {}, expose() {} }))
  return { props, state, html: () => renderToString(createSSRApp(component('CodeChatPanel'), props)) }
}

test('sends the current editor buffer only when submitted, including blank files and the latest four turns', async t => {
  const calls = []
  const { props, state, html } = panel(t, async (body, { onDelta }) => {
    calls.push(body)
    onDelta('答 ' + body.question)
    return { type: 'done' }
  })
  for (let n = 1; n <= 6; n++) {
    state.question.value = '问' + n
    props.context.content = n === 1 ? '' : 'print(' + n + ')'
    assert.equal(calls.length, n - 1)
    await state.send()
  }
  assert.deepEqual(calls[0], { model, path: 'app.py', content: '', question: '问1', history: [], max_cost_cny: '2' })
  assert.equal(calls[5].content, 'print(6)')
  assert.deepEqual(calls[5].history.map(item => item.content), ['问2', '答 问2', '问3', '答 问3', '问4', '答 问4', '问5', '答 问5'])
  assert.deepEqual(calls[5].history.map(item => item.role), ['user', 'assistant', 'user', 'assistant', 'user', 'assistant', 'user', 'assistant'])
  const rendered = await html()
  for (const label of ['app.py', '未保存', '答 问1', '答 问6', '向 AI 提问', '收起 AI 对话']) assert.ok(rendered.includes(label))
})

test('pending replies stay in their original file and model and survive remounting', async t => {
  const calls = [], panelInstance = panel(t, (body, { onDelta }) => new Promise(resolve => calls.push({ body, onDelta, resolve })))
  const { props, state } = panelInstance
  const original = props.context
  state.question.value = '关于 app'
  const sending = state.send()
  await state.send()
  assert.equal(calls.length, 1)
  props.context = context('p2:app.py', 'app.py', 'value = 2')
  assert.equal(state.question.value, '')
  state.question.value = '另一个项目'
  props.model = 'deepseek-flash'
  assert.equal(state.question.value, '')
  calls[0].onDelta('只属于第一个项目')
  calls[0].resolve({ type: 'done' })
  await sending
  assert.doesNotMatch(await panelInstance.html(), /只属于第一个项目/)
  props.model = model
  assert.equal(state.question.value, '另一个项目')
  assert.equal(state.session.value.turns.length, 0)
  props.context = original
  assert.match(await panelInstance.html(), /只属于第一个项目/)
})

test('failed turns can retry against the current buffer; markdown escapes source and offers copy for code', async t => {
  let count = 0
  const { state, props, html } = panel(t, async (body, { onDelta }) => {
    if (++count === 1) throw new Error('服务暂时未响应')
    assert.equal(body.content, 'print(42)')
    assert.equal(body.question, '请举例')
    assert.deepEqual(body.history, [])
    onDelta('示例\n\n```py\nprint(42)\n```\n<img src=x> ![远程图](https://example.com/file)')
    return { type: 'done' }
  })
  state.question.value = '请举例'
  await state.send()
  assert.equal(state.latest.value.question, '请举例')
  assert.equal(state.latest.value.state, 'failed')
  assert.match(await html(), /role="alert"[^>]*>服务暂时未响应/)
  props.context.content = 'print(42)'
  await state.regenerate()
  assert.equal(state.session.value.turns.length, 1)
  assert.equal(state.question.value, '')
  const view = await html()
  assert.match(view, /<pre><code[^>]*>print\(42\)/)
  assert.match(view, /aria-label="复制代码"/)
  assert.match(view, /aria-label="重新生成"/)
  assert.doesNotMatch(view, /<img|role="alert"/)
})

test('IME confirmation and Shift+Enter keep editing; missing credentials and missing files disable sending', async t => {
  let calls = 0
  const { props, state, html } = panel(t, async (_body, { onDelta }) => { calls++; onDelta('ok'); return { type: 'done' } })
  state.question.value = '问题'
  const keepEditing = { preventDefault: () => assert.fail('native editor should handle this key') }
  state.onEnter({ ...keepEditing, shiftKey: true })
  state.onEnter({ ...keepEditing, isComposing: true })
  state.onEnter({ ...keepEditing, keyCode: 229 })
  assert.equal(calls, 0)
  props.hasKey = false
  assert.match(await html(), /设置密钥/)
  await state.send()
  props.hasKey = true
  props.context = null
  await state.send()
  assert.equal(calls, 0)
  props.context = context('p1:app.py', 'app.py')
  let prevented = false
  state.onEnter({ preventDefault() { prevented = true } })
  assert.equal(prevented, true)
  assert.equal(calls, 1)
})

test('heading collapse button emits without clearing a drafted question', async t => {
  const { state, props } = panel(t, () => assert.fail('collapse must not send a question'))
  state.question.value = '尚未发送'
  const events = []
  const compiled = component('CodeChatPanel', false, 'chat-controls', true)
  let collapseButton
  await renderToString(createSSRApp({
    setup() {
      const render = compiled.setup(props, { emit: event => events.push(event), expose() {} })
      return () => {
        const node = render({}, [])
        const header = node.children.find(child => child.type === 'header')
        collapseButton = header.children.find(child => child.props?.['aria-label'] === '收起 AI 对话')
        return node
      }
    },
  }))
  collapseButton.props.onClick()
  assert.deepEqual(events, ['collapse'])
  assert.equal(state.question.value, '尚未发送')
})

test('streams markdown before completion, stops immediately and ignores a late response after another send', async t => {
  const calls = []
  const { state, html } = panel(t, (body, handlers) => new Promise(resolve => calls.push({ body, ...handlers, resolve })))
  state.question.value = '解释函数'
  const sending = state.send()
  calls[0].onDelta('**第一段')
  calls[0].onDelta('**')
  const writing = await html()
  assert.match(writing, /<strong>第一段<\/strong>/)
  assert.match(writing, /aria-label="停止生成"/)
  state.question.value = '下一问'
  state.stop()
  assert.equal(calls[0].signal.aborted, true)
  assert.equal(state.latest.value.state, 'stopped')
  assert.equal(state.question.value, '下一问')
  const stopped = await html()
  assert.match(stopped, /已停止生成/)
  assert.match(stopped, /aria-label="复制回复"/)
  const next = state.send()
  assert.deepEqual(calls[1].body.history, [])
  calls[0].onDelta('迟来的文字')
  calls[0].resolve({ type: 'done' })
  await sending
  assert.equal(state.generating.value, true)
  assert.equal(state.session.value.turns[0].reply, '**第一段**')
  calls[1].onDelta('第二段')
  calls[1].resolve({ type: 'done' })
  await next
  assert.equal(state.latest.value.state, 'done')
})

test('interrupted streams keep partial text, and retry failures before any new text retain the previous answer', async t => {
  let count = 0
  const { state, html } = panel(t, async (_body, { onDelta }) => {
    if (++count === 1) onDelta('已经生成的文字')
    throw new Error('连接中断')
  })
  state.question.value = '测试'
  await state.send()
  await state.regenerate()
  assert.equal(state.latest.value.reply, '已经生成的文字')
  assert.equal(state.latest.value.state, 'failed')
  assert.match(await html(), /aria-label="重试"/)
})
