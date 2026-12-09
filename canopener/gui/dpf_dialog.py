"""Diagnostics > DPF and regeneration: the filter's state in plain words, kept up to date, and the
standard regeneration request (core/dpf.py) behind a confirmation. A history of what was asked and
what the engine did stays on screen."""

import queue
import threading
import time

from ..core import dpf, units
from .qt import QtCore, QtWidgets


class DpfDialog(QtWidgets.QDialog):
    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.setWindowTitle("DPF and regeneration")
        self.resize(640, 560)
        self._lines: queue.Queue = queue.Queue()
        self._worker: threading.Thread | None = None
        lay = QtWidgets.QVBoxLayout(self)
        intro = QtWidgets.QLabel("What the engine broadcasts about its diesel particulate filter (DPFC1, AT1S). "
                                 "Reading it sends nothing.")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        self.status = QtWidgets.QLabel("")
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.status.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        self.status.setMinimumHeight(170)
        lay.addWidget(self.status)
        row = QtWidgets.QHBoxLayout()
        self.start_btn = QtWidgets.QPushButton("Start regeneration…")
        self.start_btn.setToolTip("Sends the standard J1939 regeneration force switch (CM1) for a few seconds, "
                                  "then watches whether the engine starts one. Asks first.")
        self.start_btn.clicked.connect(lambda: self.ask(dpf.FORCE))
        self.stop_btn = QtWidgets.QPushButton("Stop regeneration…")
        self.stop_btn.setToolTip("Sends the standard regeneration inhibit switch (CM1). Asks first.")
        self.stop_btn.clicked.connect(lambda: self.ask(dpf.STOP))
        row.addWidget(self.start_btn)
        row.addWidget(self.stop_btn)
        self.why_not = QtWidgets.QLabel("")
        row.addWidget(self.why_not, 1)
        lay.addLayout(row)
        lay.addWidget(QtWidgets.QLabel("History"))
        self.history = QtWidgets.QPlainTextEdit()
        self.history.setReadOnly(True)
        lay.addWidget(self.history, 1)
        close = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(self.reject)
        lay.addWidget(close)
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.st = dpf.Status()
        self.refresh()

    def _fmt(self, v, unit):
        return units.fmt(v, unit, 0, system=self.ctx.units)

    def note(self, text: str):
        self.history.appendPlainText(f"{time.strftime('%H:%M:%S')}  {text}")

    def refresh(self):
        while True:
            try:
                kind, value = self._lines.get_nowait()
            except queue.Empty:
                break
            if kind == "line":
                self.note(value)
            else:
                self._finished(value)
        s = self.ctx.session
        live = self.ctx.live
        self.st = dpf.status(s) if live else dpf.Status()
        self.status.setText("\n".join(self.st.lines(self._fmt)) if live else "Not connected.")
        busy = self._worker is not None
        why = ("Not connected" if not live else "Listen-only is on: asking has to transmit" if s.listen_only
               else "Asking…" if busy else "")
        self.why_not.setText(why)
        for b in (self.start_btn, self.stop_btn):
            b.setEnabled(not why)

    def ask(self, action: str):
        s = self.ctx.session
        if not self.ctx.live or s.listen_only or self._worker is not None:
            return
        title = "Start regeneration" if action == dpf.FORCE else "Stop regeneration"
        r = QtWidgets.QMessageBox.warning(self, title, dpf.warning(action, self.st.cm1_senders),
                                          QtWidgets.QMessageBox.StandardButton.Yes
                                          | QtWidgets.QMessageBox.StandardButton.No,
                                          QtWidgets.QMessageBox.StandardButton.No)
        if r != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        self.note(f"{title}: asked, sending CM1…")
        dpf.mark(getattr(self.ctx, "capture", None), f"{title} (CM1 sent)")

        def work():
            result = dpf.request(s, action, on_line=lambda t: self._lines.put(("line", t)))
            self._lines.put(("done", result))

        self._worker = threading.Thread(target=work, name="dpf-request", daemon=True)
        self._worker.start()
        self.refresh()

    def _finished(self, result):
        self._worker = None
        summary = " ".join(result.lines()[1:]) or result.lines()[0]
        dpf.mark(getattr(self.ctx, "capture", None), f"DPF: {result.outcome or 'not sent'}")
        self.ctx.status_message.emit("DPF: " + summary)

    def showEvent(self, e):
        self.timer.start(1000)
        self.refresh()
        super().showEvent(e)

    def hideEvent(self, e):
        self.timer.stop()
        super().hideEvent(e)
