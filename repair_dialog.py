"""Explicit online preview, per-file review, confirmation and backup recovery."""

from functools import partial
from pathlib import Path

from PyQt5.QtCore import Qt, QThreadPool, QUrl
from PyQt5.QtGui import QDesktopServices
from PyQt5.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from jobs import Scan
from modrinth import Modrinth
from repair_plan import LOADERS, check_selection, make_plan
from repairs import BACKUPS, apply_plan, restore_backup


def _text(text="", role="help"):
    label = QLabel(text)
    label.setTextFormat(Qt.PlainText)
    label.setObjectName(role)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return label


def _button(text, callback, primary=False):
    widget = QPushButton(text)
    widget.clicked.connect(callback)
    widget.setAutoDefault(False)
    widget.setCursor(Qt.PointingHandCursor)
    if primary:
        widget.setObjectName("primary")
    return widget


def _mib(size):
    return f"{size / (1024 * 1024):,.1f} MiB"


class RepairDialog(QDialog):
    def __init__(self, parent, folder, game="", loader="", restore=None):
        super().__init__(parent)
        self.folder = folder
        self.restore = restore
        self.plan = None
        self.changed = None
        self.backup = None
        self.busy = False
        self.boxes = []
        self.setWindowTitle("Restore backup" if restore else "Auto Fix")
        self.resize(840, 650)
        self.setMinimumSize(680, 510)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 20)
        layout.setSpacing(12)
        self.heading = _text("Auto Fix", "headline")
        layout.addWidget(self.heading)
        self.location = _text()
        layout.addWidget(self.location)
        self.pages = QStackedWidget()
        self.pages.addWidget(self.setup_page(game, loader))
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.NoFrame)
        self.pages.addWidget(self.scroll)
        layout.addWidget(self.pages, 1)
        self.status = _text("", "status")
        layout.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setFixedHeight(5)
        self.progress.hide()
        layout.addWidget(self.progress)
        self.approve = QCheckBox("Minecraft is closed and I approve the reviewed changes.")
        self.approve.toggled.connect(self.selection_changed)
        layout.addWidget(self.approve)
        row = QHBoxLayout()
        self.back = _button("Back", self.configure)
        self.open_backup = _button("Open backup folder", self.reveal)
        self.open_backup.hide()
        self.cancel = _button("Cancel", self.reject)
        self.action = _button("Preview fixes", self.advance, True)
        row.addWidget(self.back)
        row.addWidget(self.open_backup)
        row.addStretch()
        row.addWidget(self.cancel)
        row.addWidget(self.action)
        layout.addLayout(row)
        if restore:
            self.review_restore()
        else:
            self.configure()

    def setup_page(self, game, loader):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 6, 0, 6)
        layout.setSpacing(16)
        row = QHBoxLayout()
        self.path = QLineEdit()
        self.path.setReadOnly(True)
        row.addWidget(self.path)
        row.addWidget(_button("Browse…", self.browse))
        self.game = QLineEdit(game)
        self.game.setPlaceholderText("e.g. 1.20.1")
        self.loader = QComboBox()
        self.loader.addItem("Choose a loader", "")
        for code, display in zip(LOADERS, ["Fabric", "Forge", "NeoForge"]):
            self.loader.addItem(display, code)
        self.loader.setCurrentIndex(max(0, self.loader.findData(loader)))
        form = QFormLayout()
        form.setSpacing(12)
        form.addRow("Mods or instance folder", row)
        form.addRow("Minecraft version", self.game)
        form.addRow("Mod loader", self.loader)
        layout.addLayout(form)
        self.online = QCheckBox("Find matching releases and dependencies on Modrinth")
        self.online.setChecked(True)
        layout.addWidget(self.online)
        layout.addWidget(
            _text(
                "Online preview sends JAR hashes, game version, loader and project IDs to Modrinth. Logs and local paths stay on this computer."
            )
        )
        self.compatibility = QCheckBox("Find and generate compatibility patches")
        self.compatibility.setChecked(True)
        layout.addWidget(self.compatibility)
        layout.addWidget(
            _text(
                "Look for compatible versions and add-ons. For supported recipe and item tag conflicts, create a separate data-only JAR. Auto Fix leaves Java code and mixins untouched."
            )
        )
        layout.addWidget(
            _text(
                "Preview is read-only. You choose the changes before any JAR download. Auto Fix backs up all active mod JARs first. Back up your worlds separately before testing a changed modpack."
            )
        )
        layout.addStretch()
        return page

    def configure(self):
        self.plan = None
        self.pages.setCurrentIndex(0)
        self.heading.setText("Auto Fix")
        self.location.setText("Confirm the target instance and its Minecraft release.")
        self.path.setText(str(self.folder))
        self.approve.hide()
        self.back.hide()
        self.action.setText("Preview fixes")
        self.action.setEnabled(True)
        self.status.clear()

    def browse(self):
        folder = QFileDialog.getExistingDirectory(
            self, "Choose mods folder or instance", str(self.folder)
        )
        if folder:
            self.folder = Path(folder)
            self.path.setText(folder)
            self.game.clear()
            self.loader.setCurrentIndex(0)

    def advance(self):
        if self.busy:
            return
        if self.restore:
            if self.approve.isChecked():
                self.run(
                    partial(restore_backup, self.restore, confirmed=True),
                    self.completed,
                    "Checking original files…",
                )
        elif self.plan is None:
            if not self.game.text().strip() or not self.loader.currentData():
                self.status.setText("Enter your Minecraft release and select its mod loader.")
                return
            client = Modrinth() if self.online.isChecked() else None
            task = partial(
                make_plan,
                self.folder,
                self.game.text().strip(),
                self.loader.currentData(),
                client,
                compatibility=self.compatibility.isChecked(),
            )
            self.run(
                task,
                self.review,
                "Checking installed JARs and matching releases…"
                if client
                else "Checking local metadata…",
            )
        elif self.approve.isChecked() and self.selected():
            self.run(
                partial(apply_plan, self.plan, self.selected(), confirmed=True),
                self.completed,
                "Checking the approved changes…",
            )

    def run(self, task, callback, status):
        self.busy = True
        self.done_callback = callback
        self.status.setText(status)
        self.progress.show()
        for control in (self.pages, self.approve, self.back, self.action, self.cancel):
            control.setEnabled(False)
        worker = Scan(task, None if self.plan is None and not self.restore else self.status.setText)
        worker.signals.finished.connect(self.finished_job)
        QThreadPool.globalInstance().start(worker)

    def finished_job(self, result, error):
        self.busy = False
        self.progress.hide()
        for control in (self.pages, self.approve, self.back, self.action, self.cancel):
            control.setEnabled(True)
        if error:
            self.approve.setChecked(False)
            if not self.plan and not self.restore and self.online.isChecked():
                error += "  You can uncheck Modrinth to scan offline."
            self.status.setText(error)
            return
        self.done_callback(result)

    def review_page(self):
        self.pages.setCurrentIndex(1)
        self.approve.setChecked(False)
        self.approve.show()
        self.boxes.clear()
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 12, 4)
        layout.setSpacing(10)
        self.scroll.setWidget(page)
        return layout

    def review(self, plan):
        self.plan = plan
        self.back.show()
        self.heading.setText("Review fixes" if plan.changes else "No automatic fixes found")
        self.location.setText(f"Minecraft {plan.game}  ·  {plan.loader}  ·  {plan.folder}")
        layout = self.review_page()
        pair_count = sum(c.compatibility is not None for c in plan.changes)
        if pair_count:
            layout.addWidget(_text("Compatibility patches", "badge"))
        for change in plan.changes:
            if pair_count and not change.compatibility:
                layout.addWidget(_text("Other options", "badge"))
                pair_count = 0
            row = QHBoxLayout()
            row.setSpacing(10)
            check = QCheckBox(change.kind)
            check.setMinimumWidth(95)
            check.setChecked(change.kind not in {"Disable", "Generate"})
            self.boxes.append((check, change))
            check.toggled.connect(self.invalidate_approval)
            row.addWidget(check, alignment=Qt.AlignTop)
            details = QVBoxLayout()
            if change.compatibility:
                details.addWidget(_text("  +  ".join(change.compatibility.members), "filename"))
                details.addWidget(_text(change.label))
            else:
                details.addWidget(_text(change.label, "filename"))
            reason = change.reason
            if change.package:
                reason += f"   Modrinth {change.package.project}  ·  {_mib(change.package.size)}"
            elif change.compatibility:
                reason += "   Generated locally without a download."
            details.addWidget(_text(reason))
            row.addLayout(details, 1)
            layout.addLayout(row)
        if plan.notes:
            layout.addWidget(_text("Review manually", "filename"))
            for note in plan.notes:
                layout.addWidget(_text(note))
        if not plan.changes:
            layout.addWidget(
                _text(
                    "No supported changes matched this selection. Check the game version, loader and original crash report."
                )
            )
        layout.addStretch()
        self.approve.setVisible(bool(plan.changes))
        self.action.setText("Back up and apply")
        self.selection_changed()

    def review_restore(self):
        self.back.hide()
        self.heading.setText("Restore backup")
        self.location.setText(f"{self.restore.backup.name}  ·  {self.restore.folder}")
        layout = self.review_page()
        for name in sorted(self.restore.before):
            layout.addWidget(_text(f"Restore original  ·  {name}", "filename"))
        for name in sorted(self.restore.after.keys() - self.restore.before.keys()):
            layout.addWidget(_text(f"Remove added file  ·  {name}"))
        layout.addStretch()
        self.action.setText("Restore files")
        self.selection_changed()

    def selected(self):
        return [change for box, change in self.boxes if box.isChecked()]

    def invalidate_approval(self):
        self.approve.setChecked(False)
        self.selection_changed()

    def selection_changed(self):
        valid = False
        if self.restore:
            self.status.setText(
                "Restore checks for later edits before touching these files. Other files will be left alone."
            )
            valid = True
        elif self.plan:
            selected = self.selected()
            try:
                check_selection(self.plan, selected)
            except ValueError as error:
                self.status.setText(
                    ("Select the changes you want to apply." if not selected else str(error))
                    if self.plan.changes
                    else "No files changed."
                )
            else:
                size = sum(c.package.size for c in selected if c.package)
                self.status.setText(
                    f"{len(selected)} selected  ·  {_mib(size)} download  ·  {_mib(self.plan.size)} JAR backup\n"
                    f"Backup location   {self.plan.folder.parent / BACKUPS}"
                )
                valid = True
        self.action.setEnabled(valid and self.approve.isChecked() and not self.busy)

    def completed(self, result):
        self.pages.setCurrentIndex(1)
        self.changed = result if self.restore else self.plan.folder
        self.backup = self.restore.backup if self.restore else result
        self.heading.setText("Backup restored" if self.restore else "Changes applied")
        self.location.setText(str(self.changed))
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(_text("Backup location", "filename"))
        layout.addWidget(_text(str(self.backup)))
        layout.addWidget(
            _text(
                "The original files are back in place."
                if self.restore
                else "Scan results will refresh when you close this window. Test with a copy of your world. To undo, choose Restore backup and select this backup’s manifest.json."
            )
        )
        layout.addStretch()
        self.scroll.setWidget(page)
        self.status.setText("File verification complete.")
        self.approve.hide()
        self.back.hide()
        self.open_backup.show()
        self.action.hide()
        self.cancel.setText("Done")

    def reveal(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.backup)))

    def reject(self):
        if not self.busy:
            super().reject()

    def closeEvent(self, event):
        if self.busy:
            event.ignore()
        else:
            super().closeEvent(event)
