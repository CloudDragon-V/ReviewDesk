"""Compact, revision-aware tool windows docked below the native editor."""

from functools import partial

from PySide6.QtCore import QEasingCurve, QRectF, QSize, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import (
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .generation_widgets import label
from .motion import EdgeLight, motion_enabled
from .navigation import icon
from .run import RunPanel

_SEVERITY = {'high': '高风险', 'medium': '中风险', 'low': '低风险', 'error': '错误',
             'warning': '警告', 'info': '提示'}
_JOB_TITLES = {
    'create_project': '新建项目', 'import': '导入文件', 'refresh': '重新扫描', 'edit': '保存代码',
    'review': '代码审查', 'manual': '生成说明书', 'generation': '生成代码', 'generation_apply': '应用代码',
    'acceptance': '验收测试', 'profile': '性能分析', 'semantic_search': '检索代码', 'git_import': '导入变更',
}
_STATES = {'succeeded': '已完成', 'failed': '失败', 'running': '运行中', 'queued': '排队中',
           'cancelled': '已取消', 'interrupted': '已中断', 'timed_out': '超时'}
_INK = {'succeeded': '#86e9cb', 'failed': '#ffa1bd', 'timed_out': '#ffd69c', 'running': '#92eee7',
        'warning': '#ffd69c', 'medium': '#ffd69c', 'error': '#ffa1bd', 'high': '#ffa1bd', 'low': '#bda9ff'}
_STYLE = """
    #bottomPanel { background:#0e152b; border-top:1px solid #253352 }
    #bottomPanel QToolButton { background:transparent; border:0; border-radius:5px;
                               color:#adbfdf; font-size:12px; padding:4px 10px }
    #bottomPanel QToolButton:hover, #bottomPanel QToolButton:focus { background:rgba(86,122,193,32); color:#edf4ff }
    #bottomPanel QToolButton:checked { background:transparent; color:#edf4ff; font-weight:600 }
    #bottomPanel #bottomLocate, #bottomPanel #runAgain { color:#86e9cb }
    #bottomPanel #runStop { color:#ffa1bd }
    #bottomPanel #runPanel QToolButton { padding:4px 7px }
    #bottomPanel #runPanel QToolButton:disabled { color:#7584a7 }
    #bottomPanel #runOptions QLineEdit, #bottomPanel #runOptions QComboBox,
    #bottomPanel #runOptions QSpinBox, #bottomPanel #runOptions QPlainTextEdit {
        border:1px solid #314564; padding:4px 7px; font-size:12px; border-radius:5px }
    #bottomPanel #runOptions QPlainTextEdit:focus, #bottomPanel #runOptions QLineEdit:focus { border-color:#7cd4d7 }
    #bottomPanel #bottomStatus { background:transparent; color:#95a7c8; font-size:12px; padding:0 6px }
    #bottomPanel QListWidget, #bottomPanel QPlainTextEdit { background:#080d1d; font-size:12px;
                    color:#dce8ff; selection-background-color:#244675; selection-color:#edf4ff;
                    border:0; border-top:1px solid #253352; border-radius:0; padding:5px 9px; outline:0 }
    #bottomPanel QListWidget::item { padding:4px 7px; border-radius:4px }
    #bottomPanel QListWidget::item:hover { background:#131d36 }
    #bottomPanel QListWidget::item:selected { background:#1a3052; color:#edf4ff }
"""


class PanelStrip(QWidget):
    """Paint a moving accent beneath native buttons without animating their layout."""

    def __init__(self, name: str, segmented: bool = False):
        super().__init__()
        self.setObjectName(name)
        self.segmented = segmented
        self.target = None
        self.start = QRectF()
        self.progress = 1.
        self.before = self.tint = QColor('#92eee7')
        self.slide = QVariantAnimation(self)
        self.slide.setDuration(215)
        self.slide.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.slide.setStartValue(0.)
        self.slide.setEndValue(1.)
        self.slide.valueChanged.connect(self._advance)

    def _rect(self):
        if self.target is None:
            return QRectF()
        end = QRectF(self.target.geometry())
        distance = end.center().x() - self.start.center().x()
        # The trailing end follows the leading edge and catches up at rest.
        trail = min(21., abs(distance)*.2) * 4*self.progress*(1.-self.progress)
        left = self.start.x() + self.progress * (end.x() - self.start.x())
        width = self.start.width() + self.progress * (end.width() - self.start.width())
        return QRectF(left - (trail if distance > 0 else 0), end.y(), width+trail, end.height())

    def _color(self):
        a, b = self.before, self.tint
        return QColor.fromRgbF(*(channel(a) + (channel(b) - channel(a)) * self.progress
                                 for channel in (QColor.redF, QColor.greenF, QColor.blueF)))

    def select(self, tab, color: str = '#92eee7') -> None:
        """Retarget a running transition at its painted position, even after a rapid click."""
        if self.target is tab and motion_enabled():
            return
        self.slide.stop()
        self.start = self._rect()
        self.before = self._color() if self.target else QColor(color)
        self.target = tab
        self.tint = QColor(color)
        if tab and self.isVisible() and motion_enabled():
            if self.start.isEmpty():
                center = tab.geometry().center()
                self.start = QRectF(center.x(), center.y(), 0, 0)
            self.progress = 0.
            self.slide.start()
        else:
            self.progress = 1.
        self.update()

    def _advance(self, progress):
        previous = self._rect()
        if not motion_enabled() or not self.isVisible():
            self.slide.stop()
            progress = 1.
        self.progress = progress
        self.update(previous.united(self._rect()).adjusted(-4, -3, 4, 4).toAlignedRect())

    def hideEvent(self, event):
        self.slide.stop()
        self.progress = 1.
        super().hideEvent(event)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            if self.segmented:
                painter.setPen(QPen(QColor('#253352'), 1))
                painter.setBrush(QColor('#080d1d'))
                painter.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 10, 10)
            rect = self._rect()
            if rect.width() < 5:
                return
            ink = self._color()
            a = QColor(ink)
            a.setAlpha(18)
            b = QColor(ink)
            b.setAlpha(43)
            fill = QLinearGradient(0, rect.top(), 0, rect.bottom())
            fill.setColorAt(0, a)
            fill.setColorAt(1, b)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            painter.drawRoundedRect(rect, 7, 7)
            width = rect.width() * .63
            x = rect.center().x() - width / 2
            painter.setBrush(b)
            painter.drawRoundedRect(QRectF(x - 3, rect.bottom() - 4, width + 6, 5), 2, 2)
            beam = QLinearGradient(x, 0, x+width, 0)
            beam.setColorAt(0, ink)
            beam.setColorAt(.52, QColor('#e6fbff'))
            beam.setColorAt(1., ink)
            painter.setBrush(beam)
            painter.drawRoundedRect(QRectF(x, rect.bottom() - 2, width, 2), 1, 1)


def _project_jobs(work, project_id: str) -> list[tuple[str, str, str]]:
    """Only return rows with explicit ownership. Unattributed jobs stay out of this view."""
    owned = [r['revision_id'] for r in work.knowledge.list_revisions(project_id)]
    rows = []
    for job in work.store.project_jobs(project_id, owned):
        name = _JOB_TITLES.get(job['kind'], '项目任务')
        state = _STATES.get(job['status'], job['status'])
        date = job['created_at'][:19].replace('T', ' ')
        path = job['path']
        rows.append((f'{date}      {name}      {state}      {path}', path, job['status']))
    return rows


class BottomPanel(QWidget):
    """Collapse fully to a tab strip. Read task history only while that tab is open."""

    def __init__(self, host):
        super().__init__(host)
        self.setObjectName('bottomPanel')
        self.host = host
        self.identity = (None, None)
        self.serial = 0
        self.position = None
        self.run_status = ''
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setStyleSheet(_STYLE)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 1, 0, 0)
        layout.setSpacing(0)
        self.strip = PanelStrip('bottomStrip')
        strip = QHBoxLayout(self.strip)
        strip.setContentsMargins(7, 3, 5, 3)
        strip.setSpacing(4)
        layout.addWidget(self.strip)
        self.tabs = []
        self.accents = ('#ffa1bd', '#86e9cb', '#bda9ff')
        for index, (title, name) in enumerate((('问题', 'Problems'), ('运行', 'Run'), ('任务记录', 'Tasks'))):
            tab = QToolButton()
            tab.setText(title)
            tab.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            tab.setIconSize(QSize(16, 16))
            tab.setIcon(icon(('review', 'run', 'history')[index], self.accents[index]))
            tab.setObjectName(f'bottom{name}Tab')
            tab.setCheckable(True)
            tab.clicked.connect(partial(self._toggle, index))
            self.tabs.append(tab)
            strip.addWidget(tab)
        self.status = label()
        self.status.setObjectName('bottomStatus')
        self.status.setWordWrap(False)
        self.status.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        strip.addWidget(self.status, 1)
        self.locate = QToolButton()
        self.locate.setText('定位源码')
        self.locate.setIcon(icon('code', '#92eee7'))
        self.locate.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.locate.setObjectName('bottomLocate')
        self.locate.clicked.connect(lambda: self._jump(self.position))
        self.locate.hide()
        strip.addWidget(self.locate)
        self.toggle = QToolButton()
        self.toggle.setObjectName('bottomToggle')
        self.toggle.setArrowType(Qt.ArrowType.UpArrow)
        self.toggle.setAccessibleName('展开工具窗')
        self.toggle.clicked.connect(lambda: self._toggle(self.body.currentIndex()))
        strip.addWidget(self.toggle)

        self.body = QStackedWidget()
        self.body.setObjectName('bottomContent')
        self.body.setMinimumHeight(96)
        self.body.setMaximumHeight(146)
        self.problems = QListWidget()
        self.problems.setObjectName('bottomProblems')
        self.runner = RunPanel(self)
        self.output = self.runner.output
        self.tasks = QListWidget()
        self.tasks.setObjectName('bottomTasks')
        for view in (self.problems, self.tasks):
            view.setUniformItemSizes(True)
            view.setIconSize(QSize(15, 15))
            view.itemClicked.connect(self._item)
            view.itemActivated.connect(self._item)
        for view in (self.problems, self.runner, self.tasks):
            self.body.addWidget(view)
        self.light = EdgeLight(self.body)
        self.light.setObjectName('bottomLight')
        self.body.hide()
        layout.addWidget(self.body)
        self.sync()

    def _toggle(self, index):
        self._select(None if not self.body.isHidden() and index == self.body.currentIndex() else index)

    def _select(self, index):
        for i, tab in enumerate(self.tabs):
            tab.setChecked(index == i)
        if index is not None:
            self.strip.select(self.tabs[index], self.accents[index])
        else:
            self.strip.select(None)
        self.body.setVisible(index is not None)
        self.toggle.setArrowType(Qt.ArrowType.UpArrow if index is None else Qt.ArrowType.DownArrow)
        self.toggle.setAccessibleName('展开工具窗' if index is None else '收起工具窗')
        self.locate.setVisible(index == 1 and self.position is not None)
        if index is not None:
            reverse = self.body.currentIndex() > index
            self.body.setCurrentIndex(index)
            self.light.play(reverse)
            if index == 2:
                self._load_tasks()
        else:
            self.light.stop()
        self._status()
        self.updateGeometry()

    def _status(self):
        if not self.body.isHidden() and self.body.currentIndex() == 2:
            self.status.setText(self.task_status)
        elif self.body.isHidden() or self.body.currentIndex() == 1:
            if self.run_status:
                self.status.setText(self.run_status)
            elif self.host.editable and (target := self.runner.entry_path()):
                self.status.setText(f'F5 运行    ·    {target}')
            else:
                self.status.setText('请选择 Python 入口' if self.host.editable else '只读版本')
        else:
            self.status.setText(f"当前版本   ·   {len(getattr(self, 'paths', ()))} 个文件")

    def sync(self) -> None:
        """Refresh visible issues after a revision switch. Drop output from older snapshots."""
        revision = self.host.revision or {}
        identity = (revision.get('project_id'), revision.get('revision_id'))
        if identity != self.identity:
            self.serial += 1
            self.run_status = ''
            self.tasks.clear()
            self.position = None
            self.tabs[1].setIcon(icon('run', self.accents[1]))
            self.locate.hide()
            if self.identity[0] != identity[0] or self.body.currentIndex() == 1:
                self._select(None)
            changed = self.identity[0] != identity[0]
            self.identity = identity
            if changed:
                self.host.load_project_python()
            self.runner.sync(changed)
        self.paths = {source['path'] for source in revision.get('sources', [])}
        self.problems.clear()
        findings = revision.get('findings') or []
        self.tabs[0].setText(f'问题  {len(findings)}' if findings else '问题')
        for finding in findings:
            path, line = finding.get('path'), finding.get('start_line') or 1
            severity = _SEVERITY.get(finding.get('severity'), '提示')
            text = finding.get('title') or finding.get('message', '')
            self._row(self.problems, f'{severity}      {path} : {line}      {text}', path, line,
                      finding.get('severity', 'info'))
        if not findings:
            self._row(self.problems, '当前版本没有已记录的问题')
        if not self.body.isHidden() and self.body.currentIndex() == 2:
            self._load_tasks()
        self._status()

    def _load_tasks(self):
        self.serial += 1
        serial = self.serial
        self.tasks.clear()
        project_id = self.identity[0]
        self.task_status = '正在读取任务记录…' if project_id else '尚未打开项目'
        if not project_id:
            return

        def ready(rows):
            if self.serial != serial:
                return
            self.tasks.clear()
            self.task_status = '无法读取任务记录' if rows is None else f'当前项目   ·   {len(rows)} 条任务'
            for text, path, state in rows or []:
                self._row(self.tasks, text, path, 1, state)
            if not rows:
                self._row(self.tasks, self.task_status if rows is None else '当前项目暂无任务记录')
            self._status()

        self.host.async_call(partial(_project_jobs, self.host.work, project_id), ready, lambda _: ready(None))

    def _row(self, view, text, path='', line=1, state=''):
        item = QListWidgetItem(text)
        item.setIcon(icon('review' if view is self.problems else 'history', _INK.get(state, '#95a7c8')))
        if path in self.paths:
            item.setData(Qt.ItemDataRole.UserRole, (path, line))
        view.addItem(item)

    def _item(self, item):
        self._jump(item.data(Qt.ItemDataRole.UserRole))

    def _jump(self, target):
        if target and target[0] in self.paths and self.host.revision.get('revision_id') == self.identity[1]:
            self.host.locate(*target)

    def show_run(self, result: dict, position=None) -> None:
        """Refresh a live console's status without switching away from another tab."""
        if (result['project_id'], result['revision_id']) != self.identity:
            return
        self.position = position or (result['entry_path'], 1)
        self.locate.setVisible(not self.body.isHidden() and self.body.currentIndex() == 1)
        state = result['status']
        status = {'cancelled': '已停止', 'timed_out': '运行超时'}.get(state, _STATES.get(state, ''))
        code = f"    退出码 {result['exit_code']}" if state != 'running' else ''
        self.run_status = f"{status}    ·    {result['entry_path']}    ·    {result['elapsed_seconds']:.1f} 秒{code}"
        if state != 'running':
            self.tabs[1].setIcon(icon('run', _INK.get(state, self.accents[1])))
        self._status()
