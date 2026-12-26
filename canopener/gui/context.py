"""Shared state for the GUI: the current session, the last scan result, display settings."""

import queue
import threading
import time
import traceback

from ..core import scan, units
from ..core.connection import Connection
from ..core.scan import ScanResult
from ..core.session import Session
from .qt import QtCore, Signal


class AppContext(QtCore.QObject):
    session_changed = Signal(object)        # Session | None
    result_ready = Signal(object)           # ScanResult
    scan_failed = Signal(str)
    busy_changed = Signal(bool)
    units_changed = Signal(str)
    profile_changed = Signal()
    show_signal = Signal(int)               # SPN -> jump to it in Live Data
    show_related = Signal(object)           # core.code_live.Code -> its group of values in Live Data
    status_message = Signal(str)
    labels_saved = Signal(str)              # a user profile's labels changed: reload, keep it picked

    def __init__(self, parent=None):
        super().__init__(parent)
        self.connection: Connection | None = None
        self.session: Session | None = None
        self.result: ScanResult | None = None
        self.units = units.METRIC
        self.busy = False
        self._task: tuple[str, float] | None = None     # the running task's label and start, for "done (n s)"
        self.bitrate = 250000
        self.capture = None                   # the Log tool's current capture (core.capture.Capture)
        from ..core.measure import MeasurementHub
        self.hub = MeasurementHub()           # measurements beside the bus (the OBD adapter's battery voltage)
        self.serial = None                    # serial lines a tab listens to (a Sniffer): the Log records them
        self.saved_paths: list[str] = []      # captures / reports saved this session, for Export Logs
        # Set by the main window: the id of the user profile labels go into (it may ask the user
        # to name a new one), or None if they cancelled.
        self.label_target = lambda: None
        self.result_ready.connect(self._store_result)
        # Worker threads never touch Qt: they post here and a main-thread timer emits the signals.
        self._done: queue.Queue = queue.Queue()
        self._poll = QtCore.QTimer(self)
        self._poll.timeout.connect(self._drain)
        self._poll.start(50)

    def _drain(self):
        while True:
            try:
                kind, payload = self._done.get_nowait()
            except queue.Empty:
                return
            self.busy = False
            if kind in ("result", "call") and self._task:     # into Messages: what ran, and how long
                label, since = self._task
                self.status_message.emit(f"{label}: done ({time.time() - since:.1f} s)")
            self._task = None
            if kind == "result":
                self.result_ready.emit(payload)
            elif kind == "call":
                done, value = payload
                done(value)
            else:
                self.scan_failed.emit(payload)
            self.busy_changed.emit(False)

    def _store_result(self, result):
        self.result = result

    # --- session lifecycle ---
    def set_connection(self, conn: Connection | None):
        """Switch to a new live connection (None = disconnect), closing the old one."""
        from ..core import meters
        self.hub.remove_source(meters.ObdVoltageSource.id)
        if self.connection is not None:
            self.connection.close()
        self.connection = conn
        self.session = conn.session if conn else None
        if conn is not None and getattr(conn.session.backend, "kind", "") == "elm327":
            self.hub.add_source(meters.ObdVoltageSource(conn.session.backend))
        self.session_changed.emit(self.session)

    def set_offline_session(self, session: Session, result: ScanResult):
        if self.connection is not None:
            self.connection.close()
            self.connection = None
        self.session = session
        self.session_changed.emit(session)
        self.result_ready.emit(result)

    def set_units(self, system: str):
        if system != self.units:
            self.units = system
            self.units_changed.emit(system)

    @property
    def live(self) -> bool:
        return self.session is not None and not self.session.offline

    # --- scans ---
    def run_preset(self, preset: str):
        if self.busy or not self.live:
            return False
        session = self.session
        self.busy = True
        self.busy_changed.emit(True)
        self.status_message.emit(f"{scan.PRESETS[preset][0]}: requesting...")
        self._task = (scan.PRESETS[preset][0], time.time())

        def work():
            try:
                self._done.put(("result", scan.run_preset(session, preset)))
            except Exception:
                self._done.put(("error", traceback.format_exc(limit=3)))

        threading.Thread(target=work, name="scan", daemon=True).start()
        return True

    def run_task(self, message: str, fn, done) -> bool:
        """Run ``fn()`` on a worker thread (busy meanwhile); ``done(result)`` runs on the GUI thread."""
        if self.busy or not self.live:
            return False
        self.busy = True
        self.busy_changed.emit(True)
        self.status_message.emit(message)
        self._task = (message.rstrip(".… "), time.time())

        def work():
            try:
                self._done.put(("call", (done, fn())))
            except Exception:
                self._done.put(("error", traceback.format_exc(limit=3)))

        threading.Thread(target=work, name="task", daemon=True).start()
        return True

    def request_pgn(self, pgn: int, da: int = 0xFF) -> bool:
        return bool(self.live and self.session.request(pgn, da))
