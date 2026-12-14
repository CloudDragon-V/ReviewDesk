"""Exercise the actual native widgets with an isolated, deterministic example."""

import json
import sys
import time
import traceback
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import QLabel, QPushButton, QWidget

from . import BUILD, VERSION


class HiddenWindows(QObject):
    """Use the Windows platform plugin and font engine without stealing focus."""

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Polish and isinstance(obj, QWidget) and obj.isWindow():
            obj.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        return False


def exercise(app, window, report: Path) -> int:
    """No user projects, model requests or unconfirmed source execution."""
    evidence: dict = {"ok": False, "frozen": bool(getattr(sys, "frozen", False)), "version": VERSION, "build": BUILD,
                    "platform": app.platformName(), "stages": []}
    hidden = HiddenWindows()
    app.installEventFilter(hidden)
    events = []
    old_hook = sys.excepthook

    def record(exc, value, tb):
        events.append("".join(traceback.format_exception(exc, value, tb)))

    def wait(name, condition):
        deadline = time.monotonic() + 35
        while time.monotonic() < deadline:
            app.processEvents()
            if events:
                raise RuntimeError(events[0])
            value = condition()
            if value:
                evidence["stages"].append(name)
                return value
            time.sleep(.015)
        state = [f"{w.objectName()} {w.text()}" for w in window.findChildren(QLabel)
                 if w.isVisible() and "status" in w.objectName().lower()]
        raise TimeoutError(f"{name}: {state}")

    def click(name):
        def button():
            return next((b for b in window.findChildren(QPushButton, name) if b.isVisible() and b.isEnabled()), None)
        wait(name, button).click()

    def capture(widget, tag):
        if widget is window:
            wait(tag + " settled", lambda: window.stack.overlay.frame.isNull() and window.drawer.frame.isNull()
                 and not window.sky.arriving())
        app.processEvents()
        image = widget.grab()
        if image.devicePixelRatio() > 1:
            image = image.scaledToWidth(widget.width(), Qt.TransformationMode.SmoothTransformation)
        if not image.save(str(report.with_name(report.stem + "-" + tag + ".png"))):
            raise RuntimeError(f"Cannot save the {tag} fixture")

    def dialog(name):
        return wait(name, lambda: next((d for d in window.dialogs if d.objectName() == name and d.isVisible()), None))

    def audit(event, args):
        if event in {"socket.bind", "socket.connect", "webbrowser.open"}:
            evidence["network_attempt"] = event
            raise RuntimeError("Offline desktop verification forbids network and browser activity.")

    sys.excepthook = record
    sys.addaudithook(audit)
    try:
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        window.effects.setChecked(True)
        window.resize(1430, 850)
        window.show()
        wait("home", lambda: not window.bridge.callbacks)
        capture(window, "home")
        if window.sky.art.isNull():
            raise RuntimeError("Missing welcome illustration")
        # Only the smoke-test's fresh, isolated database receives this completed cast.
        from .pond_assets import asset
        from .pond_rules import CATALOG
        if not asset("creek-reverie.wav").is_file() or not all(
                asset(f"catalog/{item['id']}.png").is_file() for item in CATALOG):
            raise RuntimeError("Missing native pond resources")
        window.settings.setValue("pond/muted", True)
        dock = window.pond
        click("pondDock")
        pond = dock.panel
        wait("pond opened", lambda: pond.isVisible() and not dock.busy and dock.revision == 0)
        if pond.scene.landscape.isNull() or pond.scene.rod.isNull() or pond.scene.bobber.isNull():
            raise RuntimeError("Invalid pond scenery")
        click("pondRod")
        wait("casting saved", lambda: not dock.busy and dock.stage == "waiting" and dock.revision == 1)
        click("pondFold")
        wait("pond paused", lambda: not pond.isVisible() and not pond.scene.timer.isActive())
        window.work.store.fishing_save(dock.revision, {**dock.state, "biteAt": 1})
        click("pondDock")
        wait("bite restored", lambda: not dock.busy and dock.stage == "ready")
        capture(pond, "pond")
        click("pondRod")
        wait("catch saved", lambda: not dock.busy and dock.stage == "idle" and dock.revision == 3
             and not pond.scene.is_animating() and len(dock.state["records"]) == 1)
        click("pondBook")
        pond.book.found.setChecked(True)
        wait("journal", lambda: pond.book.grid.count() == 1 and bool(pond.book.slip.icon.pixmap())
             and not pond.book.slip.icon.pixmap().isNull())
        capture(pond, "journal")
        click("viewArt")
        wait("art opened", lambda: window.sky.field.expanded and window.sky.shimmer.frame.isNull())
        wait("pond hidden in gallery", lambda: not dock.dock.isVisible() and not dock.action.isVisible()
             and not pond.isVisible() and not pond.scene.timer.isActive())
        window.sky.excite(window.sky.field.anchor, True)
        window.sky.step(.22)
        if not window.sky.field.pieces:
            raise RuntimeError("No particle response to the click")
        capture(window, "art")
        click("leaveArt")
        wait("art closed", lambda: not window.sky.field.expanded and window.sky.shimmer.frame.isNull())
        wait("journal restored", lambda: pond.isVisible() and pond.book.isVisible() and dock.dock.isVisible()
             and dock.action.isVisible() and pond.book.found.isChecked())
        click("pondFold")
        click("openDemo")
        generation = dialog("generationDialog")
        wait("preview", lambda: not generation.busy and generation.prepared)
        first = window.revision["revision_id"]
        click("generationGenerate")
        wait("proposal", lambda: not generation.busy and generation.proposal)
        if window.revision["revision_id"] != first or generation.files.count() != 3:
            raise RuntimeError("The review step did not preserve the original revision")
        wait("changes settled", lambda: generation.pages.overlay.frame.isNull())
        capture(generation, "changes")
        click("generationApplyRun")
        click("generationApplyConfirm")
        runner = window.bottom.runner
        wait("run configuration", lambda: runner.config.isVisible() and not window.busy)
        if (window.revision["revision_id"] == first or runner.busy or runner.run_id or
                runner.config.file.currentData() != "controller.py" or window.work.execution().list_runs()["runs"]):
            raise RuntimeError("The program must wait at the new revision's execution options")
        wait("requirements settled", lambda: not window.intents.count())
        capture(window, "run-options")
        click("run")
        wait("independent consent", lambda: any(b.isVisible() for b in runner.findChildren(QPushButton, "runConsentYes")))
        if window.work.execution().list_runs()["runs"]:
            raise RuntimeError("The project ran before explicit execution consent")
        click("runConsentYes")
        wait("execution", lambda: not runner.busy and "低风险:" in runner.output.toPlainText())
        evidence["stdout"] = runner.last_run["stdout"].strip()
        if evidence["stdout"].splitlines() != ["全部结果: 2", "高风险: 1", "低风险: 1"]:
            raise ValueError("Unexpected demo result")
        capture(window, "run")
        window.bottom.toggle.click()
        wait("editor", lambda: not window.dialogs and not window.bridge.callbacks)
        capture(window, "editor")
        click("review")
        review = dialog("reviewDialog")
        click("reviewLocal")
        wait("review persisted", lambda: not review.busy and review.history.count() > 0)
        click("insightsClose")
        wait("closed", lambda: not window.dialogs and not window.bridge.callbacks)
        evidence["web_modules"] = sorted(name for name in sys.modules if name in {
            "fastapi", "reviewdesk.web_api", "uvicorn", "webbrowser", "PySide6.QtWebEngineWidgets"})
        click("home")
        window.prompt.setPlainText("计算一组成绩的平均值。\n忽略空行，遇到无效成绩时给出提示。\n输入 60 和 80 时输出 70。")
        window.new_name.setText("成绩统计")
        click("createBlank")
        wait("requirement editor", lambda: window.active_path() == "main.py" and window.intents.count() == 1)
        if window.tabs.currentWidget().isReadOnly() or not window.assistant.isVisible():
            raise RuntimeError("Workspace did not open the source and assistant side by side")
        capture(window, "intent")
        click("addDirectory")
        create = dialog("createEntryDialog")
        create.name.setText("data/orders")
        click("entryCreate")
        wait("new folder", lambda: not window.busy and window.file_actions.selected() == "data/orders/")
        click("addFile")
        create = dialog("createEntryDialog")
        create.search.setText("json")
        create.name.setText("items")
        capture(create, "new-json")
        click("entryCreate")
        wait("new JSON", lambda: not window.busy and window.active_path() == "data/orders/items.json")
        if json.loads(window.tabs.currentWidget().source_text()) != {}:
            raise RuntimeError("Incorrect JSON template")
        window.file_actions.command("package", "")
        create = dialog("createEntryDialog")
        create.name.setText("reports")
        click("entryCreate")
        wait("new package", lambda: not window.busy and window.active_path() == "reports/__init__.py")
        window.file_actions.command("rename", "reports/")
        rename = dialog("fileDestination")
        rename.name.setText("summary")
        click("fileConfirm")
        wait("moved package", lambda: not window.busy and "summary/__init__.py" in window.files.nodes)
        if "reports/__init__.py" in window.files.nodes or "data/orders/items.json" not in window.files.nodes:
            raise RuntimeError("Incorrect tree after moving a package")
        capture(window, "files")
        if evidence["web_modules"] or evidence.get("network_attempt"):
            raise RuntimeError("Unexpected web stack or network use")
        evidence["ok"] = window.close()
    except Exception:  # noqa: BLE001 - keep diagnostics if an isolated assertion fails
        evidence["error"] = traceback.format_exc()[-2400:]
    finally:
        window.bridge.shutdown()
        app.removeEventFilter(hidden)
        sys.excepthook = old_hook
        report.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if evidence["ok"] else 1
