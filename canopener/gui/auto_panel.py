"""Auto on the desktop: the steps as they happen, what it found, and the report.

It lives in the Connection panel under the lamps. ``start(session, bitrate)`` runs ``core.auto``'s
``AutoScan`` on a worker thread; each step lands in the list as it happens (nothing only flashes up
in the status bar), and when it's done the summary stays, with **Details** (the whole report, to
read, copy or save), **Run again** and, when Auto held back on 11-bit traffic with no heartbeat,
**Ask anyway** (after a yes). ``finished`` carries the ``core.auto.Machine`` to the main window,
which uses the nodes' PDO layout as a profile.
"""

import threading

from .qt import QtGui, QtWidgets, Signal
from .widgets import mono_font

MARKS = {"ask": "→", "found": "✓", "guess": "?", "warn": "!", "done": "■", "listen": "…", "note": "·"}


class AutoPanel(QtWidgets.QGroupBox):
    finished = Signal(object)           # the core.auto.Machine
    _stepped = Signal(object)           # (from the worker thread) a core.auto.Step
    _done = Signal(object, object)      # (from the worker thread) scan, machine

    def __init__(self, parent=None):
        super().__init__("Auto", parent)
        self.scan = None
        self.machine = None
        self.report_path = ""
        self._session = None
        self._bitrate = 0
        self.connection = None          # the main window sets: () -> (session or None, bitrate)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        self.summary = QtWidgets.QLabel("Auto works the machine out once connected: every step shows here.")
        self.summary.setWordWrap(True)
        lay.addWidget(self.summary)
        self.steps = QtWidgets.QListWidget()
        self.steps.setMinimumHeight(120)
        self.steps.setWordWrap(True)
        self.steps.setToolTip("What Auto did and found, step by step. Double-click for the whole report.")
        self.steps.itemDoubleClicked.connect(lambda _i: self.details())
        lay.addWidget(self.steps, 1)
        row = QtWidgets.QHBoxLayout()
        self.details_btn = QtWidgets.QPushButton("Details")
        self.details_btn.setToolTip("Every module, its identity, PDO maps and stored errors, then every step")
        self.details_btn.clicked.connect(self.details)
        self.again_btn = QtWidgets.QPushButton("Run again")
        self.again_btn.clicked.connect(self.run_again)
        self.anyway_btn = QtWidgets.QPushButton("Ask anyway")
        self.anyway_btn.setToolTip("Ask the node numbers its 11-bit IDs point to, though no node sends a heartbeat")
        self.anyway_btn.clicked.connect(self.ask_anyway)
        self.stop_btn = QtWidgets.QPushButton("Stop")
        self.stop_btn.clicked.connect(self.stop)
        for b in (self.details_btn, self.again_btn, self.anyway_btn, self.stop_btn):
            row.addWidget(b)
        lay.addLayout(row)
        self._stepped.connect(self._add_step)
        self._done.connect(self._finish)
        self._refresh()

    # --- running --------------------------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self.scan is not None

    def start(self, session, bitrate: int = 0, ask_anyway: bool = False) -> bool:
        from ..core import auto
        if session is None or self.scan is not None or getattr(session, "offline", False):
            return False
        self._session, self._bitrate = session, bitrate
        self.steps.clear()
        self.machine, self.report_path = None, ""
        scan = auto.AutoScan(session, bitrate=bitrate, ask_anyway=ask_anyway, on_step=self._stepped.emit)
        self.scan = scan
        self.summary.setText("Working the machine out…")
        self._refresh()

        def work():
            self._done.emit(scan, scan.run())
        threading.Thread(target=work, name="auto", daemon=True).start()
        return True

    def run_again(self):
        session, bitrate = self.connection() if self.connection else (self._session, self._bitrate)
        self.start(session, bitrate)

    def refresh(self):
        """The connection changed (the main window calls this): which buttons make sense now."""
        self._refresh()

    def stop(self):
        if self.scan is not None:
            self.scan.stop()

    def forget(self):
        """Disconnected: stop, and keep what's on screen (it was for that machine) until the next run."""
        self.stop()
        self._session = None
        self._refresh()

    def ask_anyway(self):
        from ..core import auto
        yes = QtWidgets.QMessageBox.question(
            self, "Ask them anyway?", auto.ASK_ANYWAY_WARNING,
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.No)
        if yes == QtWidgets.QMessageBox.StandardButton.Yes:
            self.start(self._session, self._bitrate, ask_anyway=True)

    def _add_step(self, st):
        it = QtWidgets.QListWidgetItem(f"{MARKS.get(st.kind, '·')}  {st.text}")
        if st.detail:
            it.setToolTip(st.detail)
            it.setText(it.text() + f"\n     {st.detail}")
        if st.kind in ("warn",):
            it.setForeground(QtGui.QBrush(self.palette().color(QtGui.QPalette.ColorRole.Highlight)))
        self.steps.addItem(it)
        self.steps.scrollToBottom()
        self.summary.setText(f"Working the machine out… {st.text}")

    def _finish(self, scan, machine):
        from ..core import auto
        if self.scan is scan:
            self.scan = None
        self.machine = machine
        try:
            self.report_path = auto.save_report(machine)
        except OSError as e:
            self._add_step(auto.Step(0, auto.WARN, "Couldn't save the report", str(e)))
        self.summary.setText(machine.summary() + ("\nComplete." if machine.complete else
                                                  "\nNot found out: " + "; ".join(machine.gaps))
                             + "".join(f"\n!! {c}" for c in machine.cautions))     # (other software, a node)
        if machine.cautions:
            from . import themes
            bg, fg = themes.tint("warn")
            self.summary.setStyleSheet(f"background: {bg.name()}; color: {fg.name()}; padding: 4px;")
        else:
            self.summary.setStyleSheet("")
        self._refresh()
        self.finished.emit(machine)

    def note(self, text: str):
        """A line from the main window (e.g. which profile it now uses), kept with the steps."""
        self.steps.addItem(QtWidgets.QListWidgetItem(f"·  {text}"))
        self.steps.scrollToBottom()

    def _refresh(self):
        running = self.scan is not None
        session = self.connection()[0] if self.connection else self._session
        self.stop_btn.setVisible(running)
        self.again_btn.setVisible(not running and session is not None and not getattr(session, "offline", False))
        self.again_btn.setText("Run again" if self.machine is not None else "Run Auto")
        self.details_btn.setEnabled(self.machine is not None or self.steps.count() > 0)
        self.anyway_btn.setVisible(not running and self.machine is not None and self.machine.not_asked
                                   and session is not None and not session.listen_only)

    # --- the report ---------------------------------------------------------------------------
    def details(self):
        if self.machine is not None:
            lines = self.machine.report_lines() + (["", f"Saved: {self.report_path}"] if self.report_path else [])
        else:
            lines = [self.steps.item(i).text() for i in range(self.steps.count())]
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle("What Auto found")
        dlg.resize(760, 620)
        v = QtWidgets.QVBoxLayout(dlg)
        text = QtWidgets.QPlainTextEdit("\n".join(lines))
        text.setReadOnly(True)
        text.setFont(mono_font())
        v.addWidget(text)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Close)
        copy = bb.addButton("Copy", QtWidgets.QDialogButtonBox.ButtonRole.ActionRole)
        copy.clicked.connect(lambda: QtWidgets.QApplication.clipboard().setText(text.toPlainText()))
        bb.rejected.connect(dlg.reject)
        v.addWidget(bb)
        dlg.exec()
