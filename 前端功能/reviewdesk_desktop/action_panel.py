"""Explicit local consent before installing, running and checking generated project outputs."""

from __future__ import annotations

from copy import deepcopy
from functools import partial
from pathlib import Path
from threading import Event

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QCheckBox
from reviewdesk import action_checks, bundled_environment, module_manager

from .appearance import row
from .console_output import update_output
from .generation_widgets import OperationDialog, button, label, reader


def _checks_text(checks: list[dict], reuse: bool) -> str:
    lines = []
    for check in checks:
        details = [check["path"], "允许复用" if reuse else "新增或更新"]
        if check.get("count") is not None:
            details.append(f"{check['count']} 条")
        if check.get("unique"):
            details.append(f"{check['unique']} 不重复")
        lines.append("    ·    ".join(details))
    return "\n".join(lines) or "未指定文件验收，只检查程序退出状态"


class ActionDialog(OperationDialog):
    """One explicit approval for the displayed version, interpreter and action plan."""

    def __init__(self, host, plan: dict):
        super().__init__(host, "actionDialog", "运行与验收")
        self.plan = deepcopy(plan)
        self.revision = host.revision["revision_id"]
        self.project = host.revision["project_id"]
        self.folder = host.resource_root
        self.engine = host.work.execution()
        self.runner = host.bottom.runner
        self.timeout = self.runner.config.timeout.value()
        self.selected = self.python = host.run_settings["python_executable"]
        self.prepare = None
        self.shared = False
        self.cancelled = False
        self.check_stop = Event()
        self.reusable: dict[str, tuple] = {}
        self.interpreter_error = ""
        self.run_id = ""
        self.last_output = None
        self.phase = ""
        self.poll = QTimer(self)
        self.poll.setInterval(180)
        self.poll.timeout.connect(self._poll)
        screen = self.screen().availableGeometry()
        self.resize(min(832, int(screen.width() * .94)), min(665, int(screen.height() * .91)))
        self.body.setSpacing(9)
        self.body.addWidget(label("确认执行计划", "heading"))
        self.details = reader("actionPlan")
        self.body.addWidget(self.details, 3)
        eligible = action_checks.supports_reuse(self.plan)
        self.reuse = QCheckBox("本地数据达标时跳过安装和运行（跳过整个脚本，含其他处理）")
        self.reuse.setObjectName("actionReuse")
        self.reuse.setToolTip("仅检查已有文件的条数和指定的唯一字段。需要重新查询或执行其他逻辑时，请取消勾选。")
        self.reuse.setChecked(eligible and self.plan.get("reuse", True))
        self.body.addWidget(self.reuse)
        self.reuse.setVisible(eligible)
        self.warning = label("", "muted")
        self.warning.setStyleSheet("color:#ffce8d")
        self.body.addWidget(self.warning)
        self.body.addWidget(label("执行记录", "tag"))
        self.output = reader("actionOutput", code=True)
        self.output.setPlaceholderText("尚未执行。确认后在这里显示安装进度、程序输出与验收结果。")
        self.body.addWidget(self.output, 2)
        self.close_button = button("关闭", "actionClose", self.reject)
        self.stop_button = button("停止", "actionStop", self._stop)
        self.stop_button.setEnabled(False)
        self.execute = button("确认执行", "actionExecute", self._start, "primary")
        row(self.body, self.close_button, None, self.stop_button, self.execute)
        try:
            self._describe()
            self.reuse.toggled.connect(self._show_plan)
        except (ValueError, OSError) as exc:
            self.execute.setEnabled(False)
            self.reuse.setEnabled(False)
            self.status.setText(str(exc)[:400])

    def _interpreter(self) -> str:
        if not self.plan["packages"]:
            if self.selected:
                return self.selected
            builtin = self.engine.runtime_info()["builtin"]
            return f"{builtin['label']}    {builtin['path']}"
        directory = self.host.work.directory
        target = module_manager.project_python(directory, self.project)
        if self.selected and Path(self.selected) != target:
            self.shared = True
            return f"已选外部环境    {self.selected}"
        self.python = str(target)
        if target.is_file():
            self.prepare = partial(module_manager.inspect_python, self.python, include_packages=False)
            return f"已有项目环境    {target}"
        if self.selected:
            raise ValueError("已选择的项目解释器不存在，请在包管理中重新设置。")
        if bundled_environment.available():
            self.prepare = partial(bundled_environment.create_bundled, directory, self.project, confirmed=True)
            return f"从内置 Python 创建项目环境    {target}"
        base = module_manager.suggest_python()
        if not base:
            raise ValueError("未找到可用 Python，请先通过包管理选择解释器。")
        self.prepare = partial(module_manager.create_environment, directory, self.project, base, confirmed=True)
        return f"创建项目环境    {target}\n基础解释器    {base}"

    def _describe(self) -> None:
        if not self.folder or self.plan["entry"] not in self.host.sources:
            raise ValueError("项目工作目录或入口不可用，请重新打开最新版本。")
        packages = self.plan["packages"]
        for package in packages:
            module_manager.package_args(package, "")
        try:
            target = self._interpreter()
        except (ValueError, OSError) as exc:
            if not action_checks.supports_reuse(self.plan):
                raise
            self.interpreter_error = str(exc)[:300]
            target = "不可用，仅能检查本地数据"
        addresses = "\n".join(self.plan["urls"]) or "未声明"
        installs = "从 PyPI 安装二进制包及依赖    " + "、".join(packages) if packages else "无"
        self.summary = (
            f"运行入口    {self.plan['entry']}    ·    时限 {self.timeout} 秒\n工作目录    {self.folder}\n"
            f"解释器    {target}\n安装    {installs}\n\n声明的网络地址\n{addresses}\n\n"
            "输出验收\n")
        warning = ("程序以当前 Windows 用户权限运行，可读写本机文件，网络访问不限于声明的地址。"
                   "请先核对代码和依赖，只执行可信项目。")
        if packages:
            warning += "已完成的安装不会随取消或失败撤销。"
        if self.shared:
            warning += "\n当前解释器可能是共享环境，安装会影响使用它的其他项目。"
        self.warning.setText(warning)
        self._show_plan()

    def _show_plan(self) -> None:
        reuse = self.reuse.isChecked()
        self.details.setPlainText(self.summary + _checks_text(self.plan["checks"], reuse))
        if self.interpreter_error:
            self.status.setText(self.interpreter_error + " 当前仅能检查本地文件。")
            self.execute.setText("确认检查本地数据")
            self.execute.setEnabled(reuse)
            return
        action = "安装并运行" if self.plan["packages"] else "运行"
        if self.shared:
            action = "修改外部环境并运行"
        self.execute.setText(("确认检查，必要时" if reuse else "确认") + action)
        self.status.setText("确认后先核对条数和唯一字段，不检查来源和时效。未全部达标时将按计划执行。"
                            if reuse else "尚未授权。关闭窗口可保留已生成的文件并跳过执行。")

    def _valid(self) -> bool:
        host = self.host
        return (host.revision.get("revision_id") == self.revision and host.revision.get("project_id") == self.project
                and host.resource_root == self.folder and not host.busy and host.editable and not self.runner.busy
                and host.run_settings["python_executable"] == self.selected and not host.drafts())

    def _append(self, message: str) -> None:
        snapshot = self.last_output + "\n" + message if self.last_output else message
        self.last_output = update_output(self.output, self.last_output, snapshot)

    def _start(self) -> None:
        if self.busy or not self.execute.isEnabled() or not self.isVisible():
            return
        self.execute.setEnabled(False)
        self.reuse.setEnabled(False)
        if not self._valid():
            self.status.setText("版本、草稿或解释器已改变，或当前程序仍在运行。已取消执行。")
            return
        self.busy = True
        self.close_button.setEnabled(False)
        self.runner.revoke()
        self.stop_button.setText("取消后续步骤")
        self.stop_button.setEnabled(True)
        if self.reuse.isChecked() and action_checks.supports_reuse(self.plan):
            task = partial(action_checks.inspect_local_outputs, self.folder, self.plan["checks"],
                           cancelled=self.check_stop.is_set)
            self._step("检查本地数据", task, self._checked_local)
        else:
            self._begin()

    def _checked_local(self, result: tuple[dict[str, tuple], list[str]]) -> None:
        if self.cancelled:
            self._finish("已取消本地检查，未安装依赖或运行脚本。")
            return
        if not self._valid():
            self._finish("工作区状态已变化，已停止后续步骤。")
            return
        self.reusable, lines = result
        self._append("\n".join(lines))
        if len(self.reusable) == len(self.plan["checks"]):
            self.host.refresh_project_files()
            self._finish("本地数据验收通过。未联网、未安装依赖、未运行脚本，文件未修改。")
            return
        self._append("本地数据未全部达标。")
        self._begin()

    def _begin(self) -> None:
        if self.interpreter_error:
            self._finish(self.interpreter_error + " 未安装依赖或运行脚本。")
            return
        if self.prepare is not None:
            self._step("准备项目解释器", self.prepare, self._prepared)
        else:
            self._install(0)

    def _step(self, title, task, done):
        if self.cancelled:
            self._finish("已取消，未继续执行后续步骤。")
            return
        if not self._valid():
            self._finish("工作区状态已变化，已停止后续步骤。")
            return
        self.phase = title
        self.status.setText(title + "…")
        self._append(title)
        self.host.async_call(task, done, self._failed)

    def _prepared(self, info: dict) -> None:
        if not info.get("virtual") or Path(info.get("python", "")) != Path(self.python):
            self._failed("解释器不属于此项目，未授权其他目标。")
            return
        self._install(0)

    def _install(self, index: int) -> None:
        packages = self.plan["packages"]
        if index < len(packages):
            package = packages[index]
            task = partial(module_manager.install_package, self.python, package,
                           confirmed=True, allow_shared=self.shared, refresh=False)
            self._step(f"安装 {index + 1}/{len(packages)}    {package}", task, lambda _: self._install(index + 1))
            return
        if packages and self._valid() and not self.cancelled:
            self.host.set_project_python(self.python)
            self.selected = self.python
        if self.plan["checks"]:
            task = partial(action_checks.baseline, self.folder, self.plan["checks"])
            self._step("记录运行前的输出文件状态", task, self._launch)
        else:
            self._launch({})

    def _launch(self, before: dict) -> None:
        self.before = before
        task = partial(self.engine.start, self.revision, self.plan["entry"], self.python,
                       timeout_seconds=self.timeout, desktop=True)
        self._step(f"启动 {self.plan['entry']}", task, self._started)

    def _started(self, identifier: str) -> None:
        self.run_id = identifier
        self.log = self.last_output or ""
        self.stop_button.setText("停止程序")
        if self.cancelled:
            self._stop()
        else:
            self.poll.start()
            self._poll()

    def _poll(self) -> None:
        if self.run_id:
            try:
                self._render(self.engine.get(self.run_id))
            except (ValueError, RuntimeError, OSError) as exc:
                self.poll.stop()
                self._failed(str(exc))

    def _render(self, result: dict) -> None:
        state = result["status"]
        text = result["stdout"]
        if result["stderr"]:
            text += "\n错误输出\n" + result["stderr"]
        snapshot = self.log + "\n" + text if text else self.log
        self.last_output = update_output(self.output, self.last_output, snapshot)
        if state == "running":
            waiting = "等待程序输出" if not text.strip() else "运行中"
            self.status.setText(f"{waiting}    ·    {result['elapsed_seconds']:.1f} 秒    ·    时限 {self.timeout} 秒")
            return
        self.poll.stop()
        self.run_id = ""
        self.stop_button.setEnabled(False)
        self._append(f"{result['message']}    退出码 {result['exit_code']}")
        self.host.refresh_project_files()
        if state != "succeeded" or self.cancelled:
            self._finish("已停止，未继续验收。" if self.cancelled else result["message"])
        elif self.plan["checks"]:
            task = partial(action_checks.verify_outputs, self.folder, self.plan["checks"], self.before,
                           reusable=self.reusable)
            self._step("检查输出文件", task, self._verified)
        else:
            self._finish("运行完成。未指定输出文件验收条件。")

    def _stop(self) -> None:
        self.cancelled = True
        self.check_stop.set()
        self.stop_button.setEnabled(False)
        if not self.run_id:
            self.status.setText("已请求取消。等待当前步骤结束后将停止。")
            return
        self.poll.stop()
        self.status.setText("正在停止程序及其子进程…")
        self.host.async_call(partial(self.engine.stop, self.run_id), self._stopped, self._stop_failed)

    def _stopped(self, result: dict) -> None:
        if result["status"] == "running":
            self.poll.start()
        self._render(result)

    def _stop_failed(self, message: str) -> None:
        self._append(message)
        self.stop_button.setEnabled(True)
        self.poll.start()

    def _verified(self, lines: list[str]) -> None:
        self._append("\n".join(lines))
        self._finish("运行完成，输出文件验收通过。")

    def _failed(self, message: str) -> None:
        self._finish(f"{self.phase}失败。{message[:600]}")

    def _finish(self, message: str) -> None:
        self.poll.stop()
        self.status.setText(message[:240])
        self._append(message)
        self.busy = False
        self.stop_button.setEnabled(False)
        self.close_button.setEnabled(True)
