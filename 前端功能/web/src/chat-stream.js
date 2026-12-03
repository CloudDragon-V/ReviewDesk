/** Consume ReviewDesk's newline-delimited events as the provider produces them. */
export async function streamEditorChat(token, payload, { signal, onDelta }) {
  const response = await fetch('/api/chat/stream', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/x-ndjson',
      'X-ReviewDesk-Token': token,
    },
    body: JSON.stringify(payload),
    signal,
  })
  if (!response.ok) {
    const error = await response.json().catch(() => null)
    throw new Error(typeof error?.detail === 'string' ? error.detail : `对话请求失败（HTTP ${response.status}）。`)
  }
  if (!response.body) throw new Error('服务未返回对话内容。')

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let pending = ''
  try {
    while (true) {
      const { done, value } = await reader.read()
      pending += decoder.decode(value, { stream: !done })
      const lines = pending.split('\n')
      pending = done ? '' : lines.pop()
      for (const line of lines) {
        if (!line.trim()) continue
        let event
        try { event = JSON.parse(line) } catch { throw new Error('对话数据格式有误。') }
        if (event?.type === 'done') return event
        if (event?.type === 'error') throw new Error(event.message || '生成回复时出错。')
        if (event?.type !== 'delta' || typeof event.text !== 'string') throw new Error('对话数据格式有误。')
        onDelta(event.text)
      }
      if (done) throw new Error('连接已中断，回复未接收完整。')
    }
  } finally {
    reader.cancel().catch(() => {})
    reader.releaseLock()
  }
}
