// Keep generated comments compatible with intent_precompile.scan_requirements.
export function formatIntentBlock(description, reference = '') {
  const request = String(description ?? '').replace(/\r\n?/g, '\n').trim()
  if (!request) return ''
  const text = reference ? `继续修改已应用需求「${reference}」。\n${request}` : request
  if (Array.from(text).length > 8000) throw new Error('每条需求最多 8000 个字符，请拆分描述。')
  if (/[\u0000-\u0008\u000b-\u001f\u007f\u0085\u2028\u2029]/.test(text)) {
    throw new Error('请移除不可见的控制字符或特殊换行符。')
  }
  if (!text.includes('\n')) return `## ${text} ##`
  return ['##', ...text.split('\n').map(line => line ? '# ' + line : '#'), '##'].join('\n')
}

// Process output is arbitrary, potentially sensitive text. Only carry over a
// known Python error category, never a message, traceback, path or input.
const errorKinds = new Set([
  'AssertionError', 'AttributeError', 'EOFError', 'FileNotFoundError', 'ImportError',
  'IndentationError', 'IndexError', 'KeyError', 'MemoryError', 'ModuleNotFoundError',
  'NameError', 'OSError', 'OverflowError', 'PermissionError', 'RecursionError',
  'RuntimeError', 'SyntaxError', 'TimeoutError', 'TypeError', 'UnboundLocalError',
  'UnicodeDecodeError', 'UnicodeEncodeError', 'ValueError', 'ZeroDivisionError',
])

const troubleshooting = [
  [['ImportError', 'ModuleNotFoundError'], '模块或依赖', '核对模块名和导入路径。使用第三方库时请选择已安装依赖的解释器。'],
  [['FileNotFoundError', 'PermissionError', 'OSError'], '文件与权限', '核对运行目录、资源路径和文件权限。工作台副本只包含导入的 Python 文件。'],
  [['EOFError'], '标准输入不足', '检查程序读取的行数，并在运行设置中补充标准输入。'],
  [['TypeError', 'ValueError', 'OverflowError'], '类型或输入值', '检查参数数量、数据类型、转换格式及允许的取值范围。'],
  [['IndexError', 'KeyError'], '集合访问', '核对下标和键是否存在，并处理空集合与边界位置。'],
  [['NameError', 'AttributeError', 'UnboundLocalError'], '名称或属性', '核对拼写、对象类型和变量作用域，检查所有分支是否完成初始化。'],
  [['SyntaxError', 'IndentationError'], '语法或缩进', '检查报错行和上一行的缩进、括号、引号及 Python 版本。'],
  [['ZeroDivisionError'], '除数为零', '检查空输入和分母为零的分支，明确应当返回的值。'],
  [['RecursionError', 'TimeoutError'], '递归或超时', '检查递归终止条件、无限循环和等待输入的操作。'],
  [['UnicodeDecodeError', 'UnicodeEncodeError'], '字符编码', '检查输入、文件读写和输出使用的字符编码是否一致。'],
  [['AssertionError'], '断言失败', '对照断言条件，检查输入、预期结果和中间变量。'],
]

export function diagnoseRun(run, paths = []) {
  if (run?.status === 'timed_out') return { category: '运行超时', hint: '检查循环终止条件、等待输入和耗时操作。' }
  if (run?.status !== 'failed') return null
  const stderr = String(run.stderr || '').trimEnd()
  const last = stderr.split('\n').at(-1).match(/^([A-Za-z]+Error)(?:\s*:|$)/)?.[1]
  const name = errorKinds.has(last) ? last : ''
  const [, category, hint] = troubleshooting.find(([names]) => names.includes(name)) ||
    [[], '运行异常', '检查错误输出末尾的异常类型及最近的项目调用位置。']
  // Tracebacks may include dependencies, fabricated paths, or local usernames.
  // Only navigate to an exact project-relative match; never read a new path.
  const root = String(run.cwd || '').replaceAll('\\', '/').replace(/\/$/, '') + '/'
  let location
  for (const frame of stderr.matchAll(/^\s*File "([^"\r\n]+)", line (\d{1,8})\b/gm)) {
    let path = frame[1].replaceAll('\\', '/').replace(/^\.\//, '')
    if (run.cwd && path.startsWith(root)) path = path.slice(root.length)
    if (paths.includes(path) && Number(frame[2]) > 0) location = { path, line: Number(frame[2]) }
  }
  return { name, category, hint, location }
}

export function repairIntent(run) {
  if (run?.status === 'timed_out') return '程序运行超时。请检查是否存在无限循环、等待输入或耗时过长的操作，修复后保留原有功能。'
  if (run?.status !== 'failed') return ''
  const { name, hint } = diagnoseRun(run)
  const cause = name ? `，错误类型为 ${name}` : ''
  return `程序运行失败${cause}。${hint}请定位原因并修复，保留原有功能。`
}
