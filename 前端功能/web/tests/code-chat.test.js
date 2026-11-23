import test from 'node:test'
import assert from 'node:assert/strict'
import { createSSRApp, effectScope, reactive } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { component } from './load-component.js'

const model = 'gpt-6.2-sol'
const options = [{ id: model, name: 'GPT' }, { id: 'deepseek-flash', name: 'DeepSeek' }]
const context = (key, path, content = '') => ({ key, path, content, dirty: true })
function panel(t, post) {
  const props = reactive({ context: context('p1:app.py', 'app.py'), model, models: options,
    hasKey: true, maxCost: 2, sessions: new Map(), post })
  const scope = effectScope()
  t.after(() => scope.stop())
  const state = scope.run(() => component('CodeChatPanel', false).setup(props, { emit() {}, expose() {} }))
  return { props, state, html: () => renderToString(createSSRApp(component('CodeChatPanel'), props)) }
}

test('sends the current editor buffer only when submitted, including blank files and the latest four turns', async t => {
  const calls = []
  const { props, state, html } = panel(t, async (route, body) => {
    calls.push({ route, ...body })
    return { reply: '答 ' + body.question }
  })
  for (let n = 1; n <= 6; n++) {
    state.question.value = '问' + n
    props.context.content = n === 1 ? '' : 'print(' + n + ')'
    assert.equal(calls.length, n - 1)
    await state.send()
  }
  assert.deepEqual(calls[0], { route: '/chat', model, path: 'app.py', content: '', question: '问1', history: [], max_cost_cny: '2' })
  assert.equal(calls[5].content, 'print(6)')
  assert.deepEqual(calls[5].history.map(item => item.content), ['问2', '答 问2', '问3', '答 问3', '问4', '答 问4', '问5', '答 问5'])
  assert.deepEqual(calls[5].history.map(item => item.role), ['user', 'assistant', 'user', 'assistant', 'user', 'assistant', 'user', 'assistant'])
  const rendered = await html()
  for (const label of ['app.py', '未保存', '答 问1', '答 问6', '向 AI 提问', '收起 AI 对话']) assert.ok(rendered.includes(label))
})

test('pending replies stay in their original file and model and survive remounting', async t => {
  const calls = [], panelInstance = panel(t, (path, body) => new Promise(resolve => calls.push({ body, resolve })))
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
  calls[0].resolve({ reply: '只属于第一个项目' })
  await sending
  assert.doesNotMatch(await panelInstance.html(), /只属于第一个项目/)
  props.model = model
  assert.equal(state.question.value, '另一个项目')
  assert.equal(state.session.value.turns.length, 0)
  props.context = original
  assert.match(await panelInstance.html(), /只属于第一个项目/)
})

test('failures preserve the question for retry and markdown renders code without loading images or executing HTML', async t => {
  let count = 0
  const { state, html } = panel(t, async () => {
    if (++count === 1) throw new Error('服务暂时未响应')
    return { reply: '示例\n\n```py\nprint(42)\n```\n<img src=x> ![远程图](https://example.com/file)' }
  })
  state.question.value = '请举例'
  await state.send()
  assert.equal(state.question.value, '请举例')
  assert.equal(state.session.value.turns.length, 0)
  assert.match(await html(), /role="alert"[^>]*>服务暂时未响应/)
  await state.send()
  assert.equal(state.question.value, '')
  const view = await html()
  assert.match(view, /<pre><code[^>]*>print\(42\)/)
  assert.doesNotMatch(view, /<img|role="alert"/)
})

test('IME confirmation and Shift+Enter keep editing; missing credentials and missing files disable sending', async t => {
  let calls = 0
  const { props, state, html } = panel(t, async () => { calls++; return { reply: 'ok' } })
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
