"""Background jobs so the window never freezes during network / OCR work."""
from __future__ import annotations

import traceback

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal


class _Signals(QObject):
    done = Signal(object)
    failed = Signal(str)


class Job(QRunnable):
    def __init__(self, fn, *args, **kwargs):
        super().__init__()
        self.fn, self.args, self.kwargs = fn, args, kwargs
        self.signals = _Signals()
        self.setAutoDelete(True)

    def run(self):
        try:
            res = self.fn(*self.args, **self.kwargs)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            self.signals.failed.emit(str(e) or e.__class__.__name__)
        else:
            self.signals.done.emit(res)


_keep: set = set()


def run_job(fn, *args, on_done=None, on_fail=None, pool: QThreadPool | None = None, **kwargs) -> Job:
    job = Job(fn, *args, **kwargs)
    sig = job.signals
    _keep.add(sig)  # keep the signal object alive until the job reports back

    def _cleanup(*_):
        _keep.discard(sig)

    if on_done:
        sig.done.connect(on_done)
    if on_fail:
        sig.failed.connect(on_fail)
    sig.done.connect(_cleanup)
    sig.failed.connect(_cleanup)
    (pool or QThreadPool.globalInstance()).start(job)
    return job
