"""Short default reading reports and bounded, source-linked detailed volumes."""

from copy import deepcopy

from .manual import build_manual, source_reference, _text, _code
from .context import source_lines


def select_scope(revision: dict, path: str = "", symbol_id: str = "") -> dict:
    """Select known source coordinates without changing original line numbers."""
    result = deepcopy(revision)
    program = result["program"]
    symbols = program.get("symbols", [])
    selected = next((s for s in symbols if s["id"] == symbol_id), None) if symbol_id else None
    if symbol_id and selected is None:
        raise ValueError("所选函数不属于这个代码版本，请重新选择。")
    if selected:
        if path and selected["path"] != path:
            raise ValueError("所选函数与文件不一致。")
        path = selected["path"]
    if path and not any(s["path"] == path for s in result["sources"]):
        raise ValueError("所选文件不属于这个代码版本。")
    if not path:
        return result
    result["sources"] = [s for s in result["sources"] if s["path"] == path]
    program["files"] = [f for f in program["files"] if f["path"] == path]
    if selected:
        start, end = selected["start_line"], selected["end_line"]
        symbols = [s for s in symbols if s["path"] == path
                   and start <= s["start_line"] <= s["end_line"] <= end]
        # Blank unrelated lines only in the model input. Stored snapshots stay intact.
        for source in result["sources"]:
            lines = source_lines(source["content"])
            source["content"] = "\n".join(line if start <= i <= end else ""
                                          for i, line in enumerate(lines, 1)) + "\n"
        program["entry_points"] = [e for e in program.get("entry_points", [])
                                   if e["path"] == path and start <= e["line"] <= end]
        result["findings"] = [f for f in result.get("findings", []) if f["path"] == path
                              and f["start_line"] <= end and f["end_line"] >= start]
    else:
        symbols = [s for s in symbols if s["path"] == path]
        program["entry_points"] = [e for e in program.get("entry_points", []) if e["path"] == path]
        result["findings"] = [f for f in result.get("findings", []) if f["path"] == path]
    program["symbols"] = symbols
    identifiers = {s["id"] for s in symbols}
    program["calls"] = [c for c in program.get("calls", []) if c["source"] in identifiers]
    return result


def build_summary(revision: dict) -> str:
    """Lead with issues and a short reading route instead of restating every AST event."""
    program = revision["program"]
    files, symbols = program.get("files", []), program.get("symbols", [])
    findings, calls = revision.get("findings", []), program.get("calls", [])
    rows = [f"# {_text(revision['project_name'])}：代码阅读概览", "",
            f"当前范围：{len(files)} 个文件、{len(symbols)} 个结构节点、{len(findings)} 项本地检查发现。",
            "生成方式：Python 源码结构分析。", "",
            "## 优先处理的问题", ""]
    order = {value: i for i, value in enumerate(("critical", "high", "medium", "low", "info"))}
    ranked = sorted(findings, key=lambda f: order.get(f.get("severity"), 9))
    for finding in ranked[:20]:
        rows += [f"- **{_text(finding['title'])}**（{_text(finding['severity'])}） "
                 + source_reference(finding['path'], finding['start_line'], finding['end_line']),
                 "  建议：" + _text(finding.get('recommendation', '')[:800])]
    if not findings:
        rows.append("本次本地检查未发现问题。")
    elif len(findings) > 20:
        rows.append(f"这里只列优先级最高的 20 项；其余 {len(findings)-20} 项请在审查页筛选。")
    rows += ["", "## 从哪里开始", ""]
    entries = program.get("entry_points", [])
    for entry in entries[:12]:
        rows.append("- " + _text(entry.get('description', '')[:250]) + " "
                    + source_reference(entry['path'], entry['line']))
    if not entries:
        rows.append("没有标准主入口；库或框架项目可从公开函数和启动配置开始阅读。")
    rows += ["", "## 文件分工", ""]
    for file in files[:12]:
        link = source_reference(file['path'], 1) if file.get('line_count', 0) else "（空文件）"
        rows.append(f"- {_code(file['path'])}：{_text(file.get('purpose', '')[:280])} {link}")
        if file.get("parse_error"):
            rows.append("  解析未完成：" + _text(file['parse_error'].get('message', '')))
    if len(files) > 12:
        rows.append(f"概览展示前 12 个文件，另外 {len(files)-12} 个可在文件列表或按文件说明中查看。")
    rows += ["", "## 关键定义", ""]
    definitions = [s for s in symbols if s['kind'] != 'module']
    for symbol in definitions[:12]:
        rows.append("- " + _code(symbol.get('qualified_name', symbol['name'])) + "："
                    + _text(symbol.get('purpose', '')[:200]) + " "
                    + source_reference(symbol['path'], symbol['start_line'], symbol['end_line']))
    if len(definitions) > 12:
        rows.append(f"这里只列前 12 个定义；其余 {len(definitions)-12} 个请用模块与函数搜索，或选择范围生成详细说明。")
    resolved = sum(bool(c.get('resolved')) for c in calls)
    rows += ["", "## 调用关系与下一步", "",
             f"已关联 {resolved} 处项目内调用，另有 {len(calls)-resolved} 处待定位调用。",
             "修改代码后重新扫描，即可生成新版本说明。",
             "需要参数、返回值与变量逐项解释时，选择一个文件或函数，再生成详细说明。"]
    rows += ["- " + _text(item) for item in program.get('limitations', [])[:15]]
    return "\n".join(rows)


def build_scoped_document(revision: dict, detail: str = "summary") -> tuple[str, list[dict]]:
    """Return a short main document and, only when needed, complete detailed volumes."""
    if detail == "summary":
        return build_summary(revision), []
    if detail != "detailed":
        raise ValueError("说明程度只支持 summary 或 detailed。")
    program = revision['program']
    # Avoid building an entire large report only to reject it afterwards.
    if len(program.get('symbols', [])) <= 100 and len(revision['sources']) <= 10:
        text = build_manual(program, revision.get('findings', []), revision['project_name'])
        if len(text) <= 1_500_000:
            return text, []
    parts, total = [], 0
    for source in revision['sources']:
        scope = select_scope(revision, source['path'])
        text = build_manual(scope['program'], scope.get('findings', []), revision['project_name'])
        total += len(text)
        if total > 20_000_000:
            raise ValueError("详细说明总量超过 2000 万字符，请选择文件或函数范围；尚未调用模型。")
        number = 0
        while text:
            number += 1
            boundary = min(len(text), 500_000)
            if boundary < len(text):
                boundary = max(text.rfind('\n', 0, boundary), 1)
            section, text = text[:boundary], text[boundary:]
            parts.append({'title': f"{source['path']} · 第 {number} 卷", 'markdown': section})
    main = build_summary(revision)
    main += "\n\n## 完整详细说明已分卷\n\n为便于打开和保存，详细内容按文件分卷，未截断。请下载完整 ZIP，或单独下载各卷。\n\n"
    main += "\n".join(f"- {_text(p['title'])}" for p in parts)
    return main, parts
