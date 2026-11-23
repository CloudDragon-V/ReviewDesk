"""Conservative v5 resource and efficiency candidates; never run target code."""

import ast

from .context import redact_secrets, source_lines
from .models import Finding, SourceFile
from .quality_dimensions import annotate_static_finding


def _nodes(node: ast.AST):
    """Walk this lexical scope without attributing nested function work to it."""
    yield node
    for child in ast.iter_child_nodes(node):
        if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            yield from _nodes(child)


class _QualityRules(ast.NodeVisitor):
    def __init__(self, source: SourceFile):
        self.source = source
        self.lines = source_lines(redact_secrets(source.content))
        self.findings: list[Finding] = []
        self.bindings: dict[str, str] = {}
        self.modules: dict[str, str] = {}
        self.shadowed: set[str] = set()
        self.loops: list[ast.For | ast.AsyncFor | ast.While] = []
        self.function: ast.AST | None = None
        self.seen: set[tuple[str, int]] = set()

    def emit(self, node: ast.AST, rule: str, title: str, condition: str,
             recommendation: str, assumptions: list[str] | None = None) -> None:
        identity = rule, node.lineno
        if identity in self.seen or len(self.findings) >= 200:
            return
        self.seen.add(identity)
        end = min(getattr(node, "end_lineno", node.lineno), node.lineno + 2)
        finding = Finding(self.source.path, node.lineno, end,
                          "correctness" if rule == "QV5_B04" else "optimization",
                          "medium" if rule == "QV5_B04" else "low", title,
                          "\n".join(self.lines[node.lineno - 1:end])[:600], recommendation,
                          rule_id=rule, confidence=0.7, condition=condition,
                          verification_status="inconclusive", assumptions=assumptions or [])
        if self.loops:
            loop = self.loops[-1]
            finding.evidence_locations = [{"path": self.source.path, "start_line": loop.lineno,
                                          "end_line": loop.lineno, "role": "trigger",
                                          "evidence": self.lines[loop.lineno - 1][:600]}]
        self.findings.append(annotate_static_finding(finding))

    def kind(self, node: ast.AST) -> str:
        if isinstance(node, ast.Name):
            return self.bindings.get(node.id, "")
        if isinstance(node, (ast.List, ast.ListComp)):
            return "list"
        if isinstance(node, ast.Tuple):
            return "tuple"
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id not in self.shadowed:
                if node.func.id == "open":
                    return "file"
                if node.func.id in {"list", "tuple", "set"}:
                    return node.func.id
            if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                owner = node.func.value.id
                if self.modules.get(owner) == "sqlite3" and node.func.attr == "connect":
                    return "connection"
                if self.bindings.get(owner) == "connection" and node.func.attr == "cursor":
                    return "cursor"
        return ""

    def visit_Module(self, node: ast.Module) -> None:
        self.shadowed = {n.id for n in _nodes(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
        self.shadowed.update(n.name for n in node.body if isinstance(n, (ast.FunctionDef, ast.ClassDef)))
        for statement in node.body:
            self.visit(statement)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            name = alias.asname or alias.name
            if alias.name in {"requests", "sqlite3"} and name not in self.shadowed:
                self.modules[name] = alias.name
            elif alias.name not in {"requests", "sqlite3"}:
                self.shadowed.add(name.split(".")[0])

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        for alias in node.names:
            name = alias.asname or alias.name
            self.shadowed.add(name)
            self.bindings.pop(name, None)
            self.modules.pop(name, None)

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        saved = self.bindings, self.shadowed, self.loops, self.function, self.modules
        # Outer mutable bindings cannot be assumed stable inside arbitrary calls.
        self.bindings, self.loops, self.function = {}, [], node
        self.modules = dict(self.modules)
        arguments = (node.args.posonlyargs + node.args.args + node.args.kwonlyargs
                     + [arg for arg in (node.args.vararg, node.args.kwarg) if arg is not None])
        self.shadowed = self.shadowed | {arg.arg for arg in arguments} | {
            n.id for n in _nodes(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
        self.modules = {key: value for key, value in self.modules.items() if key not in self.shadowed}
        for statement in node.body:
            self.visit(statement)
        self.bindings, self.shadowed, self.loops, self.function, self.modules = saved

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for statement in node.body:
            if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.visit(statement)

    def visit_Assign(self, node: ast.Assign) -> None:
        self.visit(node.value)
        kind = self.kind(node.value)
        for target in node.targets:
            if isinstance(target, ast.Name):
                if kind:
                    self.bindings[target.id] = kind
                else:
                    self.bindings.pop(target.id, None)
                self.modules.pop(target.id, None)
                if kind == "file" and isinstance(node.value, ast.Call):
                    self._resource(node, target.id)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is not None:
            self.visit_Assign(ast.Assign(targets=[node.target], value=node.value,
                                        lineno=node.lineno, end_lineno=node.end_lineno))

    def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
        self.visit(node.value)
        if isinstance(node.target, ast.Name):
            self.bindings.pop(node.target.id, None)
            self.modules.pop(node.target.id, None)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        self.generic_visit(node)
        if isinstance(node.target, ast.Name):
            self.bindings.pop(node.target.id, None)

    def visit_Delete(self, node: ast.Delete) -> None:
        for target in node.targets:
            if isinstance(target, ast.Name):
                self.bindings.pop(target.id, None)
                self.modules.pop(target.id, None)

    def _resource(self, node: ast.Assign, name: str) -> None:
        if self.function is None:
            return  # A module-level handle may deliberately have process lifetime.
        nodes = list(_nodes(self.function))
        for item in nodes:
            if isinstance(item, (ast.Return, ast.Yield)) and isinstance(item.value, ast.Name) and item.value.id == name:
                return  # Ownership has visibly left this function.
            if isinstance(item, ast.Call) and any(isinstance(arg, ast.Name) and arg.id == name for arg in item.args):
                return  # Unknown callee ownership is not a demonstrated leak.
            if isinstance(item, ast.Try):
                for final in item.finalbody:
                    if any(isinstance(x, ast.Call) and isinstance(x.func, ast.Attribute)
                           and isinstance(x.func.value, ast.Name) and x.func.value.id == name
                           and x.func.attr == "close" for x in _nodes(final)):
                        return
            if isinstance(item, (ast.With, ast.AsyncWith)) and any(
                    isinstance(x.context_expr, ast.Name) and x.context_expr.id == name for x in item.items):
                return
        self.emit(node, "QV5_B04", "文件句柄缺少可见的异常清理保障",
                  "open成功后、正常close之前的操作抛出异常，且本函数拥有该句柄时。",
                  "使用with或覆盖异常路径的finally关闭文件；由调用者接管时，在接口中写明关闭责任。",
                  ["文件句柄由当前函数负责关闭，未发现已知所有权转移。"])

    def visit_With(self, node: ast.With | ast.AsyncWith) -> None:
        for item in node.items:
            self.visit(item.context_expr)
            if isinstance(item.optional_vars, ast.Name):
                kind = self.kind(item.context_expr)
                if kind:
                    self.bindings[item.optional_vars.id] = kind
        for statement in node.body:
            self.visit(statement)
        for item in node.items:
            if isinstance(item.optional_vars, ast.Name):
                self.bindings.pop(item.optional_vars.id, None)

    visit_AsyncWith = visit_With

    def visit_For(self, node: ast.For) -> None:
        self.visit(node.iter)
        saved = dict(self.bindings)
        for item in ast.walk(node.target):
            if isinstance(item, ast.Name):
                self.bindings.pop(item.id, None)
        self.loops.append(node)
        for statement in node.body:
            self.visit(statement)
        self.loops.pop()
        # Loop assignments may execute zero times; discard those inferred types.
        assigned = {item.id for item in _nodes(node) if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Store)}
        self.bindings = {key: value for key, value in saved.items() if key not in assigned}
        for statement in node.orelse:
            self.visit(statement)

    visit_AsyncFor = visit_For

    def visit_While(self, node: ast.While) -> None:
        self.visit(node.test)
        saved = dict(self.bindings)
        self.loops.append(node)
        for statement in node.body:
            self.visit(statement)
        self.loops.pop()
        assigned = {item.id for item in _nodes(node) if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Store)}
        self.bindings = {key: value for key, value in saved.items() if key not in assigned}
        for statement in node.orelse:
            self.visit(statement)

    def visit_Try(self, node: ast.Try | ast.TryStar) -> None:
        saved = dict(self.bindings)
        for statement in node.body:
            self.visit(statement)
        for statement in node.orelse:
            self.visit(statement)
        for handler in node.handlers:
            self.bindings = dict(saved)
            for statement in handler.body:
                self.visit(statement)
        assigned = {item.id for item in _nodes(node) if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Store)}
        self.bindings = {key: value for key, value in saved.items() if key not in assigned}
        for statement in node.finalbody:
            self.visit(statement)

    visit_TryStar = visit_Try

    def visit_If(self, node: ast.If) -> None:
        self.visit(node.test)
        saved = dict(self.bindings)
        for statement in node.body:
            self.visit(statement)
        self.bindings = dict(saved)
        for statement in node.orelse:
            self.visit(statement)
        assigned = {n.id for n in _nodes(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
        self.bindings = {key: value for key, value in saved.items() if key not in assigned}

    def visit_Compare(self, node: ast.Compare) -> None:
        if self.loops:
            for operator, value in zip(node.ops, node.comparators):
                if isinstance(operator, (ast.In, ast.NotIn)) and self.kind(value) == "list":
                    self.emit(node, "QV5_E01", "循环中重复线性成员查找",
                              "循环执行n次、目标列表长度m且经常扫描较多元素时，最坏可能进行n×m次比较。",
                              "对较大的查找列表考虑使用set，并核对元素可哈希性、顺序、重复值及容器更新。小列表可保留list。")
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        if self.loops:
            if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                owner, method = node.func.value.id, node.func.attr
                module, kind = self.modules.get(owner), self.bindings.get(owner)
                known_io = ((module == "requests" and method in {"get", "post", "put", "delete", "request"})
                            or (kind in {"connection", "cursor"} and method in {"execute", "executemany"})
                            or (kind == "file" and method in {"read", "write", "readline", "readlines"}))
                if known_io:
                    self.emit(node, "QV5_E02", "循环中的重复外部或文件访问候选",
                              "循环执行n次且每次到达调用点时，会产生对应调用；真实I/O次数取决于驱动、缓冲及事务。",
                              "记录请求或查询次数，考虑批处理或缓存；保持事务边界、写入顺序和实时性要求。")
            self._invariant(node)
        if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
            if (self.bindings.get(node.func.value.id) == "file" and node.func.attr in {"read", "readlines"}
                    and not node.args and not node.keywords):
                self.emit(node, "QV5_E04", "文件内容整量载入内存",
                          "输入文件可能很大且下游允许逐块或逐行处理时，整量读取可能增加峰值内存。",
                          "大文件可按块或按行处理，并保持编码、异常处理和文件关闭逻辑；小文件或需要随机访问、多次遍历时保留完整读取。")
        if (isinstance(node.func, ast.Name) and node.func.id == "list" and "list" not in self.shadowed
                and len(node.args) == 1 and not node.keywords and isinstance(node.args[0], ast.Call)
                and isinstance(node.args[0].func, ast.Name) and node.args[0].func.id == "list"):
            self.emit(node, "QV5_E04", "嵌套list造成额外完整物化",
                      "两个list均为内置函数且输入规模较大时，外层构造会额外复制一次列表引用。",
                      "不需要独立副本时移除外层list，并比较修改前后的结果和峰值内存。")
        self.generic_visit(node)

    def _invariant(self, node: ast.Call) -> None:
        safe = {"sorted", "sum", "min", "max", "len", "range"}
        if (not isinstance(node.func, ast.Name) or node.func.id not in safe - {"len", "range"}
                or node.func.id in self.shadowed or len(node.args) != 1 or node.keywords):
            return
        argument = node.args[0]
        if not isinstance(argument, ast.Name) or self.kind(argument) not in {"list", "tuple"}:
            return
        loop_nodes = list(_nodes(self.loops[-1]))
        if any(isinstance(x, ast.Name) and x.id == argument.id and isinstance(x.ctx, (ast.Store, ast.Del)) for x in loop_nodes):
            return
        # Unknown calls, indexing writes, yielding and alias mutation invalidate
        # local purity; do not recommend moving work merely by expression text.
        if any((isinstance(x, ast.Call) and (not isinstance(x.func, ast.Name) or x.func.id not in safe
                                           or x.func.id in self.shadowed))
               or isinstance(x, (ast.Yield, ast.YieldFrom, ast.Await))
               or isinstance(x, (ast.Subscript, ast.Attribute)) and isinstance(x.ctx, (ast.Store, ast.Del))
               for x in loop_nodes):
            return
        self.emit(node, "QV5_E03", "循环中重复处理未见变化的容器",
                  "循环重复执行且该容器及元素在期间不变、运算无自定义副作用时。",
                  "核对元素运算/比较、别名和异常时机，再考虑仅计算一次；外提可能改变空循环行为。"
                  "当前为局部静态候选，不移动代码，也不承诺收益。",
                  ["容器元素没有自定义比较/算术副作用，外部别名未并发修改。"])


def quality_findings(source: SourceFile, tree: ast.Module) -> list[Finding]:
    """Analyze already parsed Python, returning at most 200 local candidates."""
    visitor = _QualityRules(source)
    visitor.visit(tree)
    return visitor.findings
