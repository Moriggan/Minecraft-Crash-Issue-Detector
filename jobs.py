"""Signal bridge for scans and repairs running on the Qt worker pool."""

from PyQt5.QtCore import QObject, QRunnable, pyqtSignal


class Signals(QObject):
    progress = pyqtSignal(str)
    finished = pyqtSignal(object, str)


class Scan(QRunnable):
    """Run file access and analysis off the UI thread, using only captured inputs."""

    def __init__(self, task, progress=None):
        super().__init__()
        self.task = task
        self.signals = Signals()
        self.progress = progress
        if progress:
            self.signals.progress.connect(progress)

    def run(self):
        try:
            result = (
                self.task(progress=self.signals.progress.emit) if self.progress else self.task()
            )
        except (OSError, ValueError, RuntimeError) as error:
            self.signals.finished.emit(None, str(error))
        except Exception as error:  # noqa: BLE001 - exceptions must not escape a Qt worker
            self.signals.finished.emit(
                None, f"Operation failed ({type(error).__name__}). Try another file or folder."
            )
        else:
            self.signals.finished.emit(result, "")
