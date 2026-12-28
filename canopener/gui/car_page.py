"""The OBD-II tab's Vehicle Scan page: every module on the car (engine, ABS, airbags, body ...),
what each is, its trouble codes in words, with what a code means, its snapshot, and clearing
one module or all of them (both ask first). ``core.carscan`` does the work on the tab's worker
thread; each step it takes is listed as it happens, and the report can be saved as text.
"""

import html
import os

from .. import obd, uds
from ..core import carscan, obdb
from ..obd import codebook
from . import themes
from .qt import Qt, QtCore, QtWidgets
from .widgets import item, setup_table

BAD, WARN = "bad2", "caution"


def code_help_html(code: str, title: str = "", state: str = "", words=(), snapshot=()) -> str:
    """A code in words for a side panel: what it is, what it means, likely causes, what you may
    notice, and where that came from (the code book is a public, general guide: the maker's
    service information has the last word)."""
    base = code.split("-")[0]
    title = title or (uds.describe_code(code) if "-" in code else obd.describe_dtc(code))
    out = [f"<h3>{html.escape(code)}: {html.escape(title)}</h3>"]
    words = [w for w in words if w.lower() != state.lower()]
    if state:
        out.append(f"<p><b>{html.escape(state)}</b>" + (f" ({html.escape(', '.join(words))})" if words else "")
                   + "</p>")
    if snapshot:
        out.append("<p><b>Snapshot</b> (what was happening when it was set):<br>"
                   + "<br>".join(html.escape(s.strip()) for s in snapshot) + "</p>")
    h = codebook.help_for(base)
    if h is None:
        if base[1:2] in ("1", "3") or base[:1] == "U" and base[1:2] == "1":
            out.append("<p>A maker's own code: its meaning is in the maker's service information.</p>")
        else:
            out.append("<p>No description in the code book for this code.</p>")
        return "".join(out)
    if h.description:
        out.append(f"<p>{html.escape(h.description)}</p>")
    if h.causes:
        out.append("<p><b>Common causes</b></p><ul>" + "".join(
            f"<li>{html.escape(c)}" + (f" <i>({html.escape(how)})</i>" if how else "") + "</li>"
            for c, how in h.causes) + "</ul>")
    if h.symptoms:
        out.append("<p><b>What you may notice</b></p><ul>"
                   + "".join(f"<li>{html.escape(s)}</li>" for s in h.symptoms) + "</ul>")
    if h.related:
        out.append(f"<p>Related codes: {html.escape(', '.join(h.related))}</p>")
    out.append(f"<p><small>From the {html.escape(codebook.SOURCE)} code book, a general guide; the "
               "maker's service information has the last word.</small></p>")
    return "".join(out)


class CarPage(QtWidgets.QWidget):
    """Lives in ``ObdTab``; runs its work through the tab's ``_job`` (one thing at a time)."""

    def __init__(self, tab, parent=None):
        super().__init__(parent)
        self.tab = tab
        self.scan: carscan.CarScan | None = None
        self.report: carscan.CarReport | None = None
        self._modules: list[carscan.Module] = []
        self._codes: list[carscan.Code] = []
        lay = QtWidgets.QVBoxLayout(self)

        row = QtWidgets.QHBoxLayout()
        self.scan_btn = QtWidgets.QPushButton("Scan vehicle")
        self.scan_btn.setMinimumHeight(36)
        self.scan_btn.setToolTip("Find the modules: the OBD-II ones, then the addresses the vehicle library knows "
                                 "for this make; read what each is and its codes. Reads only.")
        self.scan_btn.clicked.connect(lambda: self.start(False))
        row.addWidget(self.scan_btn)
        self.full_btn = QtWidgets.QPushButton("Full scan")
        self.full_btn.setMinimumHeight(36)
        self.full_btn.setToolTip("Ask every diagnostic address, not just the known ones (seconds on a CAN "
                                 "adapter, a few minutes through a Bluetooth OBD adapter). Reads only.")
        self.full_btn.clicked.connect(lambda: self.start(True))
        row.addWidget(self.full_btn)
        self.stop_btn = QtWidgets.QPushButton("Stop")
        self.stop_btn.setToolTip("End the scan now, keeping what was found")
        self.stop_btn.clicked.connect(self.stop)
        row.addWidget(self.stop_btn)
        self.save_btn = QtWidgets.QPushButton("Save report")
        self.save_btn.setToolTip("Write the scan as text (modules, codes, snapshots, every step) to the data folder")
        self.save_btn.clicked.connect(self.save)
        row.addWidget(self.save_btn)
        self.clear_all_btn = QtWidgets.QPushButton("Clear all codes…")
        self.clear_all_btn.setStyleSheet(themes.fill_style("bad"))
        self.clear_all_btn.setToolTip("Clear the codes in every module found, and OBD-II Mode 04 (asks first)")
        self.clear_all_btn.clicked.connect(self.clear_all)
        row.addWidget(self.clear_all_btn)
        row.addStretch(1)
        self.progress = QtWidgets.QProgressBar()
        self.progress.setMaximumWidth(180)
        self.progress.setTextVisible(True)
        self.progress.hide()
        row.addWidget(self.progress)
        lay.addLayout(row)
        xrow = QtWidgets.QHBoxLayout()
        xrow.addWidget(QtWidgets.QLabel("Extended live data:"))
        self.extended = QtWidgets.QComboBox()
        self.extended.setToolTip("Maker-specific live values from an OBDb signalset you installed "
                                 "(Install...): picked by the car's make, or by you")
        self.extended.activated.connect(self._extended_picked)
        xrow.addWidget(self.extended)
        self.unconfirmed = QtWidgets.QCheckBox("Include unconfirmed (marked ?)")
        self.unconfirmed.setToolTip("Also the values OBDb is still checking for this car's model year, each marked ?")
        self.unconfirmed.toggled.connect(self._extended_picked)
        xrow.addWidget(self.unconfirmed)
        self.install_btn = QtWidgets.QPushButton("Install...")
        self.install_btn.setToolTip("Install a model's signalset downloaded from OBDb (github.com/OBDb: the "
                                    "model, then signalsets/v3/default.json)")
        self.install_btn.clicked.connect(self.install_obdb)
        xrow.addWidget(self.install_btn)
        self.forget_btn = QtWidgets.QPushButton("Forget what this car refused")
        self.forget_btn.setToolTip("Extended values this car refused, or modules that never answered, aren't asked "
                                   "again (remembered by VIN). This asks for all of them again.")
        self.forget_btn.clicked.connect(self.forget_car)
        self.extended_note = QtWidgets.QLabel("")
        self.extended_note.setWordWrap(True)
        xrow.addStretch(1)
        lay.addLayout(xrow)
        nrow = QtWidgets.QHBoxLayout()          # its own line, so the row above stays narrow
        nrow.addWidget(self.extended_note, 1)
        nrow.addWidget(self.forget_btn)
        lay.addLayout(nrow)
        self._fill_extended()
        self.summary = QtWidgets.QLabel("Press Scan vehicle: it finds the modules and reads their codes. "
                                        "Nothing is changed.")
        self.summary.setWordWrap(True)
        self.summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.summary)

        split = QtWidgets.QSplitter(Qt.Orientation.Vertical)
        top = QtWidgets.QSplitter(Qt.Orientation.Horizontal)
        left = QtWidgets.QWidget()
        ll = QtWidgets.QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        self.modules = QtWidgets.QTableWidget()
        setup_table(self.modules, ["Module", "Address", "Speaks", "Codes", "How it was identified"])
        self.modules.itemSelectionChanged.connect(self._module_selected)
        ll.addWidget(self.modules, 1)
        self.identity = QtWidgets.QLabel("")
        self.identity.setWordWrap(True)
        self.identity.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        ll.addWidget(self.identity)
        top.addWidget(left)
        right = QtWidgets.QWidget()
        rl = QtWidgets.QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        self.codes = QtWidgets.QTableWidget()
        setup_table(self.codes, ["Code", "State", "Description"])
        self.codes.itemSelectionChanged.connect(self._code_selected)
        rl.addWidget(self.codes, 1)
        brow = QtWidgets.QHBoxLayout()
        self.snapshot_btn = QtWidgets.QPushButton("Read snapshot")
        self.snapshot_btn.setToolTip("What the module stored when this code was set (UDS 19 04): speeds, "
                                     "voltages ... Reads only.")
        self.snapshot_btn.clicked.connect(self.read_snapshot)
        brow.addWidget(self.snapshot_btn)
        self.clear_btn = QtWidgets.QPushButton("Clear this module's codes…")
        self.clear_btn.setToolTip("Clear the selected module's codes (asks first)")
        self.clear_btn.clicked.connect(self.clear_module)
        brow.addWidget(self.clear_btn)
        brow.addStretch(1)
        rl.addLayout(brow)
        self.help = QtWidgets.QTextBrowser()
        self.help.setOpenExternalLinks(True)
        rl.addWidget(self.help, 1)
        top.addWidget(right)
        top.setStretchFactor(0, 2)
        top.setStretchFactor(1, 3)
        split.addWidget(top)
        steps = QtWidgets.QWidget()
        sl = QtWidgets.QVBoxLayout(steps)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.addWidget(QtWidgets.QLabel("What the scan did, step by step:"))
        self.steps = QtWidgets.QListWidget()
        sl.addWidget(self.steps, 1)
        split.addWidget(steps)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 1)
        lay.addWidget(split, 1)

        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(150)
        self._timer.timeout.connect(self._tick)
        self.update_enabled()

    # --- extended live data (OBDb) ---
    @property
    def obdb_commands(self) -> list:
        return list(self.scan.obdb_commands) if self.scan is not None else []

    def _fill_extended(self):
        cur = self.extended.currentData() if self.extended.count() else ""
        self.extended.clear()
        self.extended.addItem("By the car's make", "")
        for name in obdb.installed():
            self.extended.addItem(name, name)
        self.extended.addItem("Off", "-")
        i = self.extended.findData(cur)
        self.extended.setCurrentIndex(max(0, i))
        if self.extended.count() == 2:
            self.extended_note.setText("No OBDb signalset installed: Install... adds one.")

    def install_obdb(self, _checked=False, path: str = "", name: str | None = None):
        """Copy a downloaded OBDb signalset in (``path`` / ``name`` given: no dialogs, for tests)."""
        if not path:
            path, _ = QtWidgets.QFileDialog.getOpenFileName(
                self, "Install an OBDb signalset", os.path.expanduser("~"), "OBDb signalset (*.json)")
            if not path:
                return
        if name is None:
            guess = os.path.splitext(os.path.basename(path))[0]
            if guess in ("default", "v3"):
                guess = ""
            name, ok = QtWidgets.QInputDialog.getText(
                self, "Install an OBDb signalset", "Make and model, as OBDb names it (e.g. Subaru-Impreza):",
                text=guess)
            if not ok:
                return
        try:
            dest, sigs = obdb.import_file(path, name.strip())
        except (OSError, ValueError) as e:
            self.extended_note.setText(f"Not installed: {e}")
            return
        self._fill_extended()
        self.extended_note.setText(f"Installed {sigs.name}: {sigs.count()} values, in {dest}. From {obdb.CREDIT}: "
                                   "keep its licence and credit if you pass it on.")

    def _extended_picked(self, _i=None):
        if self.scan is not None:
            self.scan.use_extended(self.extended.currentData() or "", self.unconfirmed.isChecked())
            self._apply_extended()
            self._show_report()

    def _apply_extended(self):
        """The Live Data page decodes the signalset's values, and Stream asks for them."""
        cmds = self.obdb_commands
        self.tab.model.use_obdb(self.scan.obdb_decoder() if cmds and self.scan is not None else None)
        from ..core import car_bus
        bus = car_bus.pick(self.scan.report.vin_info) if self.scan is not None else None
        self.tab.model.titles = self.scan.titles() if self.scan is not None else {}
        self.tab.model.use_bus(bus)             # what this model broadcasts, heard between questions
        if bus is not None:
            self.steps.addItem(f"   Live Data also shows what this car broadcasts: {bus.name}, "
                               f"{len(bus.values)} values (nothing is sent for them)")
        st = self.tab._streamer
        if st is not None:
            st.extra = cmds
            st.listen = self.tab.bus_listener()
            self.tab.recall_car()
        r = self.report
        if r is not None:
            self.extended_note.setText(f"{r.extended or 'none'}: {r.extended_why}"
                                       + (f". From {obdb.CREDIT}. Live Data shows them; Stream asks for them."
                                          if r.extended else ""))

    def note_memory(self, text: str):
        """What was remembered about this car, as a step (and in the note under the picker)."""
        if text:
            self.steps.addItem(f"   Extended live data: {text}; not asked again (Forget what this car refused: ask "
                               "them all)")

    def forget_car(self, _checked=False):
        from ..core import car_memory
        r = self.report
        gone = car_memory.forget(r.vin) if r is not None and r.vin else False
        if self.tab._streamer is not None:
            self.tab._streamer.forget()
        self.extended_note.setText("Forgot what this car refused: every value is asked again."
                                   if gone or self.tab._streamer is not None else "Nothing remembered for this car.")

    # --- state ---
    @property
    def running(self) -> bool:
        return self.scan is not None and self._timer.isActive()

    def update_enabled(self):
        idle = self.tab.can_talk and not self.tab._jobs
        self.scan_btn.setEnabled(idle)
        self.full_btn.setEnabled(idle)
        self.stop_btn.setEnabled(self.running)
        has = self.report is not None and bool(self.report.modules)
        self.save_btn.setEnabled(self.report is not None and not self.running)
        self.clear_all_btn.setEnabled(idle and has)
        m = self._selected_module()
        c = self._selected_code()
        self.clear_btn.setEnabled(idle and m is not None and m.protocol in ("uds", "kwp", "obd"))
        self.snapshot_btn.setEnabled(idle and m is not None and m.protocol == "uds" and c is not None
                                     and "-" in c.code)

    def reset(self):
        """A new connection: the old scan doesn't describe it."""
        self.stop()
        self.scan, self.report = None, None
        self._modules, self._codes = [], []
        self.modules.setRowCount(0)
        self.codes.setRowCount(0)
        self.steps.clear()
        self.help.clear()
        self.identity.setText("")
        self._fill_extended()
        self.tab.model.use_obdb(None)
        self.tab.model.use_bus(None)
        self.summary.setText("Press Scan vehicle: it finds the modules and reads their codes. Nothing is changed.")
        self.update_enabled()

    # --- scanning ---
    def start(self, full: bool):
        if not self.tab.can_talk or self.tab._jobs:
            return
        self.tab.stop_stream()
        self.steps.clear()
        self.modules.setRowCount(0)
        self.codes.setRowCount(0)
        self.help.clear()
        self.summary.setText("Scanning" + (" every address" if full else "") + "… reads only, nothing is changed.")

        def on_step(step):
            self.tab._done.emit((self._add_step, step))

        choice = self.extended.currentData() or ""
        unconfirmed = self.unconfirmed.isChecked()

        def work(client):
            self.scan = carscan.CarScan(self.tab.ctx.session, full=full, obd_client=client, on_step=on_step,
                                        extended_choice=choice,
                                        extended_unconfirmed=unconfirmed)
            return self.scan.run()

        self._timer.start()
        self.progress.setValue(0)
        self.progress.show()
        self.tab._job("scanning the vehicle", work, self._scanned)
        self.update_enabled()

    def stop(self):
        if self.scan is not None:
            self.scan.stop()

    def _tick(self):
        if self.scan is not None:
            done, total = self.scan.progress
            if total:
                self.progress.setMaximum(total)
                self.progress.setValue(done)
                self.progress.setFormat(f"{done}/{total} addresses")
        self.stop_btn.setEnabled(True)

    def _add_step(self, step):
        it = QtWidgets.QListWidgetItem(step.line())
        if step.kind == carscan.WARN:
            bg, fg = themes.tint("caution")
            it.setBackground(bg)
            it.setForeground(fg)
        self.steps.addItem(it)
        self.steps.scrollToBottom()

    def _scanned(self, report: carscan.CarReport):
        self._timer.stop()
        self.progress.hide()
        self.report = report
        self._apply_extended()
        self._show_report()
        n = report.code_count()
        self.tab.ctx.status_message.emit(f"Vehicle scan: {len(report.modules)} module(s), {n} code(s)")
        self.update_enabled()

    def _finished_job(self):
        """The tab's job ended some other way (an error): stop the progress display."""
        self._timer.stop()
        self.progress.hide()
        self.update_enabled()

    # --- showing ---
    def _show_report(self, keep: int = 0):
        r = self.report
        bits = [f"<b>{html.escape(r.vehicle())}</b>" + (f" &nbsp; VIN {r.vin}" if r.vin else "")]
        bits.append(f"OBD-II: {html.escape(r.obd or 'no answer')}. Vehicle library: "
                    f"{html.escape(r.maker or 'none for this make')}.")
        bits.append(f"{len(r.modules)} module(s), {r.code_count()} code(s); {r.asked} address(es) asked"
                    + (" (full scan)" if r.full else ""))
        if r.vin_info is not None:
            bits += [html.escape(n) for n in r.vin_info.notes()]
        bits += [f"<i>Not done: {html.escape(g)}</i>" for g in r.gaps]
        self.summary.setText("<br>".join(bits))
        self._modules = list(r.modules)
        self.modules.setRowCount(len(self._modules))
        for i, m in enumerate(self._modules):
            codes = "not read" if m.codes is None else str(len(m.active_codes()))
            how = "it says so" if m.kind_sure else (m.kind_why or m.found_by)
            cells = [m.title(), m.where(), (m.protocol or "?").upper(), codes, how]
            for c, text in enumerate(cells):
                it = item(text)
                if m.active_codes():
                    bg, fg = themes.tint(BAD if any(x.state == "Active" for x in m.codes) else WARN)
                    it.setBackground(bg)
                    it.setForeground(fg)
                if c == 0 and not m.kind_sure:
                    f = it.font()
                    f.setItalic(True)
                    it.setFont(f)
                    it.setToolTip("A best guess: " + (m.kind_why or "nothing it said names it"))
                self.modules.setItem(i, c, it)
        if self._modules:
            self._select(self.modules, min(keep, len(self._modules) - 1))
        else:
            self.codes.setRowCount(0)
            self.help.setHtml("<p>No module answered. Is the key on (engine off or running)? On a Bluetooth "
                              "adapter, is it pushed fully into the socket under the dash?</p>")

    @staticmethod
    def _select(table, row: int):
        sm = table.selectionModel()
        sm.select(table.model().index(row, 0), QtCore.QItemSelectionModel.SelectionFlag.ClearAndSelect
                  | QtCore.QItemSelectionModel.SelectionFlag.Rows)

    def _selected_module(self) -> carscan.Module | None:
        rows = self.modules.selectionModel().selectedRows() if self.modules.selectionModel() else []
        i = rows[0].row() if rows else -1
        return self._modules[i] if 0 <= i < len(self._modules) else None

    def _selected_code(self) -> carscan.Code | None:
        rows = self.codes.selectionModel().selectedRows() if self.codes.selectionModel() else []
        i = rows[0].row() if rows else -1
        return self._codes[i] if 0 <= i < len(self._codes) else None

    def _module_selected(self):
        m = self._selected_module()
        self._codes = list(m.codes or []) if m else []
        rows = [[c.code, c.state, c.text] for c in self._codes]
        self.codes.setRowCount(len(rows) or 1)
        if not rows:
            self.codes.setItem(0, 0, item(""))
            self.codes.setItem(0, 1, item(""))
            self.codes.setItem(0, 2, item("No codes." if m is not None and m.codes is not None else
                                          "Codes not read" + (f": {m.codes_error}" if m and m.codes_error else ".")))
        for r, cells in enumerate(rows):
            for c, text in enumerate(cells):
                it = item(text)
                if self._codes[r].state == "Active":
                    bg, fg = themes.tint(BAD)
                    it.setBackground(bg)
                    it.setForeground(fg)
                self.codes.setItem(r, c, it)
        if m is None:
            self.identity.setText("")
        else:
            lines = [f"<b>{html.escape(m.title())}</b> at {m.where()}"
                     + (f", calls itself '{html.escape(m.name)}'" if m.name else "")]
            if not m.kind_sure:
                lines.append("<i>What it is, is a best guess: "
                             + html.escape(m.kind_why or "nothing it said names it") + "</i>")
            lines += [f"{html.escape(label)}: {html.escape(text)}" for label, text in m.identity]
            self.identity.setText("<br>".join(lines))
        if self._codes:
            self._select(self.codes, 0)
        self._code_selected()           # row 0 may have been selected already: no change signal

    def _code_selected(self):
        c = self._selected_code()
        m = self._selected_module()
        if c is None or m is None:
            self.help.clear()
        else:
            self.help.setHtml(code_help_html(c.code, c.text, c.state, c.words, m.snapshots.get(c.code, ())))
        self.update_enabled()

    # --- actions ---
    def read_snapshot(self):
        m, c = self._selected_module(), self._selected_code()
        if m is None or c is None or self.scan is None:
            return

        def done(_snap):
            self._code_selected()
        self.tab._job(f"reading the snapshot of {c.code}", lambda _client: self.scan.read_snapshot(m, c.code), done)

    def _row_of(self, m) -> int:
        return self._modules.index(m) if m in self._modules else 0

    def clear_module(self):
        m = self._selected_module()
        if m is None or self.scan is None:
            return
        what = f"{m.title()} ({m.where()})"
        text = carscan.CLEAR_WARNING.format(what=what)
        if m.protocol == "obd":
            text += "\n\nThis module speaks only OBD-II: the clear is OBD-II Mode 04, which clears every " \
                    "emissions module."
        if not self.tab._confirm("Clear trouble codes", text):
            return
        row = self._row_of(m)

        def work(_client):
            ok, msg = self.scan.clear(m)
            self.scan.reread(m)
            return ok, msg

        def done(res):
            ok, msg = res
            left = m.active_codes()
            line = f"Clear {what}: " + ("done" if ok else f"refused ({msg})") + "; " + \
                (f"{len(left)} code(s) still there (the fault is still present?)" if left else "no codes now")
            self._add_step(carscan.Step(0, carscan.DONE if ok else carscan.WARN, line))
            self.tab.ctx.status_message.emit(line)
            self._show_report(row)
        self.tab._job(f"clearing {what}", work, done)

    def clear_all(self):
        if self.scan is None or not self.tab._confirm("Clear all trouble codes", carscan.CLEAR_ALL_WARNING):
            return

        def done(results: dict):
            for where, (ok, msg) in results.items():
                self._add_step(carscan.Step(0, carscan.DONE if ok else carscan.WARN,
                                            f"Clear {where}: " + ("done" if ok else f"refused ({msg})")))
            left = self.report.code_count()
            self.tab.ctx.status_message.emit(f"Clear all codes: {len(results)} module(s) asked, "
                                             f"{left} code(s) still there")
            self._show_report()
        self.tab._job("clearing every module", lambda _client: self.scan.clear_all(), done)

    def save(self):
        if self.report is None:
            return
        try:
            path = carscan.save_report(self.report)
        except OSError as e:
            self.tab.ctx.status_message.emit(f"Couldn't save the report: {e}")
            self._add_step(carscan.Step(0, carscan.WARN, f"Couldn't save the report: {e}"))
            return
        self._add_step(carscan.Step(0, carscan.DONE, f"Report saved: {path}"))
        self.tab.ctx.status_message.emit(f"Vehicle scan saved: {path}")
