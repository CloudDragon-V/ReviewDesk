import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { parse, compileScript } from '@vue/compiler-sfc'
import * as Vue from 'vue'
import * as utils from '../src/utils.js'
import * as v3 from '../src/v3-utils.js'

// Exercise the real App handlers with only network and mount side effects replaced.
function workspace(respond = () => ({})) {
  const { descriptor } = parse(fs.readFileSync(new URL('../src/App.vue', import.meta.url), 'utf8'))
  let source = compileScript(descriptor, { id: 'gpt-workspace' }).content
  source = source.replace(/import\s*\{([^}]+)\}\s*from\s*['"]([^'"]+)['"]/g, (_, bindings, module) => {
    const target = { vue: 'Vue', './utils.js': 'utils', './v3-utils.js': 'v3' }[module]
    assert.ok(target, module)
    return `const {${bindings.replace(/\s+as\s+/g, ':')}} = ${target}`
  }).replace(/import (\w+) from ['"]\.\/components\/[^'"]+['"]/g, 'const $1 = {}').replace('export default', 'return')
  const calls = [], fetch = async (url, options) => {
    const request = { url, method: options.method || 'GET', body: options.body ? JSON.parse(options.body) : null }
    calls.push(request)
    return { ok: true, json: async () => respond(request) }
  }
  const component = new Function('Vue', 'utils', 'v3', 'fetch', source)({ ...Vue, onMounted() {}, onUnmounted() {} }, utils, v3, fetch)
  const scope = Vue.effectScope(), state = scope.run(() => component.setup({}, { expose() {} }))
  state.bootstrap.value = { has_key: true, keys: { deepseek: true, openai: true }, models: ['deepseek-flash', 'deepseek-v4-pro'], review_models: [
    { id: 'deepseek-flash', name: 'DeepSeek Flash', provider: 'deepseek' },
    { id: 'deepseek-v4-pro', name: 'DeepSeek Pro', provider: 'deepseek' },
    { id: 'gpt-6.2-sol', name: 'GPT-6.2 Sol', provider: 'openai' },
    { id: 'gpt-6.2-astra', name: 'GPT-6.2 Astra', provider: 'openai' },
    { id: 'gpt-6.1-sol', name: 'GPT-6.1 Sol', provider: 'openai' },
    { id: 'gpt-6-astra', name: 'GPT-6 Astra', provider: 'openai' },
  ] }
  state.revision.value = { revision_id: 'revision-1', sources: [] }
  return { state, calls, stop: () => scope.stop() }
}

test('GPT selection routes only review and retains independent provider models and caps', () => {
  const { state, stop } = workspace()
  try {
    state.reviewModel.value = 'deepseek-v4-pro'
    state.maxCost.value = '0.09'
    state.reviewProvider.value = 'openai'
    assert.equal(state.reviewModel.value, 'gpt-6.2-sol')
    assert.equal(state.reviewPayload(true).model, 'gpt-6.2-sol')
    assert.equal(state.reviewPayload(true).max_cost_cny, '5.00')
    assert.equal(state.manualPayload(true).model, 'deepseek-flash')
    assert.equal(state.manualPayload(true).max_cost_cny, '0.09')
    state.reviewModel.value = 'gpt-6.2-astra'
    state.reviewMaxCost.value = '1.50'
    state.reviewProvider.value = 'deepseek'
    assert.equal(state.reviewModel.value, 'deepseek-v4-pro')
    assert.equal(state.reviewMaxCost.value, '0.09')
    state.reviewProvider.value = 'openai'
    assert.equal(state.reviewModel.value, 'gpt-6.2-astra')
    assert.equal(state.reviewMaxCost.value, '1.50')
  } finally { stop() }
})

test('changing provider invalidates the confirmed preview and deduplicated request', () => {
  const { state, stop } = workspace()
  try {
    state.previewKind.value = 'review'
    state.preview.value = { preview_id: 'old' }
    state.previewPayload.value = state.reviewPayload(true)
    state.reviewRequest.value = { id: 'old-request' }
    state.reviewProvider.value = 'openai'
    assert.equal(state.preview.value, null)
    assert.equal(state.previewPayload.value, null)
    assert.equal(state.reviewRequest.value, null)
  } finally { stop() }
})

test('GPT missing key opens OpenAI settings without using the saved DeepSeek key', async () => {
  const { state, calls, stop } = workspace()
  try {
    state.bootstrap.value.keys.openai = false
    state.reviewProvider.value = 'openai'
    await state.previewReview()
    assert.equal(state.page.value, 'settings')
    assert.equal(state.keyProvider.value, 'openai')
    assert.match(state.notice.value, /GPT/)
    assert.equal(calls.length, 0)
  } finally { stop() }
})

test('key save, check and delete target only the selected provider', async () => {
  const { state, calls, stop } = workspace(request => request.url === '/api/settings/key' ? { has_key: true } : { message: '已连接 GPT' })
  try {
    state.keyProvider.value = 'openai'
    state.apiKey.value = 'test-placeholder-only'
    await state.saveKey()
    assert.deepEqual(calls[0].body, { key: 'test-placeholder-only', remember: true, provider: 'openai' })
    assert.equal(state.apiKey.value, '')
    assert.equal(state.bootstrap.value.keys.deepseek, true)
    await state.checkKey()
    assert.deepEqual(calls[1].body, { provider: 'openai' })
    await state.deleteKey()
    assert.equal(calls[2].url, '/api/settings/key?provider=openai')
    assert.equal(state.bootstrap.value.keys.openai, false)
    assert.equal(state.bootstrap.value.has_key, true)
    state.apiKey.value = 'another-placeholder'
    state.keyCheck.value = 'previous result'
    state.keyProvider.value = 'deepseek'
    assert.equal(state.apiKey.value, '')
    assert.equal(state.keyCheck.value, '')
  } finally { stop() }
})

test('targeted GPT review freezes selected model, cap and evidence; manual remains DeepSeek', async () => {
  const { state, calls, stop } = workspace(() => ({ preview_id: 'preview', provider: 'openai' }))
  try {
    state.reviewProvider.value = 'openai'
    state.query.value = '库存分配'
    state.searchResults.value = [{ id: 'unit-1' }]
    state.selectedUnits.value = ['unit-1']
    await state.useEvidence('review')
    assert.equal(calls[0].url, '/api/review/preview')
    assert.equal(calls[0].body.model, 'gpt-6.2-sol')
    assert.equal(calls[0].body.max_cost_cny, '5.00')
    assert.deepEqual(calls[0].body.evidence_selection.unit_ids, ['unit-1'])
    assert.equal(state.previewProviderName.value, 'GPT')
    await state.useEvidence('manual')
    assert.equal(calls[1].body.model, 'deepseek-flash')
    assert.equal(calls[1].body.max_cost_cny, '0.20')
    assert.equal(state.previewProviderName.value, 'DeepSeek')
  } finally { stop() }
})

test('saved preferences restore independent GPT choices and preserve manual settings', async () => {
  const { state, calls, stop } = workspace(() => ({ model: 'deepseek-v4-pro', review_model: 'gpt-6-astra', max_cost_cny: '0.11', openai_max_cost_cny: '2.20' }))
  try {
    await state.loadPreferences()
    assert.equal(state.model.value, 'deepseek-v4-pro')
    assert.equal(state.reviewModel.value, 'gpt-6-astra')
    assert.equal(state.reviewMaxCost.value, '2.20')
    assert.equal(state.maxCost.value, '0.11')
    await state.savePreferences()
    assert.equal(calls[1].body.review_model, 'gpt-6-astra')
    assert.equal(calls[1].body.openai_max_cost_cny, '2.20')
    assert.equal(calls[1].body.max_cost_cny, '0.11')
  } finally { stop() }
})

test('key file import fills a masked draft without sending or saving it', async () => {
  const { state, calls, stop } = workspace()
  try {
    const target = { value: 'local-file', files: [{ size: 22, text: async () => '\uFEFFtest-placeholder-only\n' }] }
    state.keyProvider.value = 'openai'
    await state.importKey({ target })
    assert.equal(state.apiKey.value, 'test-placeholder-only')
    assert.equal(target.value, '')
    assert.equal(calls.length, 0)
    assert.throws(() => utils.parseKeyFile('key=a\nkey=b'), /一行 API Key/)
  } finally { stop() }
})
