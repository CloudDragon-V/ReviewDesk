/** Capture exactly the editor buffers that a generation request is based on. */
export function captureIntentContext(context = {}) {
  return {
    revision_id: String(context.revision_id || ''),
    active_path: String(context.active_path || ''),
    drafts: (context.drafts || []).map(draft => ({
      path: String(draft.path || ''), content: String(draft.content ?? ''),
      expected_sha256: draft.expected_sha256 ?? null,
      disk_sha256: draft.disk_sha256 ?? null,
    })).sort((a, b) => a.path.localeCompare(b.path)),
  }
}

/** This exact fingerprint stays local; it is not a security or disk-write check. */
export function intentFingerprint(context) {
  return JSON.stringify(captureIntentContext(context))
}

export function intentPreviewPayload(context, { model, maxCostUsd = '10', mode = 'ai' }) {
  const source = captureIntentContext(context)
  if (!source.revision_id) throw new Error('请先打开一个已导入的 Python 项目。')
  if (!['ai', 'demo', 'ollama'].includes(mode)) throw new Error('请选择有效的生成方式。')
  // A preview only scans locally. Preserve even incomplete input so the server
  // can return requirements together with its budget error; never raise the cap.
  return { ...source, model: String(model || ''), max_cost_usd: String(maxCostUsd), budget: 24000, mode }
}

export function intentCostError(maxCostUsd, mode = 'ai') {
  if (mode === 'demo' || mode === 'ollama') return ''
  const cost = Number(maxCostUsd)
  if (!Number.isFinite(cost) || cost <= 0) return '请填写大于 0 美元的费用上限。'
  return cost > 10 ? '单次费用上限最多为 10 美元，请调低后重试。' : ''
}

/** Parse unified patches as text. No model output is converted into HTML. */
export function intentDiffLines(diff = '') {
  const text = Array.isArray(diff) ? diff.join('') : String(diff)
  return text.split('\n').map((text, index) => ({
    key: index, text,
    kind: text.startsWith('+++') || text.startsWith('---') ? 'file'
      : text.startsWith('@@') ? 'range'
        : text.startsWith('+') ? 'added' : text.startsWith('-') ? 'removed' : 'context',
  }))
}

export function intentChangeName(kind) {
  return ({ added: '新增', removed: '删除', signature_changed: '签名变化', body_changed: '实现变化',
    modified: '修改', changed: '修改' })[kind] || kind || '修改'
}

/** Compare resolved call relationships, not incidental IDs or line positions. */
export function intentCallKey(call, program = {}) {
  const identity = id => {
    const symbol = (program.symbols || []).find(item => item.id === id)
    // Analyzer IDs may include a line number that shifts after inserting code.
    return symbol ? JSON.stringify([symbol.path, symbol.qualified_name || symbol.name, symbol.kind]) : id
  }
  return JSON.stringify([identity(call.source), identity(call.target)])
}

export function intentCallKeys(program = {}) {
  return new Set((program.calls || []).filter(call => call.resolved && call.target).map(call => intentCallKey(call, program)))
}

export function intentUsageText(usage, mode = 'ai') {
  if (mode === 'ollama') return usage?.actual === true
    ? `本机 Ollama · 输入 ${usage.prompt_tokens} / 输出 ${usage.completion_tokens} Token · 无云端费用`
    : '本机 Ollama · 未返回完整用量 · 无云端费用'
  if (mode === 'demo') return '本地固定演示 · 未调用模型服务'
  if (!usage || usage.actual === false) return 'API 实际用量未知，以服务商账单为准。'
  const input = usage.prompt_tokens ?? usage.input_tokens
  const output = usage.completion_tokens ?? usage.output_tokens
  const total = usage.total_tokens
  if (input == null && output == null && total == null) return 'API 实际用量未知，以服务商账单为准。'
  return `API 返回用量：${total != null ? `共 ${total} token` : `输入 ${input ?? '未知'} / 输出 ${output ?? '未知'} token`}`
}
