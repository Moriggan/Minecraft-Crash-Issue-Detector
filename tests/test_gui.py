import os
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PyQt5.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PyQt5.QtGui import QDragEnterEvent, QDropEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication
from test_compatibility import tag_pair

from crash_analyzer import CrashDetector
from repair_dialog import RepairDialog
from repairs import BACKUPS, read_restore


class WindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = CrashDetector()
        self.window.show()
        self.addCleanup(self.window.close)
        self.page = self.window.log_tab
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        # Backups are siblings of the selected folder. Keep both inside the fixture.
        self.folder = Path(directory.name) / "instance"
        self.folder.mkdir()

    def wait_for_scan(self, page):
        deadline = time.monotonic() + 5
        while page.busy and time.monotonic() < deadline:
            QTest.qWait(10)
        self.assertFalse(page.busy)
        self.assertTrue(page.pages.isEnabled())

    def test_generate_is_opt_in_and_rechecks_approval(self):
        tag_pair(self.folder)
        dialog = RepairDialog(self.window, self.folder, "1.20.1", "forge")
        dialog.show()
        self.addCleanup(dialog.close)
        dialog.online.setChecked(False)
        self.assertTrue(dialog.compatibility.isChecked())
        dialog.action.click()
        self.wait_for_scan(dialog)
        ((box, change),) = dialog.boxes
        self.assertEqual(box.text(), "Generate")
        self.assertFalse(dialog.selected())
        self.assertFalse(dialog.action.isEnabled())
        box.click()
        dialog.approve.click()
        self.assertTrue(dialog.action.isEnabled())
        box.click()
        self.assertFalse(dialog.approve.isChecked())
        self.assertFalse(dialog.action.isEnabled())
        self.assertFalse((self.folder / change.target).exists())
        box.click()
        dialog.approve.click()
        dialog.action.click()
        self.wait_for_scan(dialog)
        self.assertTrue((self.folder / change.target).is_file())
        self.assertTrue((dialog.backup / "originals" / "ore.jar").is_file())

    def test_paste_copy_save_and_escape(self):
        with patch("crash_analyzer.QApplication.clipboard") as clipboard:
            clipboard.return_value.text.return_value = (
                'java.lang.VerifyError: <img src="file:///invalid">'
            )
            self.page.paste()
            self.wait_for_scan(self.page)
            self.assertIn("<img", self.page.viewer.toPlainText())
            self.page.copy()
            clipboard.return_value.setText.assert_called_once_with(self.page.report.as_text())
        path = self.folder / "report.txt"
        with patch("crash_analyzer.QFileDialog.getSaveFileName", return_value=(str(path), "")):
            self.page.save()
        self.assertEqual(path.read_text(encoding="utf-8"), self.page.report.as_text() + "\n")

    def test_dropped_file_and_failing_subsequent_scan(self):
        path = self.folder / "crash-test.txt"
        path.write_text("java.lang.NullPointerException")
        data = QMimeData()
        data.setUrls([QUrl.fromLocalFile(str(path))])
        args = (Qt.CopyAction, data, Qt.LeftButton, Qt.NoModifier)
        enter = QDragEnterEvent(QPoint(5, 5), *args)
        self.app.sendEvent(self.page, enter)
        self.assertTrue(enter.isAccepted())
        self.app.sendEvent(self.page, QDropEvent(QPointF(5, 5), *args))
        self.wait_for_scan(self.page)
        self.assertEqual(self.page.report.title, "NullPointerException")
        self.page.scan_path(self.folder)
        self.wait_for_scan(self.page)
        self.assertIsNone(self.page.report)
        self.assertIn("latest.log", self.page.status.text())

    def test_mod_tab_and_crash_tab_have_independent_results(self):
        path = self.folder / "latest.log"
        path.write_text("java.lang.StackOverflowError")
        (self.folder / "bad.jar").write_bytes(b"bad")
        self.page.scan_path(path)
        mods = self.window.mods_tab
        mods.scan_path(self.folder)
        self.wait_for_scan(self.page)
        self.wait_for_scan(mods)
        self.assertIn("StackOverflowError", self.page.viewer.toPlainText())
        self.assertIn("bad.jar", mods.viewer.toPlainText())
        self.assertTrue(mods.search.isHidden())

    def test_github_requires_confirmation(self):
        path = self.folder / "latest.log"
        path.write_text("java.lang.NullPointerException: secret")
        with patch("crash_analyzer.QDesktopServices.openUrl") as browse:
            self.page.scan_path(path)
            self.wait_for_scan(self.page)
            browse.assert_not_called()
            with patch("crash_analyzer.QInputDialog.getText", return_value=("terms", False)):
                self.page.search_issues()
            browse.assert_not_called()
            with patch("crash_analyzer.QInputDialog.getText", return_value=("edited terms", True)):
                self.page.search_issues()
            url = browse.call_args.args[0].toString()
            self.assertIn("github.com/search", url)
            self.assertIn("edited+terms", url)
            self.assertNotIn("secret", url)

    def test_check_mods_shortcut_uses_same_instance(self):
        logs = self.folder / "logs"
        mods = self.folder / "mods"
        logs.mkdir()
        mods.mkdir()
        (logs / "latest.log").write_text("java.lang.VerifyError")
        (mods / "broken.jar").write_bytes(b"bad")
        self.page.scan_path(self.folder)
        self.wait_for_scan(self.page)
        self.assertTrue(self.page.related.isVisible())
        self.assertNotIn(str(self.folder), self.page.report.as_text())
        self.page.related.click()
        self.wait_for_scan(self.window.mods_tab)
        self.assertEqual(self.window.tabs.currentWidget(), self.window.mods_tab)
        self.assertIn("broken.jar", self.window.mods_tab.viewer.toPlainText())

    def test_auto_fix_prefills_target_from_report(self):
        mods = self.folder / "mods"
        mods.mkdir()
        logs = self.folder / "crash-reports"
        logs.mkdir()
        (logs / "crash.txt").write_text(
            "java.lang.VerifyError\nMinecraft Version: 1.20.1\nForge: net.minecraftforge:47.1.0"
        )
        self.page.scan_path(self.folder)
        self.wait_for_scan(self.page)
        with patch.object(self.window, "show_repair") as show:
            self.window.auto_fix()
            dialog = show.call_args.args[0]
            self.assertEqual(dialog.folder, mods)
            self.assertEqual(dialog.game.text(), "1.20.1")
            self.assertEqual(dialog.loader.currentData(), "forge")
            self.assertFalse((self.folder / BACKUPS).exists())

    def test_offline_review_requires_fresh_approval_and_can_restore(self):
        mods = self.folder / "mods"
        mods.mkdir()
        for name, data in [("a.jar", '{"id":"a","breaks":{"b":"*"}}'), ("b.jar", '{"id":"b"}')]:
            with zipfile.ZipFile(mods / name, "w") as jar:
                jar.writestr("fabric.mod.json", data)
        dialog = RepairDialog(self.window, mods, "1.20.1", "fabric")
        dialog.show()
        dialog.online.setChecked(False)
        with patch("modrinth.Modrinth.identify") as request:
            dialog.action.click()
            self.wait_for_scan(dialog)
            request.assert_not_called()
        self.assertEqual(len(dialog.boxes), 1)
        checkbox = dialog.boxes[0][0]
        self.assertFalse(checkbox.isChecked())
        checkbox.click()
        self.assertFalse(dialog.action.isEnabled())
        dialog.approve.click()
        self.assertTrue(dialog.action.isEnabled())
        checkbox.click()
        self.assertFalse(dialog.approve.isChecked())
        self.assertFalse((self.folder / BACKUPS).exists())
        checkbox.click()
        dialog.approve.click()
        dialog.action.click()
        self.wait_for_scan(dialog)
        self.assertTrue((mods / "b.jar.disabled").exists())
        self.assertEqual(dialog.changed, mods)
        undo = RepairDialog(self.window, mods, restore=read_restore(dialog.backup))
        dialog.close()
        undo.show()
        self.assertFalse(undo.action.isEnabled())
        undo.approve.click()
        undo.action.click()
        self.wait_for_scan(undo)
        self.assertTrue((mods / "b.jar").exists())
        self.assertFalse((mods / "b.jar.disabled").exists())
        undo.close()
