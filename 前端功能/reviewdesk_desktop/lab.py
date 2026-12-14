"""Project analysis in native Qt widgets. Opening this window never executes user code."""

import json
import math
from collections import defaultdict

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QCheckBox,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QSplitter,
    QVBoxLayout,
    QWidget,
)
from reviewdesk.generation_metrics import evaluation
from reviewdesk.ollama_client import list_models
from reviewdesk.project_insights import architecture, start_profile
from reviewdesk.semantic_search import start_search

from .generation_widgets import button, label, reader
from .insight_widgets import InsightsDialog, Table, choices, row


def grouped_graph(data: dict, query: str = '', expanded: bool = False) -> tuple[dict, dict]:
    """Keep file directions when collapsing dependencies between directories."""
    groups = defaultdict(list)
    owners = {}
    for node in data['nodes']:
        if query and query.casefold() not in (node['path'] + ' ' + node['group']).casefold():
            continue
        key = node['path'] if expanded or query else node['group']
        groups[key].append(node)
        owners[node['path']] = key
    if not query and not expanded and len(groups) == 1:
        return grouped_graph(data, expanded=True)
    links = defaultdict(lambda: [0, 0])
    for edge in data['edges']:
        source, target = owners.get(edge['source']), owners.get(edge['target'])
        if source and target and source != target:
            item = links[source, target]
            item[0] += edge['calls']
            item[1] += edge['imports']
    return dict(groups), dict(links)


def _route(a: QPointF, b: QPointF, cell: tuple[float, float], box: tuple[float, float],
           reciprocal: bool) -> tuple[QPolygonF, QPointF]:
    """Route long links through the gutters, so a third card never masks their endpoints."""
    w, h = cell
    width, height = box
    dx, dy = b.x() - a.x(), b.y() - a.y()
    wide, tall = abs(dx) > 1.5 * w, abs(dy) > 1.5 * h
    if wide and tall:
        x, y = a.x() + dx / 4, b.y() - dy / 4
        exit_x = a.x() + math.copysign(width / 2, dx)
        unit = QPointF(0, math.copysign(1, dy))
        points = [QPointF(exit_x, a.y()), QPointF(x, a.y()), QPointF(x, y), QPointF(b.x(), y),
                  b - unit * (height / 2 + 2)]
    elif wide or tall:
        normal = QPointF(0, 1) if wide else QPointF(1, 0)
        depth, gap = (height, h) if wide else (width, w)
        distance = dy if wide else dx
        direction = math.copysign(1, dx if wide else dy)
        offset = (distance / 2 + (3 * direction if reciprocal else 0)
                  if distance else -direction * (gap + depth) / 4)
        turn = normal * math.copysign(1, offset)
        unit = turn if distance else -turn
        points = [a + turn * (depth / 2), a + normal * offset, b + normal * (offset - distance),
                  b - unit * (depth / 2 + 2)]
    else:
        unit = (b - a) / math.hypot(dx, dy)
        offset = QPointF(-unit.y(), unit.x()) * (5 if reciprocal else 0)
        distance = min(width / 2 / max(.001, abs(unit.x())), height / 2 / max(.001, abs(unit.y())))
        points = [a + offset + unit * distance, b + offset - unit * (distance + 2)]
    return QPolygonF(points), unit


class ModuleMap(QWidget):
    """Draw a bounded page of selectable nodes without an embedded web engine."""

    picked = Signal(str)
    page_size = 9

    def __init__(self):
        super().__init__()
        self.setObjectName('architectureGraph')
        self.setMinimumSize(330, 240)
        self.setAccessibleName('目录与文件依赖关系')
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self._grid = QPolygonF()
        self._hover = ''
        self.nodes, self.edges, self.boxes, self.active = {}, {}, {}, ''

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._grid = QPolygonF([QPointF(x, y) for y in range(10, self.height(), 20)
                                for x in range(10, self.width(), 20)])

    def display(self, nodes, edges):
        self._hover = ''
        self.nodes = nodes
        self.edges = {pair: weights for pair, weights in edges.items() if all(n in nodes for n in pair)}
        self.boxes = {}
        self.choose(next(iter(nodes), ''))

    def choose(self, name):
        self.active = name
        self.update()
        self.picked.emit(name)

    def mousePressEvent(self, event):
        for key, box in self.boxes.items():
            if box.contains(event.position()):
                self.choose(key)
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        item = next((key for key, rect in self.boxes.items() if rect.contains(event.position())), '')
        if item != self._hover:
            self._hover = item
            self.setCursor(Qt.CursorShape.PointingHandCursor if item else Qt.CursorShape.ArrowCursor)
            self.update()

    def leaveEvent(self, event):
        self._hover = ''
        self.unsetCursor()
        self.update()
        super().leaveEvent(event)

    def keyPressEvent(self, event):
        steps = {Qt.Key.Key_Left: -1, Qt.Key.Key_Right: 1, Qt.Key.Key_Up: -3, Qt.Key.Key_Down: 3}
        if event.key() in steps and self.nodes:
            names = list(self.nodes)
            self.choose(names[(names.index(self.active) + steps[event.key()]) % len(names)])
            return
        super().keyPressEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor('#080d1d'))
        p.setPen(QPen(QColor('#253352'), 1.7))
        p.drawPoints(self._grid)
        center = Qt.AlignmentFlag.AlignCenter
        if not self.nodes:
            p.setPen(QColor('#95a7c8'))
            p.drawText(self.rect(), center, '没有匹配的模块')
            return
        columns = min(3, len(self.nodes))
        w = self.width() / columns
        h = self.height() / math.ceil(len(self.nodes) / columns)
        width, height = min(196, w * .76), min(78, h * .63)
        for i, name in enumerate(self.nodes):
            x, y = (i % columns + .5) * w, (i // columns + .5) * h
            self.boxes[name] = QRectF(x - width / 2, y - height / 2, width, height)
        ordered = sorted(self.edges.items(), key=lambda item: (self.active not in item[0], -sum(item[1])))
        for (source, target), (calls, _) in ordered[:18]:
            a, b = self.boxes[source].center(), self.boxes[target].center()
            points, unit = _route(a, b, (w, h), (width, height), (target, source) in self.edges)
            normal = QPointF(-unit.y(), unit.x())
            end = points.last()
            color = QColor('#41edff' if self.active == source else '#a58aff' if self.active == target else '#657fa7')
            pen = QPen(color, 1.9 if self.active in (source, target) else 1.4)
            if not calls:
                pen.setStyle(Qt.PenStyle.DashLine)
            p.setPen(pen)
            p.drawPolyline(points)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color)
            p.drawPolygon(QPolygonF([end, end - unit * 8 + normal * 4, end - unit * 8 - normal * 4]))
        for name, members in self.nodes.items():
            box = self.boxes[name]
            selected = name == self.active
            if selected:
                p.setPen(QPen(QColor(65, 237, 255, 35), 6))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(box, 9, 9)
            stroke = '#41edff' if selected else '#a58aff' if self._hover == name else '#394f77'
            p.setPen(QPen(QColor(stroke), 1.4))
            fill = QLinearGradient(box.topLeft(), box.bottomRight())
            fill.setColorAt(0, QColor('#12374f' if selected else '#172443'))
            fill.setColorAt(1, QColor('#211e49' if selected else '#101931'))
            p.setBrush(fill)
            p.drawRoundedRect(box, 9, 9)
            p.setPen(QColor('#edf4ff'))
            title = p.fontMetrics().elidedText(name, Qt.TextElideMode.ElideMiddle, int(width - 12))
            p.drawText(box.adjusted(0, 0, 0, -height / 3), center, title)
            prefix = '入口 · ' if any(n['entry'] for n in members) else ''
            p.setPen(QColor('#46f4b4' if prefix else '#95a7c8'))
            p.drawText(box.adjusted(0, height / 3, 0, 0), center, prefix + f'{len(members)} 文件')


def _ratio(passed, total):
    return f'{passed}/{total} ({passed / total:.1%})' if total else '暂无样本'


def metrics_summary(attempts: list[dict]) -> dict[str, str]:
    """Missing compiler and acceptance observations never count as failures or passes."""
    checked = [r for r in attempts if r.get('compiled') is not None]
    tests = [r['tests'] for r in attempts if r.get('tests')]
    repeated = [item for item in tests if item.get('fixed') is not None]
    return {
        '形成提案': _ratio(sum(r['stage'] == 'proposal' for r in attempts), len(attempts)),
        '编译通过': _ratio(sum(r['compiled'] for r in checked), len(checked)),
        '验收用例通过': _ratio(sum(t['passed'] for t in tests), sum(t['total'] for t in tests)),
        '同套件修复 / 退步': (f"{sum(t['fixed'] for t in repeated)} / {sum(t['regressed'] for t in repeated)}"
                         if repeated else '暂无复测'),
    }


class LabDialog(InsightsDialog):
    """Show static relationships, optional search and profiling, and local generation metrics."""

    def __init__(self, host: QWidget, tab: int = 0):
        super().__init__(host, 'lab', '项目实验室')
        self.diagram = self.metrics = None
        self._graph_ui(self.page('架构图'))
        self._search_ui(self.page('语义检索'))
        self._profile_ui(self.page('性能热点'))
        self._metrics_ui(self.page('生成评价'))
        self.tabs.setCurrentIndex(tab)
        self.tabs.currentChanged.connect(self._activate)

    def initial_load(self):
        self._activate(self.tabs.currentIndex())

    def _activate(self, tab):
        self.confirm_profile.hide()
        self.status.clear()
        work, rev = self.work, self.revision_id
        if tab == 0 and self.diagram is None:
            self.invoke(lambda: architecture(work, rev), self._architecture_ready, '正在读取模块依赖…')
        if tab == 3 and self.metrics is None:
            self.invoke(lambda: evaluation(work, rev), self._metrics_ready, '正在统计项目生成记录…')

    def _graph_ui(self, layout):
        self.filter = QLineEdit()
        self.filter.setObjectName('architectureFilter')
        self.filter.setPlaceholderText('搜索目录或文件名')
        self.expand = QCheckBox('展开到文件')
        self.expand.setObjectName('architectureExpand')
        self.prev = button('上一页', 'architecturePrevious', lambda: self._render(self.page_index - 1))
        self.next = button('下一页', 'architectureNext', lambda: self._render(self.page_index + 1))
        self.counter = label()
        self.page_index = 0
        layout.addLayout(row(self.filter, self.expand, self.prev, self.counter, self.next))
        layout.addWidget(label('箭头指向依赖模块。选中节点后，青色表示出边，紫色表示入边。实线表示静态调用，虚线仅导入。入口按 __main__ 判断。', 'muted'))
        split = QSplitter()
        self.graph = ModuleMap()
        split.addWidget(self.graph)
        panel = QWidget()
        info = QVBoxLayout(panel)
        self.node_name = label()
        self.file_list = QListWidget()
        self.file_list.setObjectName('architectureFiles')
        self.file_list.itemDoubleClicked.connect(self._locate_graph)
        self.links = reader('architectureEdges')
        info.addWidget(self.node_name)
        info.addWidget(self.file_list, 1)
        info.addWidget(button('定位文件', 'architectureLocate', self._locate_graph))
        info.addWidget(self.links, 2)
        split.addWidget(panel)
        split.setSizes([680, 300])
        layout.addWidget(split, 1)
        self.graph.picked.connect(self._focus_node)
        self.filter.textChanged.connect(lambda: self._render(0))
        self.expand.toggled.connect(lambda: self._render(0))

    def _architecture_ready(self, data):
        self.diagram = data
        self._render(0)

    def _render(self, index):
        if self.diagram is None:
            return
        groups, edges = grouped_graph(self.diagram, self.filter.text().strip(), self.expand.isChecked())
        count, size = len(groups), self.graph.page_size
        pages = max(1, math.ceil(count / size))
        self.page_index = max(0, min(index, pages - 1))
        self.prev.setEnabled(self.page_index > 0)
        self.next.setEnabled(self.page_index < pages - 1)
        self.counter.setText(f'{self.page_index + 1} / {pages} 页')
        start = self.page_index * size
        self.graph.display(dict(list(groups.items())[start:start + size]), edges)
        self.status.setText(f'{count} 个节点 · 图中仅显示本页至多 18 条关系。' + ' '.join(self.diagram['warnings']))

    def _focus_node(self, name):
        members = self.graph.nodes.get(name, [])
        self.node_name.setText(f"{name}  ·  {sum(m['symbols'] for m in members)} 个符号")
        paths = [m['path'] for m in members]
        self.file_list.clear()
        self.file_list.addItems(paths)
        self.file_list.setCurrentRow(0)
        lines = [f"{e['source']} → {e['target']}\n{e['calls']} 次调用 · {e['imports']} 处导入"
                 for e in self.diagram['edges'] if e['source'] in paths or e['target'] in paths]
        self.links.setPlainText('\n\n'.join(lines) or '未识别到直接依赖。')

    def _locate_graph(self):
        if self.file_list.currentItem():
            self.locate(self.file_list.currentItem().text())

    def _search_ui(self, layout):
        layout.addWidget(label('默认使用本机关键词、中英同义词和结构索引。无需密钥，不向云端发送内容。', 'muted'))
        self.query = QLineEdit()
        self.query.setObjectName('semanticQuery')
        self.query.setMaxLength(500)
        self.query.setPlaceholderText('例如，在哪里处理用户身份验证？')
        self.query.returnPressed.connect(self._search)
        self.models = choices('semanticModels')
        self.models.addItem('本机概念检索', '')
        layout.addLayout(row(self.query, button('检索', 'semanticSearch', self._search, 'primary')))
        mode = row(self.models, button('读取本机模型', 'semanticLoadModels', self._models))
        mode.setStretch(0, 1)
        layout.addLayout(mode)
        self.disclosure = label('使用嵌入模型检索会将脱敏查询和最多 48 项路径、符号名及摘要发给本机 127.0.0.1:11434。摘要可包含文档字符串。', 'muted')
        self.disclosure.hide()
        layout.addWidget(self.disclosure)
        self.hits = Table('semanticResults', ['符号', '文件与行号', '相关分', '原因'],
                          lambda r: (r['name'], f"{r['path']}:{r['line']}", f"{r['score']:.3f}", r['reason']), 3)
        self.hits.setColumnWidth(0, 190)
        self.hits.setColumnWidth(1, 220)
        self.hits.doubleClicked.connect(lambda: self._jump(self.hits))
        self.models.currentIndexChanged.connect(self._clear_hits)
        self.query.textChanged.connect(self._clear_hits)
        layout.addWidget(self.hits, 1)
        layout.addLayout(row(None, button('定位源码', 'semanticLocate', lambda: self._jump(self.hits))))

    def _clear_hits(self):
        self.hits.fill([])
        self.disclosure.setVisible(bool(self.models.currentData()))
        self.status.clear()

    def _models(self):
        def ready(data):
            self.models.clear()
            self.models.addItem('本机概念检索', '')
            for name in data['models']:
                self.models.addItem(name, name)
            self.status.setText('请选择支持嵌入的 Ollama 模型。' if data['models'] else '未找到本机模型。')
        self.invoke(list_models, ready, '正在读取本机 Ollama 模型列表…')

    def _search(self):
        query = self.query.text().strip()
        if not query:
            self.status.setText('请填写检索内容。')
            return
        work, rev, model = self.work, self.revision_id, self.models.currentData()

        def ready(data):
            self.hits.fill(data['results'])
            mode = '本机向量' if data['mode'] == 'embedding' else '本机概念'
            self.status.setText(f"{mode}检索 · {len(data['results'])} 条结果  " + ' '.join(data['warnings']))

        self.invoke(lambda: start_search(work, revision_id=rev, query=query, model=model), ready, '正在检索…', job=True)

    def _jump(self, table):
        item = table.selected()
        if item:
            self.locate(item['path'], item['line'])

    def _profile_ui(self, layout):
        layout.addWidget(label('每次以本机用户权限执行代码，可读写文件和访问网络。仅使用内置 Python 和 .py 临时副本，限时 10 秒，未提供沙箱。', 'muted'))
        self.entry = choices('profileEntry')
        self.entry.addItems(self.paths)
        self.entry.setCurrentText(self.context.get('active_path', ''))
        self.stdin = QPlainTextEdit()
        self.stdin.setObjectName('profileStdin')
        self.stdin.setPlaceholderText('标准输入（可选，至多 64 KiB）')
        self.stdin.setMaximumHeight(95)
        self.profile_run = button('分析性能', 'profileRun', self._request_profile, 'primary')
        self.confirm_profile = button('确认执行', 'profileConfirm', self._execute, 'danger')
        self.confirm_profile.hide()
        self.entry.currentIndexChanged.connect(self._reset_profile)
        self.stdin.textChanged.connect(self._reset_profile)
        options = row(label('入口文件'), self.entry, self.profile_run, self.confirm_profile)
        options.setStretch(1, 1)
        layout.addLayout(options)
        layout.addWidget(self.stdin)
        self.hotspots = Table('profileHotspots', ['函数与文件位置', '调用次数', '自身耗时 ms', '累计耗时 ms'],
                              lambda r: (f"{r['name']}  ·  {r['path']}:{r['line']}", r['calls'], r['self_ms'], r['total_ms']))
        self.hotspots.doubleClicked.connect(lambda: self._jump(self.hotspots))
        layout.addWidget(self.hotspots, 1)
        layout.addLayout(row(label('累计耗时包含被调用函数。单次测量受输入与运行环境影响。', 'muted'), None,
                             button('定位源码', 'profileLocate', lambda: self._jump(self.hotspots))))

    def _reset_profile(self):
        self.confirm_profile.hide()
        self.hotspots.fill([])
        self.status.clear()

    def _request_profile(self):
        if self.host.context()['drafts'] or not self.paths:
            self.status.setText('请先保存代码，再执行性能分析。')
            return
        if len(self.stdin.toPlainText().encode('utf-8')) > 65536:
            self.status.setText('标准输入最多 64 KiB。')
            return
        self.confirm_profile.show()
        self.status.setText('即将运行 ' + self.entry.currentText() + '。请确认信任该项目后再执行。')

    def _execute(self):
        context = self.host.context()
        if self.confirm_profile.isHidden() or context['revision_id'] != self.revision_id or context['drafts']:
            return
        self._reset_profile()
        work, rev, path, stdin = self.work, self.revision_id, self.entry.currentText(), self.stdin.toPlainText()

        def ready(result):
            self.hotspots.fill(result['hotspots'])
            self.status.setText(f"{path} · 耗时 {result['elapsed_ms']} ms  " + ' '.join(result['warnings']))

        self.invoke(lambda: start_profile(work, revision_id=rev, entry_path=path, stdin=stdin, confirmed=True),
                    ready, '正在临时副本中测量性能…', job=True)

    def _metrics_ui(self, layout):
        self.summary = label()
        self.summary.setObjectName('metricsSummary')
        self.export_metrics = button('导出评价 JSON', 'metricsExport', self._export_metrics)
        self.export_metrics.setEnabled(False)
        self.metric_mode = choices('metricsMode')
        for text, mode in [('全部请求', ''), ('云端模型', 'ai'), ('本机模型', 'ollama'), ('固定演示', 'demo')]:
            self.metric_mode.addItem(text, mode)
        self.metric_mode.currentIndexChanged.connect(self._filter_metrics)
        layout.addLayout(row(self.metric_mode, None, self.export_metrics))
        layout.addWidget(self.summary)
        self.records = Table('metricsTable', ['生成时间', '模型', '编译', '新增问题', '耗时 ms', '实际输入', '实际输出', '估算 USD'],
                             lambda r: (r['time'][:19].replace('T', ' '), r.get('model') or '固定演示',
                                        {True: '通过', False: '失败'}.get(r.get('compiled')), r.get('new'),
                                        r.get('duration_ms'), r.get('input'), r.get('output'), r.get('cost_usd')), 1)
        self.records.setColumnWidth(0, 175)
        for index in range(2, 8):
            self.records.setColumnWidth(index, 92)
        layout.addWidget(self.records, 1)
        layout.addWidget(label('仅统计有记录的请求。缺失用量和检查结果显示为 —，不计作零。导出不包含源码、请求正文和历史需求。', 'muted'))

    def _metrics_ready(self, data):
        self.metrics = data
        self.export_metrics.setEnabled(True)
        self._filter_metrics()

    def _filter_metrics(self):
        if self.metrics is None:
            return
        mode = self.metric_mode.currentData()
        records = [r for r in self.metrics['attempts'] if not mode or r['mode'] == mode]
        self.records.fill(records)
        self.summary.setText('    ·    '.join(f'{k} {v}' for k, v in metrics_summary(records).items()))
        self.status.setText(f"近 {self.metrics['window']} 次请求中选中 {len(records)} 次，另有 {len(self.metrics['historical'])} 条历史应用记录。")

    def _export_metrics(self):
        rows = self.records.model().records
        data = {'revision_id': self.revision_id, 'metrics': metrics_summary(rows),
                'attempts': [{k: v for k, v in item.items() if k != 'requirements'} for item in rows]}
        self.export('生成评价.json', lambda: json.dumps(data, ensure_ascii=False, indent=2))
