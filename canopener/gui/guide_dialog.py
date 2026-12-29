"""Profiles > Profile builder (guided): the desktop's version of the handheld's Profile builder tile.

It asks what the machine is, says what to do one control at a time (twice, so chance has none), shows what
followed and saves what's kept as a profile. The logic is ``core.guide``; this is only the window. It listens:
nothing is sent. The window stays open beside the main one, so Live Data can be watched meanwhile.
"""

import os

from ..core import fieldwatch, guide, observed, profiles
from ..core.obd_stream import BusListener
from .qt import Qt, QtCore, QtWidgets

TICK_MS = 100


class GuideDialog(QtWidgets.QDialog):
    def __init__(self, ctx, main=None, parent=None):
        """``main``: the main window (its Log panel, and reloading the profiles after a save)."""
        super().__init__(parent)
        self.ctx, self.main = ctx, main
        self.session = ctx.session
        self.g: guide.Guide | None = None
        self.watch = fieldwatch.FieldWatch()
        self.session.add_listener(self.watch.feed)
        ctx.session_changed.connect(self._session_changed)
        self._marked, self._journaled, self._own_log, self._shown = 0, None, False, None
        self.setWindowTitle("Profile builder")
        self.resize(760, 560)
        lay = QtWidgets.QVBoxLayout(self)
        self.pages = QtWidgets.QStackedWidget()
        lay.addWidget(self.pages, 1)
        self.pages.addWidget(self._question_page())
        self.pages.addWidget(self._step_page())
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.listener = None
        hear = getattr(self.session.backend, "listen", None)
        if hear is not None and profiles.protocol() == profiles.OBD2:   # an OBD adapter asks or it listens
            if main is not None:
                main.obd.stop_stream()
            self.listener = BusListener(hear)
            self.listener.start()

    def _session_changed(self, session):
        if session is not self.session and self.isVisible():
            self.reject()                           # disconnected: there's nothing left to listen to

    # --- what the machine is ---
    def _question_page(self):
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        text = QtWidgets.QLabel(
            "It asks for one control at a time: do it and hold, let go, and the same again. What moved both times and "
            "went back both times is that control. It only listens to the bus; steps that move the machine say so "
            "first. Skip whatever the machine doesn't have.")
        text.setWordWrap(True)
        lay.addWidget(text)
        self.form = QtWidgets.QFormLayout()
        self.boxes = {}
        car = profiles.protocol() == profiles.OBD2
        for q in guide.QUESTIONS:
            box = QtWidgets.QComboBox()
            for label, value in q.options:
                box.addItem(label, value)
            if q.id == "machine" and car:
                box.setCurrentIndex(max(0, box.findData(guide.CAR)))
            box.currentIndexChanged.connect(self._sync_questions)
            self.form.addRow(q.text, box)
            self.boxes[q.id] = box
        lay.addLayout(self.form)
        self.log_box = QtWidgets.QCheckBox("Record a log meanwhile, with a timestamp at each step")
        self.log_box.setChecked(True)
        lay.addWidget(self.log_box)
        lay.addStretch(1)
        row = QtWidgets.QHBoxLayout()
        row.addStretch(1)
        self.go_btn = QtWidgets.QPushButton("Start")
        self.go_btn.setDefault(True)
        self.go_btn.clicked.connect(self.start)
        row.addWidget(self.go_btn)
        lay.addLayout(row)
        self._sync_questions()
        return w

    def answers(self) -> dict:
        """The answers to the questions this machine gets (the others don't apply)."""
        out: dict = {}
        for q in guide.QUESTIONS:
            if q.when is None or q.when(out):
                out[q.id] = self.boxes[q.id].currentData()
        return out

    def _sync_questions(self, *_):
        if len(self.boxes) < len(guide.QUESTIONS):
            return
        asked = self.answers()
        for qid, box in self.boxes.items():
            box.setVisible(qid in asked)
            self.form.labelForField(box).setVisible(qid in asked)

    # --- the steps ---
    def _step_page(self):
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        self.stage = QtWidgets.QLabel()
        self.stage.setWordWrap(True)
        self.head = QtWidgets.QLabel()
        self.big = QtWidgets.QLabel()
        self.big.setWordWrap(True)
        f = self.big.font()
        f.setPointSize(round(f.pointSize() * 1.7))
        f.setBold(True)
        self.big.setFont(f)
        self.small = QtWidgets.QLabel()
        self.small.setWordWrap(True)
        self.left = QtWidgets.QProgressBar()
        self.left.setTextVisible(False)
        self.left.setMaximumHeight(8)
        for x in (self.stage, self.head, self.big, self.small, self.left):
            lay.addWidget(x)
        self.offers = QtWidgets.QTreeWidget()
        self.offers.setHeaderLabels(["Which one is it?", "Now", "Why"])
        self.offers.header().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        self.offers.setRootIsDecorated(False)
        self.offers.itemChanged.connect(self._ticked)
        lay.addWidget(self.offers, 1)
        self.kept = QtWidgets.QLabel()
        self.kept.setWordWrap(True)
        lay.addWidget(self.kept)
        row = QtWidgets.QHBoxLayout()
        self.btns = {}
        for name, fn in (("Start", self.begin), ("Keep, next", self.keep), ("Again", lambda: self.g.again()),
                         ("Skip", lambda: self.g.skip()), ("Finish", lambda: self.g.finish()), ("Save…", self.save)):
            b = QtWidgets.QPushButton(name)
            b.clicked.connect(lambda _=False, fn=fn: (fn(), self.tick()))
            self.btns[name] = b
            row.addWidget(b)
        lay.addLayout(row)
        return w

    def start(self):
        title, steps = guide.build_script(self.answers())
        self.g = guide.Guide(steps, watch=self.watch, title=title)
        self.session.add_listener(self.g.feed)
        panel = getattr(self.main, "log_panel", None)
        if panel is not None and self.log_box.isChecked() and not panel.recording:
            panel.start()
            self._own_log = panel.recording
        self.pages.setCurrentIndex(1)
        self.timer.start(TICK_MS)
        self.tick()

    def begin(self):
        s = self.g.step
        if s is not None and s.caution and self.g.state == guide.WAITING:
            yes = QtWidgets.QMessageBox.question(
                self, s.name, f"{s.caution}\n\n{self.g.asked()}.", QtWidgets.QMessageBox.StandardButton.Ok
                | QtWidgets.QMessageBox.StandardButton.Cancel, QtWidgets.QMessageBox.StandardButton.Cancel)
            if yes != QtWidgets.QMessageBox.StandardButton.Ok:
                return
        self.g.begin()

    def keep(self):
        self.g.accept()

    def tick(self):
        g = self.g
        if g is None:
            return
        g.tick()
        self._mark()
        s, done = g.step, g.state == guide.DONE
        self.stage.setText("" if s is None or done else "  ".join(x for x in (s.stage, g.stage_note()) if x))
        self.head.setText("Finished" if s is None or done else f"Step {g.index + 1} of {len(g.steps)}: {s.name}")
        big, small = g.prompt()
        self.big.setText(big)
        quiet = g.bus_note if g.state == guide.WAITING else ""
        self.small.setText(" ".join(x for x in (small, g.settle_note, quiet) if x))
        left = g.remaining()
        self.left.setMaximum(100)
        self.left.setValue(min(100, round(100 * left / 5)) if left else 0)
        result, idle = g.state == guide.RESULT, g.state in (guide.WAITING, guide.RESULT)
        self.btns["Start"].setEnabled(g.state == guide.WAITING)
        self.btns["Keep, next"].setEnabled(result)
        self.btns["Keep, next"].setText("Keep, next" if any(o.keep for o in g.offers) else "Next")
        self.btns["Again"].setEnabled(result)
        self.btns["Skip"].setEnabled(idle or g.state == guide.SETTLE)
        self.btns["Finish"].setEnabled(idle)
        self.btns["Save…"].setEnabled(done and bool(g.kept))
        self._show_offers()
        self.kept.setText("Named so far: " + ", ".join(e["name"] for e in g.kept.values()) if g.kept else "")

    def _show_offers(self):
        g = self.g
        rows = g.offers if g.state == guide.RESULT else []
        key = (g.index, [o.key for o in rows])
        self.offers.blockSignals(True)
        if key != self._shown:
            self._shown = key
            self.offers.clear()
            for o in rows:
                it = QtWidgets.QTreeWidgetItem([o.label, "", ""])
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                self.offers.addTopLevelItem(it)
        for i, o in enumerate(rows):
            it = self.offers.topLevelItem(i)
            v = self.watch.value(o.key)
            it.setText(1, "" if v is None else str(v))
            it.setText(2, "  ·  ".join(self._why(o)))
            it.setCheckState(0, Qt.CheckState.Checked if o.keep else Qt.CheckState.Unchecked)
        self.offers.blockSignals(False)

    def _why(self, o) -> list[str]:
        out = [o.key, o.text]
        if o.values:
            out.append(", ".join(f"{p} = {v}" for p, v in zip(self.g.step.positions, o.values)))
        elif o.rounds:
            out.append(f"followed you {o.rounds} of {o.rounds} times, {o.lag:.1f} s after the cue")
        elif o.moved:
            out.append(f"changed {o.moved}x since 'let go'")
        if o.elsewhere:
            out.append(f"also moved {o.elsewhere}x at other times")
        if o.mirror:
            out.append(f"kept for {o.mirror}: moved the other way")
        if o.also:
            out.append("also moved for " + ", ".join(o.also[:2]))
        return out

    def _ticked(self, item, _col):
        i = self.offers.indexOfTopLevelItem(item)
        if self.g is not None and 0 <= i < len(self.g.offers) \
                and self.g.offers[i].keep != (item.checkState(0) == Qt.CheckState.Checked):
            self.g.toggle(i)

    def _mark(self):
        """The steps' timestamps and the record of what was offered go into the log that's running."""
        panel, g = getattr(self.main, "log_panel", None), self.g
        c = panel.capture if panel is not None and panel.recording else None
        while self._marked < len(g.marks):
            t, label = g.marks[self._marked]
            self._marked += 1
            if c is not None:
                c.add_marker(label, t)
        state = (len(g.journal), len(g.kept), g.journal[-1].get("result") if g.journal else "")
        if c is not None and g.journal and state != self._journaled:
            self._journaled = state
            c.set_meta("guide", g.summary())

    # --- saving ---
    def save(self):
        g, active = self.g, profiles.active()
        opts = guide.save_choices(g.title, active)
        label, ok = QtWidgets.QInputDialog.getItem(self, "Save the named values", "Where do they go?",
                                                   [x for x, _w in opts], 0, False)
        if not ok:
            return
        self.save_to(dict(opts)[label])

    def save_to(self, what: tuple):
        bus = observed.bus_fingerprint([k for k, _n, _r in self.watch.streams()])
        try:
            path = guide.save(self.g, what, profiles.active(), profiles.protocol(), bus=bus)
        except (OSError, profiles.ProfileError) as e:
            QtWidgets.QMessageBox.warning(self, "Profile builder", f"Couldn't save the profile: {e}")
            return
        if self.main is not None:
            self.main._load_profiles(preferred=os.path.splitext(os.path.basename(path))[0], quiet=True)
        self.ctx.status_message.emit(f"Saved {len(self.g.kept)} value(s): Live Data shows them now")
        self.accept()

    def done(self, code):
        """However it's closed: stop listening, and stop and save the log it started."""
        self.timer.stop()
        self.session.remove_listener(self.watch.feed)
        if self.g is not None:
            self.session.remove_listener(self.g.feed)
        if self.listener is not None:
            self.listener.stop()
            self.listener = None
        if self._own_log and self.main.log_panel.recording:
            self.main.log_panel.stop()
            self.main.log_panel.save(quiet=True)
        super().done(code)
