"""Minecraft Crash Detector desktop app."""

import os
import sys
from functools import partial
from pathlib import Path
from urllib.parse import urlencode

from PyQt5.QtCore import Qt, QThreadPool, QUrl, pyqtSignal
from PyQt5.QtGui import QDesktopServices, QIcon, QKeySequence
from PyQt5.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QShortcut,
    QStackedWidget,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from appearance import STYLE, artwork, report_html
from diagnostics import analyze_log, analyze_path
from jobs import Scan
from mod_scan import mod_directory, scan_mods
from repair_dialog import RepairDialog
from repairs import BACKUPS, read_restore
from reports import MAX_BYTES, inventory_report


def default_folder():
    if sys.platform == "darwin":
        folder = Path.home() / "Library/Application Support/minecraft"
    else:
        folder = Path(os.getenv("APPDATA") or Path.home()) / ".minecraft"
    return folder if os.path.isdir(folder) else Path.home()


def label(text="", style="help"):
    widget = QLabel(text)
    widget.setObjectName(style)
    widget.setTextFormat(Qt.PlainText)
    return widget


def button(text, callback, style=""):
    widget = QPushButton(text)
    widget.setObjectName(style)
    widget.setCursor(Qt.PointingHandCursor)
    widget.clicked.connect(callback)
    return widget


def check_folder(path):
    report = inventory_report(scan_mods(path))
    report.mods_folder = mod_directory(path).absolute()
    return report


class ScanPage(QWidget):
    check_mods = pyqtSignal(object)

    def __init__(self, mods=False):
        super().__init__()
        self.mods = mods
        self.report = None
        self.busy = False
        self.folder = default_folder()
        self.setAcceptDrops(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 20, 0, 0)
        layout.setSpacing(14)
        self.pages = QStackedWidget()
        self.pages.addWidget(self.start_page())
        self.pages.addWidget(self.results_page())
        self.status = label(style="status")
        self.status.setWordWrap(True)
        layout.addWidget(self.pages)
        layout.addWidget(self.status)
        self.reset()

    def start_page(self):
        panel = QFrame()
        panel.setObjectName("drop")
        layout = QVBoxLayout(panel)
        layout.setSpacing(12)
        layout.addStretch()
        icon = label()
        icon.setPixmap(artwork(128, self.mods))
        layout.addWidget(icon, alignment=Qt.AlignHCenter)
        title = "Drop your mods folder here" if self.mods else "Drop a crash report here"
        hint = (
            "Check JARs for duplicate IDs, missing dependencies and read errors."
            if self.mods
            else "Open a .txt report, a .log file or a Minecraft instance folder."
        )
        layout.addWidget(label(title, "headline"), alignment=Qt.AlignHCenter)
        layout.addWidget(label(hint), alignment=Qt.AlignHCenter)
        layout.addSpacing(12)
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addStretch()
        if self.mods:
            row.addWidget(button("Choose mods folder", self.pick_folder, "primary"))
        else:
            row.addWidget(button("Open report", self.pick_file, "primary"))
            row.addWidget(button("Paste log", self.paste))
            row.addWidget(button("Choose folder", self.pick_folder))
        row.addStretch()
        layout.addLayout(row)
        layout.addStretch()
        return panel

    def results_page(self):
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        self.viewer = QTextBrowser()
        self.viewer.setAcceptDrops(False)
        self.viewer.setOpenLinks(False)
        self.viewer.document().setDocumentMargin(14)
        layout.addWidget(self.viewer)
        actions = QHBoxLayout()
        actions.addWidget(button("←  New scan", self.reset, "back"))
        actions.addStretch()
        self.related = button("Check mods", self.open_mods)
        actions.addWidget(self.related)
        self.search = button("Search GitHub", self.search_issues)
        actions.addWidget(self.search)
        actions.addWidget(button("Save as…", self.save))
        actions.addWidget(button("Copy report", self.copy, "primary"))
        layout.addLayout(actions)
        return panel

    def reset(self):
        self.pages.setCurrentIndex(0)
        self.report = None
        self.viewer.clear()
        self.status.setText(
            "Choose an instance or its mods folder. Scans are read-only."
            if self.mods
            else "Folder scans use the newest crash report or latest.log.    Ctrl+O opens a file.    Ctrl+V pastes a log."
        )

    def pick_file(self):
        if self.busy:
            return
        if self.mods:
            self.pick_folder()
            return
        filename, _ = QFileDialog.getOpenFileName(
            self, "Open Minecraft log", str(self.folder), "Minecraft logs (*.log *.txt)"
        )
        if filename:
            self.scan_path(Path(filename))

    def pick_folder(self):
        folder = QFileDialog.getExistingDirectory(
            self,
            "Select mods folder or instance" if self.mods else "Select Minecraft instance",
            str(self.folder),
        )
        if folder:
            self.scan_path(Path(folder))

    def scan_path(self, path):
        if self.busy:
            return
        self.folder = path
        if path.suffix.lower() in {".log", ".txt"}:
            self.folder = path.parent
        self.start(partial(check_folder if self.mods else analyze_path, path))

    def paste(self):
        if self.mods or self.busy:
            return
        text = QApplication.clipboard().text()
        if len(text) > MAX_BYTES:
            self.status.setText("Clipboard text is too large. Open the log as a file instead.")
            return
        self.start(partial(analyze_log, text))

    def start(self, task):
        if self.busy:
            return
        self.busy = True
        self.pages.setEnabled(False)
        self.status.setText("Reading mod metadata…" if self.mods else "Analyzing crash evidence…")
        worker = Scan(task)
        worker.signals.finished.connect(self.finish)
        QThreadPool.globalInstance().start(worker)

    def finish(self, report, error):
        self.busy = False
        self.pages.setEnabled(True)
        if error:
            self.reset()
            self.status.setText(error)
            return
        self.report = report
        self.viewer.setHtml(report_html(report))
        self.viewer.verticalScrollBar().setValue(0)
        self.search.setVisible(bool(report.search))
        self.related.setVisible(not self.mods and report.mods_folder is not None)
        self.pages.setCurrentIndex(1)
        self.status.setText(
            "Review filenames, coordinates and error details before sharing your report."
        )

    def open_mods(self):
        if self.report and self.report.mods_folder:
            self.check_mods.emit(self.report.mods_folder)

    def copy(self):
        if self.report:
            QApplication.clipboard().setText(self.report.as_text())
            self.status.setText("Report copied to the clipboard.")

    def save(self):
        if not self.report or self.busy:
            return
        filename, _ = QFileDialog.getSaveFileName(
            self, "Save report", "minecraft-diagnosis.txt", "Text (*.txt)"
        )
        if filename:
            try:
                Path(filename).write_text(self.report.as_text() + "\n", encoding="utf-8")
            except OSError as error:
                self.status.setText(f"Could not save the report. {error}")
            else:
                self.status.setText(f"Saved {Path(filename).name}")

    def search_issues(self):
        if not self.report or not self.report.search:
            return
        query, accepted = QInputDialog.getText(
            self,
            "Search GitHub issues",
            "Review the search terms before opening GitHub in your browser.",
            text=self.report.search,
        )
        if accepted and query.strip():
            url = "https://github.com/search?" + urlencode({"type": "issues", "q": query.strip()})
            if not QDesktopServices.openUrl(QUrl(url)):
                self.status.setText("Could not open the browser.")

    def dragEnterEvent(self, event):
        urls = event.mimeData().urls()
        if not self.busy and len(urls) == 1 and urls[0].isLocalFile():
            event.acceptProposedAction()

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        if not self.busy and len(urls) == 1 and urls[0].isLocalFile():
            self.scan_path(Path(urls[0].toLocalFile()))
            event.acceptProposedAction()


class CrashDetector(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Minecraft Crash Detector")
        mark = artwork(36, logo=True)
        self.setWindowIcon(QIcon(mark))
        self.resize(940, 690)
        self.setMinimumSize(660, 510)
        self.setStyleSheet(STYLE)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 22, 28, 18)
        layout.setSpacing(14)

        header = QHBoxLayout()
        icon = label()
        icon.setPixmap(mark)
        header.addWidget(icon)
        header.addWidget(label("Minecraft Crash Detector", "brand"))
        header.addStretch()
        self.last_backup = None
        header.addWidget(button("Restore backup", self.restore_files))
        header.addWidget(button("Auto Fix", self.auto_fix, "primary"))
        layout.addLayout(header)

        self.tabs = QTabWidget()
        self.log_tab = ScanPage()
        self.mods_tab = ScanPage(mods=True)
        self.tabs.addTab(self.log_tab, "Crash analysis")
        self.tabs.addTab(self.mods_tab, "Mod checker")
        self.log_tab.check_mods.connect(self.check_instance)
        layout.addWidget(self.tabs)
        for key, method in [
            (QKeySequence.Open, "pick_file"),
            (QKeySequence.Paste, "paste"),
            (QKeySequence.Save, "save"),
        ]:
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.activated.connect(
                lambda name=method: getattr(self.tabs.currentWidget(), name)()
            )

    def ready_for_repair(self):
        if self.log_tab.busy or self.mods_tab.busy:
            self.tabs.currentWidget().status.setText("Wait for the current scan to finish.")
            return False
        return True

    def auto_fix(self):
        if not self.ready_for_repair():
            return
        page = self.tabs.currentWidget()
        folder = page.report.mods_folder if page.report else None
        if not folder:
            choice = QFileDialog.getExistingDirectory(
                self, "Choose mods folder or instance", str(page.folder)
            )
            if not choice:
                return
            folder = Path(choice)
        log = self.log_tab.report
        facts = (
            dict(log.facts) if log and (page is self.log_tab or log.mods_folder == folder) else {}
        )
        loader = facts.get("Loader", "").partition(" ")[0].lower()
        self.show_repair(RepairDialog(self, folder, facts.get("Minecraft", ""), loader))

    def restore_files(self):
        if not self.ready_for_repair():
            return
        page = self.tabs.currentWidget()
        folder = (page.report.mods_folder if page.report else None) or page.folder
        start = self.last_backup or folder.parent / BACKUPS
        selected, _ = QFileDialog.getOpenFileName(
            self, "Choose a dated backup manifest", str(start), "Backup (manifest.json)"
        )
        if not selected:
            return
        try:
            restore = read_restore(Path(selected).parent)
        except (OSError, ValueError, TypeError) as error:
            warning = QMessageBox(self)
            warning.setTextFormat(Qt.PlainText)
            warning.setWindowTitle("Cannot restore backup")
            warning.setText(str(error))
            warning.exec_()
            return
        self.show_repair(RepairDialog(self, restore.folder, restore=restore))

    def show_repair(self, dialog):
        dialog.exec_()
        if dialog.changed:
            self.last_backup = dialog.backup
            self.check_instance(dialog.changed)
        dialog.deleteLater()

    def check_instance(self, folder):
        self.tabs.setCurrentWidget(self.mods_tab)
        self.mods_tab.scan_path(folder)


if __name__ == "__main__":
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling)
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    window = CrashDetector()
    window.show()
    if len(sys.argv) == 2:
        window.log_tab.scan_path(Path(sys.argv[1]))
    sys.exit(app.exec_())
