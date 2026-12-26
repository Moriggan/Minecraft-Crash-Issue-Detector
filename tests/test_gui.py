import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PyQt5.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PyQt5.QtGui import QDragEnterEvent, QDropEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from crash_analyzer import CrashDetector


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
        self.folder = Path(directory.name)

    def wait_for_scan(self, page):
        deadline = time.monotonic() + 5
        while page.busy and time.monotonic() < deadline:
            QTest.qWait(10)
        self.assertFalse(page.busy)
        self.assertTrue(page.pages.isEnabled())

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
