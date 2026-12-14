"""Shared palette across native windows, popups, menus and syntax tools."""

from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication


def style(app: QApplication) -> None:
    app.setStyle("Fusion")
    app.setFont(QFont("Microsoft YaHei UI", 10))
    palette = app.palette()
    for role, color in {
        "Window": "#0b1124", "WindowText": "#edf4ff", "Base": "#0b1124", "Text": "#e7efff",
        "AlternateBase": "#101a32", "Button": "#182747", "ButtonText": "#e1eaff",
        "Highlight": "#264d77", "HighlightedText": "#ffffff", "PlaceholderText": "#8697b8",
        "ToolTipBase": "#16203a", "ToolTipText": "#f3f7ff", "Link": "#41edff", "LinkVisited": "#c498ff",
        "Light": "#354768", "Midlight": "#29395b", "Mid": "#253453", "Dark": "#14203a",
        "Shadow": "#050818", "BrightText": "#ffffff", "Accent": "#41edff",
    }.items():
        palette.setColor(getattr(QPalette.ColorRole, role), QColor(color))
    for role in ("WindowText", "ButtonText", "Text"):
        palette.setColor(QPalette.ColorGroup.Disabled, getattr(QPalette.ColorRole, role), QColor("#7889a9"))
    app.setPalette(palette)
    app.setStyleSheet(GLOBAL + WORKSPACE + WELCOME)


GLOBAL = """
QMainWindow, QDialog, QMessageBox {background:#0b1124;}
QMenuBar {background:#080d1d; padding:3px 7px; color:#b3c3e1; border-bottom:1px solid #202b47;}
QMenuBar::item {padding:4px 12px; border-radius:4px;}
QMenuBar::item:selected, QMenu::item:selected {background:#1b3050; color:#62edfc;}
QMenu {background:#101a32; border:1px solid #324462; padding:5px; color:#dfe9ff;}
QMenu::item {padding:7px 26px 7px 18px; border-radius:5px;}
QMenu::item:disabled {color:#70819e;}
QMenu::separator {background:#2c3957; height:1px; margin:4px;}
QToolTip {color:#eaf7ff; background:#142440; padding:6px 8px; border:1px solid #33557a;}
QDialog QLabel {color:#d9e6ff;}
QLabel[kind="heading"] {color:#eef6ff; font-size:17px; font-weight:650;}
QLabel[kind="muted"] {color:#99adcd;}
QLabel[kind="tag"] {color:#41edff; font-weight:600;}
QPushButton {color:#d8e6ff; background:#15213d; border:1px solid #2a4161;
             padding:6px 11px; border-radius:7px;}
QPushButton:hover {color:#e9fcff; background:#1b3450; border-color:#337890;}
QPushButton:focus {border-color:#6ed7f4;}
QPushButton:pressed, QPushButton:checked {background:#1b425c; color:#65efff; border-color:#37bdd9;}
QPushButton[role="primary"], QPushButton#generate, QPushButton#openFolder {
    background:qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #85f0d4, stop:1 #a199ff);
    color:#060f21; border:1px solid #7be9ff; font-weight:700;}
QPushButton[role="primary"]:hover, QPushButton#generate:hover, QPushButton#openFolder:hover {
    background:qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #97fffa,stop:1 #80c4ff); color:#060d20;}
QPushButton[role="danger"] {background:#33182e; color:#ff95b0; border-color:#7d3854;}
QPushButton:disabled, QPushButton[role="primary"]:disabled, QPushButton#generate:disabled,
QPushButton#actions:disabled, QPushButton#openFolder:disabled {color:#798aad; background:#111b31; border:1px solid #223251;}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {background:#0a1124; color:#deebff;
    padding:6px; border-radius:6px; border:1px solid #2b3d5e; selection-background-color:#2a517e;}
QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus, QTextEdit:focus {border-color:#38bad3;}
QToolButton#tabDismiss {color:#90a7c9; background:transparent; border:0; padding:0; font-size:17px;}
QToolButton#tabDismiss:hover {color:#ff8ac8; background:#42223e; border-radius:4px;}
QComboBox QAbstractItemView {background:#121e39; color:#e1edff; border:1px solid #37496d;
    selection-background-color:#244568; selection-color:#6aeffc;}
QCheckBox, QRadioButton {color:#d5e4fd; spacing:6px;}
QCheckBox:disabled, QRadioButton:disabled {color:#7387af;}
QCheckBox::indicator, QTreeView::indicator, QTableView::indicator, QListView::indicator {
    width:14px; height:14px; background:#0d1a33; border:1px solid #6b85ad; border-radius:4px;}
QCheckBox::indicator:hover, QTreeView::indicator:hover, QTableView::indicator:hover, QListView::indicator:hover {
    border-color:#41edff; background:#193650;}
QCheckBox::indicator:checked, QTreeView::indicator:checked, QTableView::indicator:checked, QListView::indicator:checked {
    width:10px; height:10px; background:#4ef8ff; border:3px solid #27608a; border-radius:4px;}
QCheckBox::indicator:disabled {background:#253049; border-color:#344366;}
QCheckBox::indicator:checked:disabled {background:#82a5ba; border-color:#395972;}
QSpinBox::up-button, QDoubleSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::down-button {
    width:23px; height:15px; subcontrol-origin:border;}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow, QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {
    width:12px; height:9px;}
#revisions {font-size:12px;}
QTableView, QTreeView, QListView, QTextEdit, QPlainTextEdit {background:#0a1124; color:#dceaff;
    selection-background-color:#294675; selection-color:#fbfdff;
    border:1px solid #253655; border-radius:6px; gridline-color:#20304b; outline:0;}
QListView::item, QTreeView::item {padding:5px 4px;}
QListView::item:selected, QTreeView::item:selected, QTableView::item:selected {background:#213d64; color:#99f7ff;}
QHeaderView::section, QTableCornerButton::section {background:#162641; padding:5px; border:0;
    border-right:1px solid #273854; color:#b5c9e9;}
QTabWidget::pane {border:1px solid #283754; background:#0e152b;}
QTabBar::tab {background:#101934; padding:8px 12px; color:#a4b6d2; border-bottom:2px solid transparent;}
QTabBar::tab:hover {background:#182744; color:#dcf6ff;}
QTabBar::tab:selected {background:#152643; color:#71f6ff; border-bottom:2px solid #9eaeff;}
QSplitter::handle {background:#222f4b;}
QSplitter::handle:hover {background:#447c9a;}
QStatusBar {background:#080d1d; color:#9fb2d4; font-size:12px; border-top:1px solid #213050; padding:2px 7px;}
QStatusBar::item {border:0;}
QStatusBar QLabel {color:#9fb2d4; font-family:Consolas,'Microsoft YaHei UI';}
QStatusBar #taskCount {color:#5cedff;}
QScrollBar:vertical {width:10px; background:#0c1428; margin:0;}
QScrollBar:horizontal {height:10px; background:#0c1428; margin:0;}
QScrollBar::handle:vertical {background:#34476a; min-height:26px; border-radius:4px; margin:1px;}
QScrollBar::handle:horizontal {background:#34476a; min-width:26px; border-radius:4px; margin:1px;}
QScrollBar::handle:hover {background:#526f9a;}
QScrollBar::add-page, QScrollBar::sub-page {background:transparent;}
QScrollBar::add-line, QScrollBar::sub-line {width:0; height:0;}
QProgressBar {background:#14213a; border:0; color:#f2f5ff; text-align:center;}
QProgressBar::chunk {background:#386dba;}
QGroupBox {border:1px solid #283a59; margin-top:8px; border-radius:6px; padding:8px;}
QGroupBox::title {subcontrol-origin:margin; padding:0 5px; color:#cbdcff;}
"""


WORKSPACE = """
#workspace, #homePage {background:#080d1d;}
#source, #centerStage {background:#0e152b;}
#activityRail {background:#080d1d; border-right:1px solid #1c2844;}
#sidebar, #rail {background:#0d162b; border-right:1px solid #23304c;}
#rail QListWidget, #sidebar QListWidget, #sidebar QTreeWidget {background:transparent; border:0; outline:0;}
#rail QListWidget::item, #sidebar QListWidget::item {
    padding:6px 4px; border-radius:5px; color:#c5d4ed; border:1px solid transparent;}
#rail QListWidget::item:hover, #sidebar QListWidget::item:hover, #sidebar QTreeWidget::item:hover {background:#172746;}
#rail QListWidget::item:selected, #sidebar QListWidget::item:selected, #sidebar QTreeWidget::item:selected {
    background:#11314b; border-color:#245775; color:#7df6ff;}
#sidebar #fileList {font-size:13px; color:#d3def3; show-decoration-selected:0;}
#sidebar #fileList::item {padding:3px; border-radius:4px;}
#sidebar #fileList::item:selected {background:#284668; color:#f0f6ff;}
#sidebar #fileList::item:hover:!selected {background:#172746;}
#sidebar #locateFile, #sidebar #collapseTree {padding:0; font-size:17px; background:transparent; border:none;}
#sidebar #locateFile:hover, #sidebar #collapseTree:hover {background:#263955; color:#84eddb;}
#projectPython {padding:2px 9px; color:#b9d7fa; background:#172a43; font-size:12px; border-radius:5px;}
#projectPython:hover {background:#284663; color:#8bfbdb;}
#sidebar #fileList::branch {background:#0d162b;}
#actions {background:#0d162c; border-bottom:1px solid #243554;}
#actions QPushButton {padding:6px 10px; font-size:12px;}
#actions QPushButton#guided {color:#d4c2ff; background:#281d50; border-color:#594599;}
#actions QPushButton#run {color:#61f9c2; background:#0a3036; border-color:#195954;}
#actions QPushButton#toggleAssistant {color:#7eeeff; background:#102d46; border-color:#205973;}
#actions QPushButton#run:disabled, #actions QPushButton#guided:disabled {color:#8190af; border-color:#263752; background:#121b30;}
#sidebar #home, #sidebar #addFile, #sidebar #addDirectory, #sidebar #attachFiles, #newTab {background:transparent; border:0; color:#9cb0d2;}
#sidebar #addDirectory, #sidebar #attachFiles, #sidebar #addFile {padding:5px; min-width:17px;}
#sidebar #home:hover, #sidebar #addFile:hover, #sidebar #addDirectory:hover, #sidebar #attachFiles:hover, #newTab:hover {color:#66f4ff; background:#172643;}
#sidebar #openMemory {background:#1c2043; color:#c0b7ff; border-color:#393976;}

#fileTarget {color:#8fa3c5; font-size:11px; padding:2px;}
#editorTabs::pane, #codeEditor {background:#0e152b; color:#edf4ff; border:0;}
#editorTabs QTabBar::tab {padding:8px 13px; margin-right:2px; background:#0a1226; color:#98adce; border-bottom:2px solid transparent;}
#editorTabs QTabBar::tab:selected {background:#122440; color:#dffaff; border-bottom:2px solid transparent;}
#editorTabs QToolButton {background:#14223d; border:0;}
#searchBar {background:#121c35;}
"""


WELCOME = """
QMenuBar[day="true"] {background:#f9fcff; color:#405376; border-color:#e4eaf5;}
QMenuBar[day="true"]::item:selected {background:#dde6fb; color:#364b83;}
QStatusBar[day="true"] {background:#f7fbff; color:#4f6483; border-color:#e4eaf5;}
QStatusBar[day="true"] QLabel { color:#495d88; }
#brand {font-family:"Segoe UI"; font-size:21px; font-weight:700; color:#1f3052;}
#lead {font-size:15px; color:#475d7f; padding-left:2px;}
#neonSky QPushButton {color:#3e5074; padding:7px 10px; text-align:center; border-radius:10px;
    font-size:13px; font-weight:500; background:rgba(255,255,255,130); border:1px solid rgba(142,156,196,71);}
#neonSky QPushButton:hover, #neonSky QPushButton:focus {color:#344187; background:#f6faff;
    border:1px solid rgba(128,142,209,165);}
#neonSky QPushButton:pressed {background:#e7ebff;}
#neonSky #recentButton, #neonSky #homeSettings, #neonSky #particleChoice {
    background:transparent; border-color:transparent; padding:7px; font-size:13px;}
#neonSky #recentButton:hover, #neonSky #homeSettings:hover, #neonSky #particleChoice:hover {
    background:rgba(255,255,255,201); border-color:#d9dff3;}
#neonSky #openDemo {color:#5b4a90; background:rgba(250,248,255,177); border-color:rgba(133,121,191,70);}
#neonSky #openDemo:hover {background:#f1ebff; border-color:#b9abed;}
#neonSky QPushButton:disabled, #neonSky #openFolder:disabled {color:#8b97af; background:#eff3fc; border-color:#d9e1f3;}
#neonSky #particleChoice:disabled {color:#8695af;}
#neonSky #homeEffects {font-size:13px;}
#neonSky #divider {background:rgba(123,143,190,56);}
#neonSky #newName, #neonSky #newIntent {padding:3px 0; background:transparent; border:0; color:#1c294a;
    selection-background-color:#c9d7fb; selection-color:#263e85; font-size:15px; placeholder-text-color:#697893;}
#neonSky #newIntent {font-size:16px;}
#homeFile {color:#575a95; font-family:Consolas; font-size:14px;}
#neonSky #createBlank {background:transparent; color:#3c4d79; padding:9px; border-color:#d7e0f1; font-size:14px;}
#neonSky #createBlank:hover {background:#e9ecff;}
#neonSky #createPreview {color:white; padding:10px 17px; font-size:14px; font-weight:600; border:0;
    background:qlineargradient(x1:0,y1:0,x2:1,y2:.3,stop:0 #3a65b9,stop:.52 #6053bf,stop:1 #8b51ae);}
#neonSky #createPreview:hover {background:qlineargradient(x1:0,y1:0,x2:1,y2:.3,stop:0 #4278cf,
    stop:.6 #6b63d7,stop:1 #a051ae);}
#neonSky #createPreview:pressed {background:#5545aa;}
#neonSky #createPreview:disabled {background:#9a9dc9;}
#neonSky #createBlank:focus, #neonSky #openDemo:focus, #neonSky #createPreview:focus,
#neonSky #recentButton:focus, #neonSky #homeSettings:focus, #neonSky #particleChoice:focus {border:1px solid #536fbc;}
#recentMenu, #particleMenu {background:#fbfdff; color:#344e88; padding:5px; border:1px solid #cfdbf2;}
#particleMenu::item:selected {background:#e8efff; color:#355aa0;}
#recentProjects {background:#fbfdff; border:0; color:#233556;}
#recentProjects::item {padding:9px; border-radius:6px; color:#394769;}
#recentProjects::item:selected, #recentProjects::item:hover {background:#e0e9ff; color:#253d81;}
#recentProjects::item:disabled {color:#6b7d9d;}
#neonSky QScrollBar:vertical, #recentProjects QScrollBar:vertical {background:transparent;}
#neonSky QScrollBar::handle:vertical, #recentProjects QScrollBar::handle:vertical {background:#abbede;}
"""
