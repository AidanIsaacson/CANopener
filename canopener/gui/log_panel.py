"""The Log tool: a sidebar to plan, record, timestamp, edit and save captures.

Idle:       name the job, note the concern, plan timestamps (or load a template).
Recording:  Start/Stop and Timestamp keys (Enter / Space by default), number keys tag a
            specific timestamp, Backspace undoes the last tag.
Stopped:    relabel / delete / reorder / add notes, then Save, Save As or Discard. Saving a long
            capture offers to trim it to the stretch around its timestamps (Trim… any time).
Saved:      Upload sends it to the upload server (core/upload.py); Machine… works in every state.

All capture logic lives in ``canopener.core.capture``; this is only the screen for it.
"""

import os
import time

from ..core import capture as cap
from ..core import capture_triggers as trig
from ..core import config, report, upload
from ..core.capture import Capture, fmt_elapsed
from . import themes
from .hotkeys import typing
from .qt import Qt, QtCore, QtGui, QtWidgets, Signal

BIG = "font-size: 13pt; font-weight: bold; padding: 8px;"


def _solid(kind: str) -> str:
    """A big solid button in a status / accent colour that follows the colour theme."""
    return BIG + themes.fill_style(kind) + " border-radius: 6px;"

COL_NUM, COL_NAME, COL_TIME, COL_NOTE = range(4)


class LogPanel(QtWidgets.QDockWidget):
    open_capture_log = Signal(str)       # ask the main window to decode a capture's log offline
    export_requested = Signal()
    keys_requested = Signal()
    recording_changed = Signal(bool)     # a capture started / stopped (OBD-II starts polling)
    upload_settings_requested = Signal()

    def __init__(self, ctx, hotkeys, settings: QtCore.QSettings, meta_fn, parent=None):
        super().__init__("Log", parent)
        self.setObjectName("log_panel")
        self.ctx = ctx
        self.hotkeys = hotkeys
        self.settings = settings
        self.meta_fn = meta_fn              # () -> dict describing the connection, for capture.json
        self.status_extra = None            # () -> a line for the status while recording (e.g. OBD-II polling)
        self.extra_reports = None           # () -> {file name: text} saved with the capture
        self.uploads: upload.UploadQueue | None = None     # set by the main window
        self.upload_settings = None         # the core Settings the queue reads
        self.obd_info = None                # () -> ObdSniffer.info, for the machine details' VIN
        self._flash: tuple[int, float] | None = None
        self._rebuilding = False
        self._watch: trig.Watch | None = None   # timestamps the bus sets while recording
        self._watch_session = None
        self._watch_timer = QtCore.QTimer(self)
        self._watch_timer.setInterval(200)
        self._watch_timer.timeout.connect(self._drain_watch)
        plan = settings.value("log/plan")
        self.capture = Capture(plan=list(plan) if isinstance(plan, list) else
                               ([str(plan)] if isinstance(plan, str) and plan else []))
        self.ctx.capture = self.capture
        self.setFeatures(QtWidgets.QDockWidget.DockWidgetFeature.DockWidgetClosable
                         | QtWidgets.QDockWidget.DockWidgetFeature.DockWidgetMovable)
        self._build()
        self.hotkeys.triggered.connect(self.handle_action)
        ctx.session_changed.connect(self._session_changed)
        self._sync()

    # ------------------------------------------------------------------
    # construction
    # ------------------------------------------------------------------
    def _build(self):
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(8, 6, 8, 6)

        self.state_label = QtWidgets.QLabel()
        self.state_label.setStyleSheet("font-size: 14pt; font-weight: bold;")
        lay.addWidget(self.state_label)
        self.detail_label = QtWidgets.QLabel()
        self.detail_label.setStyleSheet("color: gray")
        lay.addWidget(self.detail_label)

        self.name = QtWidgets.QLineEdit()
        self.name.setPlaceholderText("Job / machine (e.g. 'Unit 14 - shuts down after 10 min')")
        self.name.textChanged.connect(self._name_changed)
        lay.addWidget(self.name)
        self.notes = QtWidgets.QPlainTextEdit()
        self.notes.setPlaceholderText("Customer concern / notes")
        self.notes.setMaximumHeight(70)
        self.notes.textChanged.connect(self._notes_changed)
        lay.addWidget(self.notes)
        ml = QtWidgets.QHBoxLayout()
        self.machine_label = QtWidgets.QLabel()
        self.machine_label.setWordWrap(True)
        ml.addWidget(self.machine_label, 1)
        self.machine_btn = QtWidgets.QPushButton("Machine…")
        self.machine_btn.setToolTip("Make, model, serial, hours, the concern and what to look at in the data "
                                    "(can be filled in from the bus)")
        self.machine_btn.clicked.connect(self.edit_machine)
        ml.addWidget(self.machine_btn)
        lay.addLayout(ml)

        tl = QtWidgets.QHBoxLayout()
        self.templates = QtWidgets.QComboBox()
        self.templates.setToolTip("Saved timestamp lists")
        tl.addWidget(self.templates, 1)
        self.load_tpl = QtWidgets.QPushButton("Load")
        self.load_tpl.clicked.connect(self._load_template)
        tl.addWidget(self.load_tpl)
        self.save_tpl = QtWidgets.QPushButton("Save as…")
        self.save_tpl.setToolTip("Save this timestamp list as a template")
        self.save_tpl.clicked.connect(self._save_template)
        tl.addWidget(self.save_tpl)
        self.del_tpl = QtWidgets.QToolButton()
        self.del_tpl.setText("✕")
        self.del_tpl.setToolTip("Delete the selected template (built-in ones can't be deleted)")
        self.del_tpl.clicked.connect(self._delete_template)
        tl.addWidget(self.del_tpl)
        lay.addLayout(tl)
        self._fill_templates()
        self.auto_btn = QtWidgets.QPushButton()
        self.auto_btn.setToolTip("Timestamps the bus sets while recording: a fault code appearing, or a button you "
                                 "pick being pressed (each named after what set it)")
        self.auto_btn.clicked.connect(self.edit_auto_timestamps)
        lay.addWidget(self.auto_btn)
        self._auto_label()

        self.table = QtWidgets.QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["#", "Timestamp", "Time", "Note"])
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(26)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(COL_NUM, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(COL_NAME, QtWidgets.QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(COL_TIME, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(COL_NOTE, QtWidgets.QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(COL_NOTE, 90)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.DoubleClicked
                                   | QtWidgets.QAbstractItemView.EditTrigger.EditKeyPressed)
        self.table.itemChanged.connect(self._item_changed)
        lay.addWidget(self.table, 1)

        rl = QtWidgets.QHBoxLayout()
        self.row_buttons = {}
        for key, text, tip, fn in (
            ("add", "+", "Add a timestamp to the list and type its name",
             lambda: self._add_planned(name_it=not self.recording)),
            ("del", "−", "Delete the selected timestamp", self._delete_row),
            ("up", "↑", "Move up", lambda: self._move(-1)),
            ("down", "↓", "Move down", lambda: self._move(1)),
            ("untag", "Clear time", "Remove the time from the selected timestamp (keeps it in the plan)",
             self._untag_row),
        ):
            b = QtWidgets.QToolButton()
            b.setText(text)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            rl.addWidget(b)
            self.row_buttons[key] = b
        rl.addStretch(1)
        lay.addLayout(rl)

        self.start_btn = QtWidgets.QPushButton()
        self.start_btn.setMinimumHeight(58)
        self.start_btn.clicked.connect(lambda: self.handle_action("start_stop"))
        lay.addWidget(self.start_btn)
        self.stamp_btn = QtWidgets.QPushButton()
        self.stamp_btn.setMinimumHeight(58)
        self.stamp_btn.clicked.connect(lambda: self.handle_action("timestamp"))
        lay.addWidget(self.stamp_btn)
        self.undo_btn = QtWidgets.QPushButton()
        self.undo_btn.clicked.connect(lambda: self.handle_action("undo"))
        lay.addWidget(self.undo_btn)

        self.save_row = QtWidgets.QWidget()
        sl = QtWidgets.QHBoxLayout(self.save_row)
        sl.setContentsMargins(0, 0, 0, 0)
        self.save_btn = QtWidgets.QPushButton("Save")
        self.save_btn.setStyleSheet("font-weight: bold; padding: 6px;")
        self.save_btn.clicked.connect(lambda: self.save())
        self.save_as_btn = QtWidgets.QPushButton("Save As…")
        self.save_as_btn.clicked.connect(self.save_as)
        self.discard_btn = QtWidgets.QPushButton("Discard")
        self.discard_btn.clicked.connect(self.discard)
        self.trim_btn = QtWidgets.QPushButton("Trim…")
        self.trim_btn.setToolTip("Keep only the stretch around your timestamps")
        self.trim_btn.clicked.connect(self.trim)
        for b in (self.save_btn, self.save_as_btn, self.trim_btn, self.discard_btn):
            sl.addWidget(b)
        lay.addWidget(self.save_row)

        self.saved_row = QtWidgets.QWidget()
        svl = QtWidgets.QHBoxLayout(self.saved_row)
        svl.setContentsMargins(0, 0, 0, 0)
        open_btn = QtWidgets.QPushButton("Open folder")
        open_btn.clicked.connect(self._open_folder)
        view_btn = QtWidgets.QPushButton("View data")
        view_btn.setToolTip("Open this capture's log in the other tabs (disconnects from the bus)")
        view_btn.clicked.connect(lambda: self.capture.log_path and self.open_capture_log.emit(self.capture.log_path))
        new_btn = QtWidgets.QPushButton("New capture")
        new_btn.clicked.connect(self.new_capture)
        self.trim_saved_btn = QtWidgets.QPushButton("Trim…")
        self.trim_saved_btn.setToolTip("Keep only the stretch around your timestamps, and re-save")
        self.trim_saved_btn.clicked.connect(self.trim)
        self.upload_btn = QtWidgets.QPushButton("⇪ Upload")
        self.upload_btn.setToolTip("Send this capture to the upload server (Log > Upload settings…)")
        self.upload_btn.clicked.connect(self.upload)
        for b in (open_btn, view_btn, self.trim_saved_btn, self.upload_btn, new_btn):
            svl.addWidget(b)
        lay.addWidget(self.saved_row)
        self.upload_label = QtWidgets.QLabel()
        self.upload_label.setWordWrap(True)
        self.upload_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.upload_label)

        line = QtWidgets.QFrame()
        line.setFrameShape(QtWidgets.QFrame.Shape.HLine)
        lay.addWidget(line)
        fl = QtWidgets.QHBoxLayout()
        self.folder_label = QtWidgets.QLabel()
        self.folder_label.setWordWrap(True)
        self.folder_label.setStyleSheet("color: gray")
        fl.addWidget(self.folder_label, 1)
        change = QtWidgets.QPushButton("Change…")
        change.setToolTip("Choose where captures and reports are saved")
        change.clicked.connect(self._change_folder)
        fl.addWidget(change)
        lay.addLayout(fl)

        bl = QtWidgets.QHBoxLayout()
        export = QtWidgets.QPushButton("⏏  Export Logs…")
        export.setStyleSheet("font-weight: bold; padding: 6px;")
        export.setToolTip("Copy this session's captures and reports to a USB drive or a folder")
        export.clicked.connect(self.export_requested.emit)
        bl.addWidget(export, 1)
        open_saved = QtWidgets.QPushButton("Open…")
        open_saved.setToolTip("Open a saved capture to view, relabel and re-save it")
        open_saved.clicked.connect(self.open_saved)
        bl.addWidget(open_saved)
        keys = QtWidgets.QPushButton("Keys…")
        keys.setToolTip("Change the Log tool keys")
        keys.clicked.connect(self.keys_requested.emit)
        bl.addWidget(keys)
        lay.addLayout(bl)
        self.keys_label = QtWidgets.QLabel()
        self.keys_label.setWordWrap(True)
        self.keys_label.setStyleSheet("color: gray; font-size: 9pt")
        lay.addWidget(self.keys_label)

        # Scrollable, so the panel never sets the window's minimum height: on a 1280x720 laptop the
        # whole window has ~650 px under the title bar and taskbar, and this panel alone wants ~530.
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(w)
        scroll.setMinimumWidth(w.minimumSizeHint().width()
                               + scroll.style().pixelMetric(QtWidgets.QStyle.PixelMetric.PM_ScrollBarExtent))
        self.setWidget(scroll)
        self.setMinimumWidth(330)

    # ------------------------------------------------------------------
    # actions (buttons and hotkeys both end up here)
    # ------------------------------------------------------------------
    @property
    def recording(self) -> bool:
        return self.capture.state == cap.RECORDING

    def handle_action(self, action: str):
        c = self.capture
        if action == "start_stop":
            self.stop() if self.recording else self.start()
        elif action == "timestamp":
            if self.recording:
                self._tagged(c.tag_next())
            elif c.state == cap.IDLE:
                self._add_planned(name_it=True)
        elif action == "add_timestamp":
            if c.state == cap.SAVED:
                self._message("This capture is saved - press New capture to plan the next one")
            else:
                # While recording, just add it: typing a name would pause the other keys.
                self._add_planned(name_it=not self.recording)
        elif action == "undo":
            if self.recording and c.undo_last() is not None:
                self._sync()
        elif action.startswith("tag_") and self.recording:
            i = c.tag(int(action[4:]) - 1)
            if i is None:
                self._message(f"There's no timestamp {action[4:]} in the list")
            else:
                self._tagged(i)

    def _tagged(self, index: int):
        self._flash = (index, time.monotonic())
        self._sync()
        self._message(f"Tagged {self.capture.title(index)} at "
                      f"{fmt_elapsed(self.capture.markers[index].t - self.capture.started)}")

    def start(self):
        s = self.ctx.session
        serial = getattr(self.ctx, "serial", None)
        if s is not None and s.offline:
            s = None
        if s is None and serial is None:
            self._message("Connect to a bus (or the simulator) first")
            return
        if self.capture.state == cap.STOPPED:
            # A fresh start while the last capture is unsaved: keep it (it can still be
            # reopened and edited) rather than make anyone deal with a dialog mid-job.
            folder = self.save(quiet=True)
            if folder is None:
                return
        if self.capture.state == cap.SAVED:
            self.new_capture()
        try:
            hub = getattr(self.ctx, "hub", None)
            self.capture.start(s, config.logs_dir(), self.meta_fn(),
                               measurements=hub if hub is not None and hub.sources() else None, serial=serial)
        except (OSError, ValueError) as e:
            QtWidgets.QMessageBox.critical(self, "Start capture", str(e))
            return
        self.settings.setValue("log/plan", self.capture.plan_labels())
        self._start_watch(s)
        self.start_btn.setFocus()               # out of any text box, so the keys work
        self._sync()
        self._message("Recording")
        self.recording_changed.emit(True)

    def stop(self):
        if not self.recording:
            return
        self._drain_watch()
        self._stop_watch()
        self.capture.stop()
        self.recording_changed.emit(False)
        self._sync()
        self._message("Stopped - edit the timestamps if needed, then Save")

    # --- timestamps the bus sets (core.capture_triggers) ---
    def _core_settings(self):
        from ..core.settings import Settings
        return self.upload_settings or Settings()

    def _auto_label(self):
        n = len(trig.load(self._core_settings()))
        self.auto_btn.setText(f"Auto timestamps… ({n} set)" if n else "Auto timestamps…")

    def _start_watch(self, session):
        self._stop_watch()
        triggers = trig.load(self._core_settings())
        if not triggers or session is None:
            return
        self._watch, self._watch_session = trig.Watch(triggers), session
        session.add_listener(self._watch.feed)
        self._watch_timer.start()
        if self._watch.missing:
            self._message("No timestamps from " + ", ".join(t.signal for t in self._watch.missing)
                          + ": not on this profile")

    def _stop_watch(self):
        self._watch_timer.stop()
        if self._watch is not None and self._watch_session is not None:
            self._watch_session.remove_listener(self._watch.feed)
        self._watch, self._watch_session = None, None

    def _drain_watch(self):
        if self._watch is None:
            return
        events = self._watch.take()
        if events and self.recording:
            added = trig.apply(self.capture, events)
            self._flash = (added[-1], time.monotonic())
            self._sync()
            self._message("Timestamp set by the bus: " + self.capture.markers[added[-1]].label)

    def edit_auto_timestamps(self):
        settings = self._core_settings()
        current = trig.load(settings)
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle("Auto timestamps")
        lay = QtWidgets.QVBoxLayout(dlg)
        lay.addWidget(QtWidgets.QLabel("While recording, these add a timestamp by themselves, named after what set "
                                       "it.\nPick a spare button on the machine and press it when the fault happens."))
        fault = QtWidgets.QCheckBox("When a fault code appears (a CANopen EMCY, or a new J1939 DM1 code)")
        fault.setChecked(any(t.kind == trig.FAULT for t in current))
        lay.addWidget(fault)
        lay.addWidget(QtWidgets.QLabel("When one of these turns on (switches and states in the profile in use):"))
        lst = QtWidgets.QListWidget()
        chosen = {t.signal for t in current if t.kind == trig.SIGNAL}
        names = [s.name for s in trig.candidates()]
        for name in sorted(chosen - set(names)) + names:        # ones not on this profile stay listed
            it = QtWidgets.QListWidgetItem(name)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if name in chosen else Qt.CheckState.Unchecked)
            lst.addItem(it)
        lay.addWidget(lst, 1)
        box = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok
                                         | QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        box.accepted.connect(dlg.accept)
        box.rejected.connect(dlg.reject)
        lay.addWidget(box)
        dlg.resize(460, 420)
        if dlg.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return
        out = [trig.Trigger(trig.FAULT)] if fault.isChecked() else []
        out += [trig.Trigger(trig.SIGNAL, lst.item(i).text()) for i in range(lst.count())
                if lst.item(i).checkState() == Qt.CheckState.Checked]
        trig.save(settings, out)
        self._auto_label()
        if self.recording:
            self._start_watch(self.ctx.session)

    def save(self, parent_dir: str | None = None, quiet: bool = False) -> str | None:
        c = self.capture
        if c.state not in (cap.STOPPED, cap.SAVED):
            return None
        if not quiet and c.state == cap.STOPPED and self._worth_trimming():
            if self._offer_trim(offer_save_all=True) is None:
                return None                     # cancelled: nothing saved, nothing trimmed
        extra = {}
        res = self.ctx.result
        if res is not None and not res.offline and c.started and res.finished >= c.started:
            extra["report.txt"] = report.build_report(res, self.ctx.session, full=True, system=self.ctx.units)
        if self.extra_reports is not None:
            extra.update(self.extra_reports())
        dlg = QtWidgets.QProgressDialog("Writing summary and live-data spreadsheet…", None, 0, 100, self)
        dlg.setWindowModality(Qt.WindowModality.WindowModal)
        dlg.setMinimumDuration(400)

        def progress(i, n):
            dlg.setValue(int(i * 100 / max(n, 1)))
            QtWidgets.QApplication.processEvents()

        try:
            folder = c.save(parent_dir, extra_files=extra, system=self.ctx.units, progress=progress)
        except OSError as e:
            QtWidgets.QMessageBox.critical(self, "Save capture", str(e))
            return None
        finally:
            dlg.close()
        if folder not in self.ctx.saved_paths:
            self.ctx.saved_paths.append(folder)
        cap.remember_machine(c.machine)
        queued = upload.after_save(self.uploads, self.upload_settings, folder) if self.uploads else None
        self._sync()
        self._message(f"Saved {os.path.basename(folder)}" + (" (start pressed)" if quiet else "")
                      + (", queued for upload" if queued else ""))
        return folder

    # ------------------------------------------------------------------
    # machine details and uploading
    # ------------------------------------------------------------------
    def edit_machine(self):
        from .machine_dialog import MachineDialog
        self._commit_editor()
        dlg = MachineDialog(self.capture, self.ctx.session, self.obd_info, self)
        if dlg.exec():
            self._sync()
            self._message("Machine details saved" if self.capture.folder else "Machine details set for this capture")

    def upload(self):
        c = self.capture
        if self.uploads is None or c.state != cap.SAVED or not c.folder:
            return
        if upload.target(self.upload_settings) is None:
            self.upload_settings_requested.emit()
            if upload.target(self.upload_settings) is None:
                return
        try:
            self.uploads.enqueue(c.folder)
        except upload.UploadError as e:
            QtWidgets.QMessageBox.warning(self, "Upload", str(e))
            return
        self.uploads.retry_now()
        self._sync_upload()
        self._message("Queued for upload")

    def _sync_upload(self):
        c = self.capture
        st = self.uploads.status(c.folder) if self.uploads and c.state == cap.SAVED else upload.Status()
        text = st.text
        if st.state == upload.DONE and st.url and not st.stale:
            text += f"\n{st.url}"
        elif not st.state and self.uploads and c.state == cap.SAVED:
            waiting = self.uploads.waiting()
            text = f"{waiting} other capture(s) waiting to upload" if waiting else ""
        if self.upload_label.text() != text:
            self.upload_label.setText(text)
            kind = {"done": "ok", "failed": "bad"}.get(st.state, "")
            self.upload_label.setStyleSheet(themes.fill_style(kind) + " padding: 4px; border-radius: 4px;"
                                            if kind and not st.stale else "color: gray")
        self.upload_label.setVisible(bool(text))
        busy = st.state in (upload.QUEUED, upload.UPLOADING)
        self.upload_btn.setEnabled(not busy)
        self.upload_btn.setText("⇪ Upload again" if st.state == upload.DONE else "⇪ Upload")

    # ------------------------------------------------------------------
    # trimming
    # ------------------------------------------------------------------
    def _worth_trimming(self) -> bool:
        """Offer the trim on Save when it would cut at least a minute (with the remembered margins)."""
        c = self.capture
        try:
            before = float(self.settings.value("log/trim_before", cap.TRIM_BEFORE / 60)) * 60
            after = float(self.settings.value("log/trim_after", cap.TRIM_AFTER / 60)) * 60
        except (TypeError, ValueError):
            before, after = cap.TRIM_BEFORE, cap.TRIM_AFTER
        window = c.trim_window(before, after)
        return window is not None and c.elapsed() - (window[1] - window[0]) >= 60

    def _offer_trim(self, offer_save_all: bool) -> str | None:
        """Show the trim dialog. Returns "trimmed", "all" (save untrimmed) or None (cancelled)."""
        from .trim_dialog import SAVE_ALL, TRIM, TrimDialog
        dlg = TrimDialog(self.capture, self.settings, offer_save_all, self)
        r = dlg.exec()
        if r == SAVE_ALL:
            return "all"
        if r != TRIM:
            return None
        before, after = dlg.margins
        try:
            kept, dropped = self.capture.trim(before, after, keep_full=dlg.keep_full.isChecked())
        except (OSError, ValueError) as e:
            QtWidgets.QMessageBox.critical(self, "Trim capture", str(e))
            return None
        self._sync()
        self._message(f"Trimmed: kept {kept:,} frames, cut {dropped:,}")
        return "trimmed"

    def trim(self):
        """The Trim… button: trim now (a saved capture is re-saved so its files match)."""
        c = self.capture
        if c.state not in (cap.STOPPED, cap.SAVED) or not c.tagged():
            return
        if self._offer_trim(offer_save_all=False) == "trimmed" and c.state == cap.SAVED:
            self.save()

    def save_as(self):
        start = self.capture.root or config.logs_dir()
        d = QtWidgets.QFileDialog.getExistingDirectory(self, "Save capture into folder", start)
        if d:
            self.save(d)

    def discard(self):
        if self.capture.state != cap.STOPPED:
            return
        if QtWidgets.QMessageBox.question(self, "Discard capture",
                                          "Delete this recording and its timestamps?") \
                != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        plan = self.capture.fresh_copy()
        self.capture.discard()
        self._set_capture(plan)
        self._message("Capture discarded")

    def new_capture(self):
        self._set_capture(self.capture.fresh_copy())

    def _set_capture(self, c: Capture):
        self.capture = c
        self.ctx.capture = c
        self._flash = None
        self._sync()

    # ------------------------------------------------------------------
    # opening saved / recovering pending captures
    # ------------------------------------------------------------------
    def open_saved(self, folder: str | None = None):
        if self.recording:
            self._message("Stop the current capture first")
            return
        if self.capture.state == cap.STOPPED and not self.confirm_unsaved():
            return
        if folder is None:
            folder = QtWidgets.QFileDialog.getExistingDirectory(self, "Open capture folder", config.logs_dir())
            if not folder:
                return
        try:
            c = Capture.load(folder)
        except (OSError, ValueError) as e:
            QtWidgets.QMessageBox.critical(self, "Open capture", f"Not a capture folder:\n{e}")
            return
        self._set_capture(c)
        self.show()

    def check_pending(self):
        """Offer to recover captures that were never saved (app closed or crashed)."""
        for folder in cap.pending_captures():
            try:
                c = Capture.load(folder)
            except Exception:           # unreadable (or from a newer version): never block startup
                continue
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(c.started or 0))
            box = QtWidgets.QMessageBox(self)
            box.setWindowTitle("Unsaved capture")
            box.setText(f"Found an unsaved capture from {when}"
                        + (f" ({c.name})" if c.name else "") + f", {len(c.tagged())} timestamp(s).")
            recover = box.addButton("Recover", QtWidgets.QMessageBox.ButtonRole.AcceptRole)
            box.addButton("Later", QtWidgets.QMessageBox.ButtonRole.RejectRole)
            delete = box.addButton("Delete", QtWidgets.QMessageBox.ButtonRole.DestructiveRole)
            box.exec()
            if box.clickedButton() is recover:
                self._set_capture(c)
                self.show()
                return
            if box.clickedButton() is delete:
                c.discard()

    def confirm_unsaved(self) -> bool:
        """Before closing / replacing an unsaved capture. False = cancel."""
        if self.recording:
            self.stop()
        if self.capture.state != cap.STOPPED:
            return True
        r = QtWidgets.QMessageBox.question(
            self, "Unsaved capture", "Save the capture you just recorded?",
            QtWidgets.QMessageBox.StandardButton.Save | QtWidgets.QMessageBox.StandardButton.Discard
            | QtWidgets.QMessageBox.StandardButton.Cancel, QtWidgets.QMessageBox.StandardButton.Save)
        if r == QtWidgets.QMessageBox.StandardButton.Save:
            return self.save() is not None
        if r == QtWidgets.QMessageBox.StandardButton.Discard:
            self.capture.discard()
            return True
        return False

    # ------------------------------------------------------------------
    # editing
    # ------------------------------------------------------------------
    def _selected_row(self) -> int | None:
        rows = self.table.selectionModel().selectedRows()
        return rows[0].row() if rows else None

    def owns_name_editor(self, widget) -> bool:
        """True for the text box that opens when editing a timestamp's name (or note)."""
        return isinstance(widget, QtWidgets.QLineEdit) and self.table.isAncestorOf(widget)

    def _commit_editor(self):
        """Keep whatever is typed in an open name box (as Enter would)."""
        w = QtWidgets.QApplication.focusWidget()
        if self.owns_name_editor(w):
            delegate = self.table.itemDelegate()
            delegate.commitData.emit(w)
            delegate.closeEditor.emit(w, QtWidgets.QAbstractItemDelegate.EndEditHint.NoHint)

    def _add_planned(self, name_it: bool = False):
        """Add a timestamp to the list; with ``name_it`` its name box opens ready to type over."""
        self._commit_editor()
        i = self.capture.add_planned()
        self._sync()
        self.table.selectRow(i)
        if self.capture.state == cap.IDLE:
            self.settings.setValue("log/plan", self.capture.plan_labels())
        if name_it:
            item = self.table.item(i, COL_NAME)
            self.table.setCurrentItem(item)
            self.table.scrollToItem(item)
            self.table.editItem(item)           # the placeholder name starts selected: just type

    def _delete_row(self):
        i = self._selected_row()
        if i is not None:
            self.capture.delete(i)
            self._after_edit()

    def _move(self, delta):
        i = self._selected_row()
        if i is not None:
            self.capture.move(i, i + delta)
            self._after_edit()
            self.table.selectRow(max(0, min(i + delta, len(self.capture.markers) - 1)))

    def _untag_row(self):
        i = self._selected_row()
        if i is not None:
            self.capture.clear_tag(i)
            self._after_edit()

    def _after_edit(self):
        if self.capture.state == cap.IDLE:
            self.settings.setValue("log/plan", self.capture.plan_labels())
        self._sync()

    def _item_changed(self, it):
        if self._rebuilding:
            return
        row, col = it.row(), it.column()
        if row >= len(self.capture.markers):
            return
        m = self.capture.markers[row]
        if col == COL_NAME:
            label = it.text().strip()
            if not label:                       # emptied: keep the old name
                self._rebuilding = True
                it.setText(m.label)
                self._rebuilding = False
                return
            if label == m.label:
                return
            self.capture.rename(row, label)
        elif col == COL_NOTE:
            if it.text() == m.note:
                return
            self.capture.set_note(row, it.text())
        else:
            return
        if self.capture.state == cap.IDLE:
            self.settings.setValue("log/plan", self.capture.plan_labels())
        # No table rebuild here: the cell already shows the edit, and Shift+Space may be about
        # to open the next name box. Just refresh what shows the name elsewhere.
        self._sync(table=False)

    def _name_changed(self, text):
        self.capture.name = text
        self.capture._changed()

    def _notes_changed(self):
        self.capture.notes = self.notes.toPlainText()
        self.capture._changed()

    # templates
    def _fill_templates(self):
        self.templates.clear()
        for name in cap.load_templates():
            self.templates.addItem(name)

    def _load_template(self):
        if self.capture.state != cap.IDLE:
            self._message("Templates load into a new capture (press New capture first)")
            return
        name = self.templates.currentText()
        labels = cap.load_templates().get(name)
        if labels is None:
            return
        if self.capture.markers and QtWidgets.QMessageBox.question(
                self, "Load template", f"Replace the current timestamp list with '{name}'?") \
                != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        self.capture.markers = [cap.Marker(label) for label in labels]
        self._after_edit()

    def _save_template(self):
        labels = [m.label for m in self.capture.markers]
        if not labels:
            self._message("Add some timestamps first")
            return
        name, ok = QtWidgets.QInputDialog.getText(self, "Save template", "Template name:",
                                                  text=self.capture.name or "")
        if ok and name.strip():
            cap.save_template(name.strip(), labels)
            self._fill_templates()
            self.templates.setCurrentText(name.strip())

    def _delete_template(self):
        name = self.templates.currentText()
        if cap.delete_template(name):
            self._fill_templates()
        else:
            self._message("Built-in templates can't be deleted")

    # folders
    def _change_folder(self):
        d = QtWidgets.QFileDialog.getExistingDirectory(self, "Save captures and reports in", config.data_dir())
        if d:
            config.set_data_dir(d)
            self.settings.setValue("data_dir", d)
            self._sync()

    def _open_folder(self):
        folder = self.capture.folder or config.logs_dir()
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(config.ensure_dir(folder)))

    def _session_changed(self, session):
        if self.recording and self.capture._session is not session:
            self.stop()
            self._message("Disconnected - capture stopped")
        self._sync()

    def _message(self, text):
        self.ctx.status_message.emit(f"Log: {text}")

    # ------------------------------------------------------------------
    # display
    # ------------------------------------------------------------------
    def _sync(self, table: bool = True):
        """Bring every widget in line with the capture's state."""
        c = self.capture
        idle, rec, stopped, saved = (c.state == s for s in (cap.IDLE, cap.RECORDING, cap.STOPPED, cap.SAVED))
        live = self.ctx.session is not None and not self.ctx.session.offline
        for wdg, text in ((self.name, c.name), (self.notes, c.notes)):
            current = wdg.text() if isinstance(wdg, QtWidgets.QLineEdit) else wdg.toPlainText()
            if current != text:
                wdg.blockSignals(True)
                wdg.setText(text) if isinstance(wdg, QtWidgets.QLineEdit) else wdg.setPlainText(text)
                wdg.blockSignals(False)
        for b in (self.load_tpl, self.templates):
            b.setEnabled(idle)
        summary = c.machine_summary()
        self.machine_label.setText(summary or "No machine details")
        self.machine_label.setStyleSheet("" if summary else "color: gray")

        hk = self.hotkeys.label
        if rec:
            self.start_btn.setText(f"■  STOP   ({hk('start_stop')})")
            self.start_btn.setStyleSheet(_solid("bad"))
            self.stamp_btn.setText(f"⏱  TIMESTAMP   ({hk('timestamp')})\nnext: {c.next_title()}")
        else:
            label = "START NEW" if stopped or saved else "START"
            self.start_btn.setText(f"●  {label}   ({hk('start_stop')})")
            self.start_btn.setStyleSheet(_solid("ok") if live else BIG)
            self.stamp_btn.setText(f"+  ADD TIMESTAMP   ({hk('timestamp')})" if idle else "⏱  TIMESTAMP")
        self.stamp_btn.setStyleSheet(_solid("accent") if (rec or idle) else BIG)
        self.start_btn.setEnabled(live or rec)
        self.stamp_btn.setEnabled(rec or idle)
        self.undo_btn.setText(f"↶  Undo last timestamp   ({hk('undo')})")
        self.undo_btn.setVisible(rec)
        self.save_row.setVisible(stopped)
        self.saved_row.setVisible(saved)
        for b in (self.trim_btn, self.trim_saved_btn):
            b.setEnabled(bool(c.tagged()))

        if table:
            self._rebuild_table()
        self._update_status()
        self.folder_label.setText(f"Saving to: {config.logs_dir()}")
        self._sync_upload()
        self._sync_keys_label()

    def _sync_keys_label(self):
        hk = self.hotkeys.label
        if getattr(self, "_paused_shown", False):
            if self.owns_name_editor(QtWidgets.QApplication.focusWidget()):
                text = (f"Naming a timestamp: type, then {hk('add_timestamp')} for the next one, "
                        "Enter to finish, Esc to cancel")
            else:
                text = "Keys paused while typing - press Esc (or click outside the box) to resume"
        else:
            nums = f"{hk('tag_1')}–{hk('tag_10')}" if hk("tag_1") == "1" and hk("tag_10") == "0" else "number keys"
            text = (f"Keys (while this panel is open): {hk('start_stop')} start/stop · "
                    f"{hk('timestamp')} timestamp · {nums} tag that timestamp · "
                    f"{hk('undo')} undo · {hk('add_timestamp')} add + name a timestamp")
        if self.keys_label.text() != text:
            self.keys_label.setText(text)

    def _rebuild_table(self):
        c = self.capture
        self._rebuilding = True
        t = self.table
        sel = self._selected_row()
        t.setRowCount(len(c.markers))
        nxt = c.next_index() if c.state in (cap.IDLE, cap.RECORDING) else None
        for i, m in enumerate(c.markers):
            num = QtWidgets.QTableWidgetItem(str(i + 1))
            num.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            num.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            title = QtWidgets.QTableWidgetItem(m.label)
            when = QtWidgets.QTableWidgetItem(
                fmt_elapsed(m.t - c.started) if m.tagged and c.started else ("next ▸" if i == nxt else ""))
            when.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            when.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            note = QtWidgets.QTableWidgetItem(m.note)
            for it in (num, title, when, note):
                if i == nxt and c.state == cap.RECORDING:
                    bg, fg = themes.tint("info")
                    it.setBackground(bg)
                    it.setForeground(fg)
                    f = it.font()
                    f.setBold(True)
                    it.setFont(f)
                if not m.tagged and c.state in (cap.STOPPED, cap.SAVED):
                    it.setForeground(QtGui.QColor("gray"))
            t.setItem(i, COL_NUM, num)
            t.setItem(i, COL_NAME, title)
            t.setItem(i, COL_TIME, when)
            t.setItem(i, COL_NOTE, note)
        if sel is not None and sel < t.rowCount():
            t.selectRow(sel)
        if nxt is not None and c.state == cap.RECORDING:
            t.scrollToItem(t.item(nxt, COL_NAME))
        self._rebuilding = False

    def _update_status(self):
        c = self.capture
        if c.state == cap.RECORDING:
            self.state_label.setText(f"● REC  {fmt_elapsed(c.elapsed())[1:]}")
            self.state_label.setStyleSheet("font-size: 14pt; font-weight: bold; color: #e03131;")
            extra = self.status_extra() if self.status_extra is not None else ""
            self.detail_label.setText(f"{c.recorded_frames:,} frames · {len(c.tagged())}/{len(c.markers)} tagged"
                                      + (f"\n{extra}" if extra else ""))
        elif c.state == cap.STOPPED:
            self.state_label.setText(f"Stopped ({fmt_elapsed(c.elapsed())[1:]}) - not saved yet")
            self.state_label.setStyleSheet("font-size: 12pt; font-weight: bold; color: #e8590c;")
            self.detail_label.setText("Edit names / notes (double-click), then Save")
        elif c.state == cap.SAVED:
            self.state_label.setText("Saved ✓")
            self.state_label.setStyleSheet("font-size: 12pt; font-weight: bold; color: #2f9e44;")
            self.detail_label.setText(os.path.basename(c.folder or ""))
        else:
            live = self.ctx.session is not None and not self.ctx.session.offline
            self.state_label.setText("Ready" if live else "Not connected")
            self.state_label.setStyleSheet("font-size: 12pt; font-weight: bold;")
            self.detail_label.setText("Plan your timestamps, then Start" if live
                                      else "Connect to a bus or the simulator to record")

    def refresh(self):
        """Called by the main window's timer."""
        if self.recording:
            self.capture.watch_clock()      # the clock set mid-log: times are corrected on save
            self._update_status()
        elif self.capture.state == cap.SAVED and self.uploads is not None:
            self._sync_upload()
        paused = self.isVisible() and typing()
        if paused != getattr(self, "_paused_shown", None):
            self._paused_shown = paused
            self.keys_label.setStyleSheet("color: #e8590c; font-size: 9pt; font-weight: bold" if paused
                                          else "color: gray; font-size: 9pt")
        self._sync_keys_label()     # cheap; the focused box can change without anything else changing
        if self._flash:
            i, t0 = self._flash
            age = time.monotonic() - t0
            if age > 1.5 or i >= self.table.rowCount():
                self._flash = None
                self._rebuild_table()
            else:
                self._rebuilding = True      # recolouring a cell emits itemChanged; it isn't an edit
                for col in range(self.table.columnCount()):
                    it = self.table.item(i, col)
                    if it is not None:
                        bg, fg = themes.tint("ok")
                        it.setBackground(bg)
                        it.setForeground(fg)
                self._rebuilding = False

