import { Annotation, Compartment, EditorState } from '@codemirror/state'
import { basicSetup } from 'codemirror'
import { python, pythonLanguage } from '@codemirror/lang-python'
import { completeFromList, ifNotIn } from '@codemirror/autocomplete'
import { indentUnit } from '@codemirror/language'
import { isolateHistory } from '@codemirror/commands'
import { search } from '@codemirror/search'

export const externalDocumentChange = Annotation.define()
export const editorRuntime = new Compartment()

export const pythonKeywordCompletion = ifNotIn(['String', 'FormatString', 'Comment', 'PropertyName'], completeFromList(
  'False None True and as assert async await break case class continue def del elif else except finally for from global if import in is lambda match nonlocal not or pass raise return try type while with yield'
    .split(' ').map(label => ({ label, type: 'keyword' })),
))

const editorPhrases = {
  Find: '查找', Replace: '替换', next: '下一个', previous: '上一个', all: '全选',
  'match case': '区分大小写', regexp: '正则', 'by word': '全词',
  replace: '替换', 'replace all': '全部替换', close: '关闭',
  'Go to line': '跳转到行', go: '跳转', 'Fold line': '折叠代码', 'Unfold line': '展开代码',
  'current match': '当前匹配', 'on line': '所在行',
  'replaced $ matches': '已替换 $ 处匹配', 'replaced match on line $': '已替换第 $ 行的匹配',
}

/** Shared Python editor setup, also usable by state-only tests. */
export function createEditorState(content = '', extensions = []) {
  return EditorState.create({
    doc: content,
    extensions: [basicSetup, python(), pythonLanguage.data.of({ autocomplete: pythonKeywordCompletion }), indentUnit.of('    '), EditorState.tabSize.of(4),
      EditorState.phrases.of(editorPhrases), search({ top: true }), editorRuntime.of(extensions)],
  })
}

/** Apply parent updates as one undoable edit; an echoed v-model value is a no-op. */
export function editorDocumentUpdate(state, content) {
  const previous = state.doc.toString()
  if (previous === content) return null
  let start = 0, oldEnd = previous.length, newEnd = content.length
  while (start < oldEnd && start < newEnd && previous[start] === content[start]) start++
  while (oldEnd > start && newEnd > start && previous[oldEnd - 1] === content[newEnd - 1]) {
    oldEnd--
    newEnd--
  }
  return state.update({
    changes: { from: start, to: oldEnd, insert: content.slice(start, newEnd) },
    annotations: [externalDocumentChange.of(true), isolateHistory.of('full')],
  })
}

/** Keep the complete editor state, including each file's history and selection. */
export class EditorDocuments {
  constructor(createState = createEditorState, limit = 64) {
    this.createState = createState
    this.limit = limit
    this.documents = new Map()
  }

  remember(key, state, scroll = null) {
    this.documents.delete(key)
    this.documents.set(key, { state, scroll })
    if (this.documents.size > this.limit) this.documents.delete(this.documents.keys().next().value)
  }

  open(key, content) {
    const previous = this.documents.get(key)
    if (!previous) return { state: this.createState(content), scroll: null }
    const update = editorDocumentUpdate(previous.state, content)
    return update ? { state: update.state, scroll: previous.scroll?.map(update.changes) } : previous
  }
}

// Survives switching workspace pages. Source text is kept only in this app session.
export const editorDocuments = new EditorDocuments()
