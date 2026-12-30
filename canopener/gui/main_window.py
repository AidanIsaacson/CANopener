"""Main window: toolbar, lamp strip, tabs, Connection and Log sidebars, status bar with link lamps."""

import datetime
import html
import os
import re
import threading
import time
from collections import deque

from .. import __version__
from ..can import pythoncan
from ..core import (
    config,
    connection,
    install,
    interfaces,
    labeling,
    link,
    profiles,
    report,
    roster,
    scan,
    storage,
    transmit,
    units,
    upload,
)
from ..core.connection import load_log_session, open_connection
from . import themes, update_dialog
from .connection_panel import AUTO_BITRATE, ConnectionPanel
from .context import AppContext
from .export_dialog import ExportDialog
from .hotkeys import Hotkeys, KeybindDialog
from .log_panel import LogPanel
from .pack_notice import PackNotice, add_menu
from .qt import QT_API, Qt, QtCore, QtGui, QtWidgets, Signal
from .request_dialog import RequestDialog
from .settings_dialog import SoundDialog, UnitsDialog
from .tab_codes import CodesTab
from .tab_info import InfoTab
from .tab_live import LiveTab
from .tab_monitor import MonitorTab
from .tab_network import NetworkTab
from .tab_obd import ObdTab
from .tab_report import ReportTab
from .transmit_dialog import TransmitDialog
from .widgets import LampPanel, StatusLamp, app_icon

MESSAGES_KEPT = 200     # status bar messages kept for Messages
BOX_LINES = 6           # a message box in Messages: this many of its lines, then a count


def box_summary(title: str, text: str, more: str = "") -> str:
    """A message box as one Messages line: its title, then its first lines and how many more."""
    plain = re.sub(r"<br\s*/?>|</p>|</li>", "\n", text + ("\n" + more if more else ""), flags=re.I)
    plain = html.unescape(re.sub(r"<[^>]+>", "", plain))
    lines = [" ".join(ln.split()) for ln in plain.splitlines()]
    lines = [ln for ln in lines if ln]
    rest = f" ... ({len(lines) - BOX_LINES} more lines)" if len(lines) > BOX_LINES else ""
    body = "; ".join(lines[:BOX_LINES]) + rest
    return f"{title}: {body}" if title and body else title or body


class MessageBoxWatch(QtCore.QObject):
    """Every message box the app shows goes into Messages (``note(text)``) as it opens, and the
    button pressed in one that asks something, so a question answered and an error closed can be
    read again (CLAUDE.md: nothing useful only flashes up in a pop-up)."""

    def __init__(self, note):
        super().__init__()
        self.note = note

    def eventFilter(self, obj, event):
        if event.type() == QtCore.QEvent.Type.Show and isinstance(obj, QtWidgets.QMessageBox) \
                and not obj.property("canopener_kept"):
            obj.setProperty("canopener_kept", True)
            title = obj.windowTitle() or "Message"
            self.note(box_summary(title, obj.text(), obj.informativeText()))
            if len(obj.buttons()) > 1:
                obj.buttonClicked.connect(
                    lambda b, title=title: self.note(f"{title}: answered {b.text().replace('&', '')}"))
        return False

CONN_PANEL_WIDTH = 270          # the Connection panel's width the first time (then: as the user leaves it)

REFRESH_MS = 200
LINK_CHECK_SECS = 1.0       # how often the adapter lamp re-checks for the interface


class PluginApi:
    """What a plugin's ``register_gui(api)`` gets to work with (see ``canopener.plugins``)."""

    def __init__(self, window: "MainWindow", plugin):
        self.window = window
        self.ctx = window.ctx
        self.settings = window.settings
        self.plugin = plugin

    def add_tab(self, widget: QtWidgets.QWidget, title: str):
        self.window.tabs.addTab(widget, title)
        self.window.tab_list.append(widget)

    def menu(self, title: str) -> QtWidgets.QMenu:
        """A top-level menu by title (created on first use)."""
        for a in self.window.menuBar().actions():
            if a.menu() is not None and a.text().replace("&", "") == title.replace("&", ""):
                return a.menu()
        return self.window.menuBar().addMenu(title)

    def add_action(self, menu_title: str, text: str, fn, shortcut: str | None = None):
        return self.window._action(self.menu(menu_title), text, fn, shortcut)

    def add_refresh(self, fn):
        """Call ``fn()`` on every UI tick (5 times a second)."""
        self.window._plugin_refresh.append(fn)

    def register_transmit_action(self, action):
        """Add a named transmit action (a ``core.transmit.TransmitAction``) to the Transmit a frame
        window. It appears behind the same confirm-first gate as the built-in actions: nothing is
        sent unless the user turns transmit mode on and confirms each frame. This is how a plugin
        contributes OEM/active commands without them living in this public repo."""
        transmit.register_action(action)

    def register_uploader(self, uploader):
        """Add a place saved captures can be uploaded to (a ``core.upload.Uploader``): it shows in
        Log > Upload settings…, and the Upload button sends there when it's chosen."""
        upload.register_uploader(uploader)

    def status(self, text: str, ms: int = 6000):
        self.window.statusBar().showMessage(text, ms)

    def confirm(self, title: str, text: str) -> bool:
        """Yes/No dialog, defaulting to No. Use before transmitting anything that changes a machine."""
        r = QtWidgets.QMessageBox.warning(self.window, title, text,
                                          QtWidgets.QMessageBox.StandardButton.Yes
                                          | QtWidgets.QMessageBox.StandardButton.No,
                                          QtWidgets.QMessageBox.StandardButton.No)
        return r == QtWidgets.QMessageBox.StandardButton.Yes


PYTHON_CAN_SETUP = ("{what} works with Linux CAN interfaces like can0. A python-can adapter ({name}) is "
                    "set up when you press Connect, at the bitrate picked here.")


class MainWindow(QtWidgets.QMainWindow):
    _startup_found = Signal(object)         # a startup_check.Found from the startup check's thread
    _elm_opened = Signal(object, object)    # (Connection or None, error): a Bluetooth OBD connect finished

    def __init__(self, ctx: AppContext | None = None):
        super().__init__()
        from ..core.settings import Settings
        self.core_settings = Settings()         # what both front-ends share (settings.json)
        self.ctx = ctx or AppContext(self)
        self.ctx.label_target = self.label_target
        self.ctx.labels_saved.connect(self._labels_saved)
        transmit.register_standard_actions()
        self.transmitter = transmit.Transmitter(None)   # rebound (and re-disabled) on each connect
        self.settings = QtCore.QSettings("CANopener", "CANopener")
        if QtWidgets.QApplication.instance() is not None:
            themes.apply(QtWidgets.QApplication.instance(), str(self.settings.value(themes.SETTING) or themes.STANDARD))
        config.set_data_dir(self.settings.value("data_dir") or None)
        self.setWindowTitle(f"CANopener {__version__}")
        self.setWindowIcon(app_icon())
        self.setMinimumSize(760, 460)       # floor so it always fits a small laptop / instrument screen
        self.resize(1300, 850)
        self._last_counts = (time.time(), 0, 0)
        self._bus_load = 0.0
        self._replay_path = ""
        self._link_checked = 0.0
        self._adapter = link.Status(link.OFF, "Adapter")
        self._bus_level = link.OFF
        self._bus_session = None
        self._bus_was_ok = False
        self._protocol = None               # the profile protocol whose screens are shown
        self.switch_to: str | None = None   # another front-end to start once this window has closed
        self.was_fullscreen = False

        self._build_conn_panel()
        self._build_toolbar()
        central = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(central)
        lay.setContentsMargins(6, 4, 6, 4)
        self.lamps = LampPanel()
        lay.addWidget(self.lamps)
        self.detect_bar = self._build_detect_bar()
        lay.addWidget(self.detect_bar)
        self.tabs = QtWidgets.QTabWidget()
        self.tab_list = [CodesTab(self.ctx), LiveTab(self.ctx), MonitorTab(self.ctx), NetworkTab(self.ctx),
                         InfoTab(self.ctx), ObdTab(self.ctx), ReportTab(self.ctx)]
        for t in self.tab_list:
            self.tabs.addTab(t, t.title)
        (self.codes, self.live, self.monitor, self.network, self.info, self.obd,
         self.report) = self.tab_list
        self.tabs.currentChanged.connect(lambda _: self._tick())
        lay.addWidget(self.tabs)
        self.setCentralWidget(central)

        self.hotkeys = Hotkeys(self.settings, lambda: self.log_panel.isVisible() and self.isActiveWindow(), self,
                               naming_box=lambda w: self.log_panel.owns_name_editor(w))
        self.log_panel = LogPanel(self.ctx, self.hotkeys, self.settings, self._capture_meta, self)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.log_panel)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.conn_panel)
        self.log_panel.export_requested.connect(self.export_logs)
        self.log_panel.keys_requested.connect(self.edit_keys)
        self.log_panel.open_capture_log.connect(self.open_log)
        # A car only talks when asked: while recording on the OBD-II profile, the OBD-II tab polls.
        self.log_panel.recording_changed.connect(
            lambda on: self.obd.recording_changed(on) if self._protocol == profiles.OBD2 else None)
        self.log_panel.status_extra = lambda: self.obd.log_status() if self._protocol == profiles.OBD2 else ""
        self.log_panel.extra_reports = self._obd_reports
        self.uploads = upload.UploadQueue(self.core_settings)
        self.log_panel.uploads = self.uploads
        self.log_panel.upload_settings = self.core_settings
        self.log_panel.obd_info = lambda: self.obd.model.sniffer.info
        self.log_panel.upload_settings_requested.connect(self.edit_upload)
        self.log_toggle.setDefaultAction(self.log_panel.toggleViewAction())
        self.log_panel.toggleViewAction().setText("📝 Log")
        self.log_panel.toggleViewAction().setToolTip("Show / hide the Log tool (its keys only work while it's open)")
        self.conn_toggle.setDefaultAction(self.conn_panel.toggleViewAction())
        self.conn_panel.toggleViewAction().setText("🔌 Connection")
        self.conn_panel.toggleViewAction().setToolTip("Show / hide Connection setup and the signal finder")
        QtWidgets.QApplication.instance().installEventFilter(self.hotkeys)
        self._build_menu()
        self._plugin_refresh: list = []
        self._update_status = None
        self._startup_found.connect(self._show_startup_found)
        self._found_dialog = None
        self._team_timer = QtCore.QTimer(self)          # the daily team check, for a window left open
        self._team_timer.timeout.connect(self._team_check_if_due)
        self._team_timer.start(3600 * 1000)
        self._load_plugins()
        self.uploads.start()
        self._build_status()

        c = self.ctx
        c.session_changed.connect(self._session_changed)
        c.result_ready.connect(self._result_ready)
        c.scan_failed.connect(lambda msg: QtWidgets.QMessageBox.critical(self, "Read failed", msg))
        c.status_message.connect(lambda m: self.statusBar().showMessage(m, 6000))
        c.show_signal.connect(lambda spn: self.tabs.setCurrentWidget(self.live))
        c.show_related.connect(lambda code: self.tabs.setCurrentWidget(self.live))
        self.codes.check.linkActivated.connect(lambda _: self.tabs.setCurrentWidget(self.network))

        self._restore_settings()
        self._fit_to_screen()
        self.pack = PackNotice(self)            # an electric truck's battery voltage, too low while it's read
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(REFRESH_MS)
        self._session_changed(None)
        if (self.autoconnect_action.isChecked()
                and self.source.currentData() == connection.SOCKETCAN):
            QtCore.QTimer.singleShot(0, self._connect_on_startup)   # after the window is shown

    def _fit_to_screen(self):
        """Keep the window within the screen so it fits a small laptop and can still be moved,
        maximised and snapped. A window bigger than the work area can't be snapped on
        Cinnamon/GNOME. Safe to call repeatedly: it only ever *shrinks* an oversized window and
        nudges it back on-screen, so it never fights a user making the window smaller. It is
        called again after content loads (fault lamps, a long report) in case a widget's content
        has pushed the window past the screen edge."""
        if self.isMaximized() or self.isFullScreen():
            return
        screen = self.screen() or QtWidgets.QApplication.primaryScreen()
        if screen is None:
            return
        avail = screen.availableGeometry()
        frame = self.frameGeometry().size() - self.size()      # title bar / borders
        max_w = avail.width() - frame.width()
        max_h = avail.height() - frame.height()
        if self.width() > max_w or self.height() > max_h:
            self.resize(min(self.width(), max_w), min(self.height(), max_h))
        # Nudge fully onto the screen if content growth or restored geometry put it partly off.
        g = self.frameGeometry()
        g.moveLeft(max(avail.left(), min(g.left(), avail.right() - g.width())))
        g.moveTop(max(avail.top(), min(g.top(), avail.bottom() - g.height())))
        self.move(g.topLeft())

    # ------------------------------------------------------------------
    # construction
    # ------------------------------------------------------------------
    def _build_conn_panel(self):
        """The Connection sidebar. Its controls stay reachable as window attributes (``source``,
        ``iface``, ``bitrate`` ...) since connecting is still done here."""
        p = self.conn_panel = ConnectionPanel(self.settings, self._iface_list_opening, self)
        self.source, self.iface, self.rescan_btn = p.source, p.iface, p.rescan_btn
        self.bitrate, self.bitrate_label, self.listen_only = p.bitrate, p.bitrate_label, p.listen_only
        self.fd_rate = p.fd_rate
        self.setup_btn, self.connect_btn = p.setup_btn, p.connect_btn
        self.source.currentIndexChanged.connect(self._source_changed)
        self.rescan_btn.clicked.connect(self._refresh_interfaces)
        self.listen_only.toggled.connect(self._listen_only_toggled)
        self.setup_btn.clicked.connect(self.setup_interface)
        self.connect_btn.clicked.connect(self.toggle_connect)
        p.finder_starting.connect(lambda: self.disconnect(quiet=False))     # the finder takes the interface over
        p.auto_requested.connect(self.auto_connect)
        p.auto.finished.connect(self._auto_finished)
        p.auto.connection = lambda: (self.ctx.session if self.ctx.connection is not None else None,
                                     int(self.bitrate.currentData() or 0))
        self._auto_pending = False
        self._auto_watch = None
        p.bt_manage_btn.clicked.connect(self.manage_bluetooth)
        p.bt_adapter.currentIndexChanged.connect(self._bt_adapter_changed)
        p.bt_vehicle.currentIndexChanged.connect(self._bt_vehicle_changed)
        self._elm_opened.connect(self._elm_connected)
        self._elm_connecting = False
        p.sudoers_requested.connect(self._install_sudoers)
        p.locked.connect(self._finder_locked)

    def _build_toolbar(self):
        tb = QtWidgets.QToolBar("Main")
        tb.setMovable(False)
        tb.setObjectName("main_toolbar")
        self.addToolBar(tb)
        self.conn_toggle = QtWidgets.QToolButton()
        self.conn_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.conn_toggle.setStyleSheet("font-weight: bold; padding: 3px 10px;")
        tb.addWidget(self.conn_toggle)

        spacer = QtWidgets.QWidget()
        spacer.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Preferred)
        tb.addWidget(spacer)
        self.log_toggle = QtWidgets.QToolButton()
        self.log_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.log_toggle.setStyleSheet("font-weight: bold; padding: 3px 10px;")
        tb.addWidget(self.log_toggle)
        tb.addWidget(QtWidgets.QLabel(" Profile "))
        self.profile = QtWidgets.QComboBox()
        self.profile.setMinimumWidth(170)
        self.profile.currentIndexChanged.connect(self._profile_changed)
        self.profile.activated.connect(self._profile_picked)
        tb.addWidget(self.profile)
        self.profile_auto = QtWidgets.QCheckBox("Auto")
        self.profile_auto.setToolTip("Pick the protocol and the profile for each machine: one of your own that was "
                                     "made for it, else what Auto works out. Picking one from the list pins it.")
        self.profile_auto.setChecked(bool(self.core_settings.get("profile.auto")))
        self.profile_auto.toggled.connect(lambda on: self.core_settings.set("profile.auto", bool(on)))
        tb.addWidget(self.profile_auto)
        tb.addWidget(QtWidgets.QLabel(" Units "))
        self.units = QtWidgets.QComboBox()
        self.units.addItem("Metric", units.METRIC)
        self.units.addItem("Imperial", units.IMPERIAL)
        self.units.addItem("Custom", units.CUSTOM)
        self.units.setToolTip("Display units. Settings > Units... picks each one (e.g. psi with °C).")
        self.units.currentIndexChanged.connect(lambda _: self.ctx.set_units(self.units.currentData()))
        tb.addWidget(self.units)

    def _build_menu(self):
        m = self.menuBar()
        f = m.addMenu("&File")
        self._action(f, "&Open log file (decode)...", self.open_log, "Ctrl+O")
        self._action(f, "&Replay log file...", self.replay_log)
        f.addSeparator()
        self._action(f, "&Save report...", self.report.save, "Ctrl+S")
        self._action(f, "Export frames as &CSV...", self.export_csv)
        self._action(f, "&Export Logs (USB drive / folder)...", self.export_logs, "Ctrl+E")
        f.addSeparator()
        self._action(f, "&Quit", self.close, "Ctrl+Q")
        cn = m.addMenu("&Connection")
        toggle = self.conn_panel.toggleViewAction()
        toggle.setShortcut(QtGui.QKeySequence("F3"))
        cn.addAction(toggle)
        cn.addSeparator()
        self._action(cn, "Connect / disconnect", self.toggle_connect, "Ctrl+K")
        self._action(cn, "Find signal (start / stop)", self._toggle_finder, "F4")
        self._action(cn, "Set up interface", self.setup_interface)
        self._action(cn, "Find other adapters (python-can)…", self.find_python_can)
        self._action(cn, "Pair / manage Bluetooth OBD adapters…", self.manage_bluetooth)
        cn.addSeparator()
        from ..core.settings import Settings
        self.simulators_action = QtGui.QAction("Show simulators", self, checkable=True)
        self.simulators_action.setToolTip("List the simulated machine, car and profile under Source, to try "
                                          "the app without hardware.")
        self.simulators_action.setChecked(bool(Settings().get("show_simulators")))
        self.simulators_action.toggled.connect(self.show_simulators)
        cn.addAction(self.simulators_action)
        from ..core.connection import SIM_CARS
        sim_menu = cn.addMenu("Bluetooth OBD simulator plays")
        group = QtGui.QActionGroup(self)
        current = Settings().get("elm.sim_vehicle") or "11"
        for label, vehicle in SIM_CARS:
            act = sim_menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(vehicle == current)
            group.addAction(act)
            act.triggered.connect(lambda _=False, v=vehicle: Settings().set("elm.sim_vehicle", v))
        lg = m.addMenu("&Log")
        toggle = self.log_panel.toggleViewAction()
        toggle.setShortcut(QtGui.QKeySequence("F2"))
        lg.addAction(toggle)
        lg.addSeparator()
        self._action(lg, "Start / stop recording", lambda: self.log_panel.handle_action("start_stop"))
        self._action(lg, "Timestamp", lambda: self.log_panel.handle_action("timestamp"))
        self._action(lg, "Open saved capture...", lambda: self.log_panel.open_saved())
        self._action(lg, "Machine details...", self.log_panel.edit_machine)
        lg.addSeparator()
        self._action(lg, "Upload this capture", self.log_panel.upload)
        self._action(lg, "Upload settings...", self.edit_upload)
        self._action(lg, "Export Logs...", self.export_logs)
        self._action(lg, "Change save folder...", self.log_panel._change_folder)
        self._action(lg, "Keyboard shortcuts...", self.edit_keys)
        d = m.addMenu("&Diagnostics")
        self._preset_actions = {preset: self._action(d, title, lambda _=False, p=preset: self._run(p))
                                for preset, (title, _, _) in scan.PRESETS.items()}
        self._j1939_actions = list(self._preset_actions.values())
        d.addSeparator()
        self._pgn_action = self._action(d, "Request a PGN...", lambda: RequestDialog(self.ctx, self).exec())
        self._dpf_action = self._action(d, "DPF and regeneration...", self._open_dpf)
        self._action(d, "Read a module (UDS)...", self._open_uds)
        self._action(d, "Transmit a frame...", self._open_transmit)
        v = m.addMenu("&View")
        self._action(v, "&Full screen", self._toggle_fullscreen, "F11")
        self._view_actions = {t: self._action(v, t.title, lambda _=False, w=t: self.show_tab(w),
                                              f"Ctrl+{i + 1}") for i, t in enumerate(self.tab_list)}
        st = m.addMenu("&Settings")
        self._action(st, "&Units...", self.edit_units)
        self.theme_menu = st.addMenu("Colour &theme")
        self.theme_menu.aboutToShow.connect(self._fill_theme_menu)
        self._action(st, "Log tool &keys...", self.edit_keys)
        self._action(st, "Sound &cues (speaker / buzzer)...", self.edit_sound)
        self.pack_menu = add_menu(self, st)
        self._action(st, "&Save folder...", self.log_panel._change_folder)
        self._action(st, "Set up &passwordless CAN access...", self._install_sudoers)
        self.autoconnect_action = QtGui.QAction("&Connect on startup", self, checkable=True)
        self.autoconnect_action.setToolTip("When the app opens, connect straight to the SocketCAN "
                                           "adapter (brings the interface up for you).")
        self.autoconnect_action.toggled.connect(
            lambda on: self.settings.setValue("connect_on_startup", on))
        st.addAction(self.autoconnect_action)
        builtin = st.addMenu("&Built-in plugins")
        self._bundled_actions = {}
        from .. import plugins as _plugins
        from ..core.settings import Settings as _Settings
        on = _plugins.bundled_enabled(_Settings())
        for b in _plugins.BUNDLED:
            act = QtGui.QAction(b.name, self, checkable=True)
            act.setChecked(b.id in on)
            act.setToolTip(b.about)
            act.toggled.connect(lambda checked, pid=b.id: self._set_bundled(pid, checked))
            builtin.addAction(act)
            self._bundled_actions[b.id] = act
        st.addSeparator()
        self.handheld_action = QtGui.QAction("Handheld (Pi) screen", self, checkable=True)
        self.handheld_action.setToolTip("Switch to the Raspberry Pi handheld's touch UI in a window, to try it "
                                        "here. Its System > Software > Desktop app instead switches back.")
        self.handheld_action.toggled.connect(self._switch_to_handheld)
        st.addAction(self.handheld_action)
        p = m.addMenu("&Profiles")
        self._action(p, "Profile &builder (guided)…", self._guided_builder)
        self._action(p, "Save profile &as…", self._save_profile_as)
        self._action(p, "My &labels…", self._my_labels)
        self._action(p, "&Import profile…", self._import_profile)
        p.addSeparator()
        self._action(p, "&Manage profiles…", self._manage_profiles)
        self._action(p, "Reload profiles", self._load_profiles)
        self._action(p, "Open user profile folder", self._open_profile_dir)
        h = m.addMenu("&Help")
        self.update_action = self._action(h, "Check for &updates…", self.check_updates)
        self.update_on_start = QtGui.QAction("Check for updates at &startup", self, checkable=True)
        self.update_on_start.setToolTip("When the app opens and is online, quietly check for a newer CANopener "
                                        "and plugins; asks before installing anything. On by default.")
        self.update_on_start.setChecked(self.settings.value("update/check_on_start", "true") in (True, "true"))
        self.update_on_start.toggled.connect(lambda on: self.settings.setValue("update/check_on_start", on))
        h.addAction(self.update_on_start)
        h.addSeparator()
        self.team_action = self._action(h, "&Team access…", self.team_access)
        h.addSeparator()
        self._action(h, "&About", self._about)

    # --- colour themes (gui/themes.py) ---
    def _fill_theme_menu(self):
        """Settings > Colour theme: Standard, then every theme (the handheld's, and the user's files)."""
        menu = self.theme_menu
        menu.clear()
        group = QtGui.QActionGroup(menu)
        for label, tid in themes.choices():
            a = QtGui.QAction(label, menu, checkable=True)
            a.setChecked(tid == themes.current())
            a.triggered.connect(lambda _=False, t=tid: self.set_theme(t))
            group.addAction(a)
            menu.addAction(a)

    def set_theme(self, theme_id: str, save: bool = True):
        themes.apply(QtWidgets.QApplication.instance(), theme_id)
        if save:
            self.settings.setValue(themes.SETTING, theme_id)
        self._style_detect_bar()
        self.log_panel._sync()                  # its big Start / Timestamp buttons
        self.conn_panel.refresh_theme()
        for tab in self.tab_list:               # rows coloured with the old theme's highlights
            refresh = getattr(tab, "refresh_theme", None)
            if refresh:
                refresh()

    def _style_detect_bar(self):
        bg, fg = themes.tint("banner")
        edge = themes.color("wait") or QtGui.QColor("#fab005")
        self.detect_bar_frame.setStyleSheet(
            f"QFrame {{ background: {bg.name()}; border: 1px solid {edge.name()}; border-radius: 4px; }}"
            f"QLabel {{ border: none; color: {fg.name()}; }}")

    def _action(self, menu, text, fn, shortcut=None):
        a = QtGui.QAction(text, self)
        if shortcut:
            a.setShortcut(QtGui.QKeySequence(shortcut))
        a.triggered.connect(fn)
        menu.addAction(a)
        return a

    def _load_plugins(self):
        from .. import plugins
        for p in plugins.discover():
            hook = p.hook("register_gui")
            if hook is None:
                continue
            try:
                hook(PluginApi(self, p))
            except Exception as e:
                p.error = f"register_gui failed: {type(e).__name__}: {e}"

    def _build_status(self):
        sb = self.statusBar()
        # Busy indicator: a marching progress bar + label, shown only while a scan is running.
        # Driven by ctx.busy_changed so it covers every preset and is visible on any tab.
        self.busy_label = QtWidgets.QLabel("Working...")
        self.busy_bar = QtWidgets.QProgressBar()
        self.busy_bar.setRange(0, 0)                    # 0..0 = indeterminate ("marching ants")
        self.busy_bar.setMaximumWidth(120)
        self.busy_bar.setTextVisible(False)
        self.busy_label.setVisible(False)
        self.busy_bar.setVisible(False)
        sb.addWidget(self.busy_label)
        sb.addWidget(self.busy_bar)
        self.conn_label = QtWidgets.QLabel("Not connected")
        self.traffic_label = QtWidgets.QLabel("")
        self.error_label = QtWidgets.QLabel("")
        self.rec_label = QtWidgets.QLabel("")
        # The two link lamps: is the adapter plugged in, and is it hearing the machine?
        # Click either to open Connection setup.
        self.adapter_lamp = StatusLamp("Adapter")
        self.bus_lamp = StatusLamp("Bus")
        for lamp in (self.adapter_lamp, self.bus_lamp):
            lamp.clicked.connect(self._show_conn_panel)
            sb.addPermanentWidget(lamp)
        for w in (self.conn_label, self.traffic_label, self.error_label, self.rec_label):
            sb.addPermanentWidget(w)
        # Status messages clear after a few seconds: every one is kept, to read again.
        self.messages: deque = deque(maxlen=MESSAGES_KEPT)
        self.messages_button = QtWidgets.QToolButton()
        self.messages_button.setText("Messages")
        self.messages_button.setAutoRaise(True)
        self.messages_button.setToolTip("Every status message and pop-up so far, newest first "
                                        "(status messages clear after a few seconds)")
        self.messages_button.clicked.connect(self.show_messages)
        sb.addPermanentWidget(self.messages_button)
        sb.messageChanged.connect(self._note_message)
        self._box_watch = MessageBoxWatch(self._note_message)   # message boxes are kept too, with the answer
        QtWidgets.QApplication.instance().installEventFilter(self._box_watch)
        self.ctx.busy_changed.connect(self._show_busy)

    def _note_message(self, text: str):
        text = text.strip()
        if text and not (self.messages and self.messages[-1][1] == text):
            self.messages.append((time.time(), text))

    def show_messages(self):
        lines = [f"{time.strftime('%H:%M:%S', time.localtime(t))}  {text}" for t, text in reversed(self.messages)]
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle(f"Messages ({len(lines)})")
        lay = QtWidgets.QVBoxLayout(dlg)
        view = QtWidgets.QPlainTextEdit("\n".join(lines) or "Nothing yet: status bar messages are kept here.")
        view.setReadOnly(True)
        lay.addWidget(view)
        close = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(dlg.reject)
        lay.addWidget(close)
        dlg.resize(640, 400)
        self._messages_dialog = dlg         # (kept, so tests can read it)
        dlg.show()

    def _show_busy(self, busy: bool):
        self.busy_label.setVisible(busy)
        self.busy_bar.setVisible(busy)
        if busy:
            QtWidgets.QApplication.setOverrideCursor(Qt.CursorShape.BusyCursor)
        else:
            QtWidgets.QApplication.restoreOverrideCursor()

    def _build_detect_bar(self) -> QtWidgets.QFrame:
        """'Looks like an X - use its profile?' banner, shown when the bus matches a profile."""
        bar = self.detect_bar_frame = QtWidgets.QFrame()
        self._style_detect_bar()
        hl = QtWidgets.QHBoxLayout(bar)
        hl.setContentsMargins(8, 3, 8, 3)
        self.detect_label = QtWidgets.QLabel()
        self.detect_label.setWordWrap(True)        # wrap long "Looks like ..." text instead of forcing width
        hl.addWidget(self.detect_label, 1)
        use = QtWidgets.QPushButton("Use this profile")
        use.clicked.connect(self._use_detected)
        hl.addWidget(use)
        dismiss = QtWidgets.QToolButton()
        dismiss.setText("✕")
        dismiss.setToolTip("Not this machine - don't ask again until reconnecting")
        dismiss.clicked.connect(self._dismiss_detected)
        hl.addWidget(dismiss)
        bar.hide()
        self._detected = None
        self._detect_dismissed: set[str] = set()
        self._last_detect = 0.0
        self._module_alerts, self._module_t = roster.Alerts(), 0.0
        return bar

    def _check_detection(self, session):
        """Every couple of seconds while live: does the bus match a profile we're not using?"""
        now = time.time()
        if now - self._last_detect < 2.0:
            return
        self._last_detect = now
        current = self.profile.currentData() or ""
        nodes = roster.heard_modules(session, profiles.J1939_CANOPEN)[1]
        matches = [m for m in profiles.detect(session.known_ecus(), self._profiles, profiles.present_pgns(session),
                                              nodes)
                   if m.profile.id != current and m.profile.id not in self._detect_dismissed]
        active = profiles.active()
        if active is not None and (active.detect_addresses or active.detect_nodes) and matches \
                and matches[0].matched <= profiles.matched_modules(active, session.known_ecus(), nodes):
            matches = []                # the chosen profile fits at least as well: leave it alone
        text = matches[0].describe() if matches else None
        if not matches:
            matches, text = self._protocol_hint(session, current)
        if not matches:
            self.detect_bar.hide()
            self._detected = None
            return
        self._detected = matches[0].profile
        self.detect_label.setText(f"<b>Looks like:</b> {text}")
        self.detect_bar.show()
        QtCore.QTimer.singleShot(0, self._fit_to_screen)

    def _check_modules(self, session):
        """About once a second: say in the status bar when a module drops out, is missing or comes back
        (the missing-module check, ``core.roster``; the Network tab has the whole list)."""
        now = time.time()
        if self._protocol == profiles.OBD2 or now - self._module_t < 1.0:
            return
        self._module_t = now
        said, _bad = self._module_alerts.update(roster.check(session, now=now))
        if said:
            self.statusBar().showMessage("Modules: " + "; ".join(said) + " (Network tab)", 15000)

    def _protocol_hint(self, session, current: str):
        """When no machine profile matches: is the bus speaking another protocol than the profile's
        (CANopen nodes on a J1939 profile, say)? Offer that generic profile; nothing switches unless
        the user says so."""
        if session.offline or time.time() - session.started_at < 3.0:
            return [], None
        nodes, j1939 = len(session.canopen.nodes), session.has_j1939
        proto = profiles.protocol()
        want = None
        if nodes and not profiles.speaks_canopen(proto):
            want = profiles.J1939_CANOPEN if j1939 else profiles.CANOPEN
            why = f"a CANopen bus ({nodes} node(s){', and J1939' if j1939 else ''})"
        elif j1939 and nodes and proto == profiles.CANOPEN:
            want, why = profiles.J1939_CANOPEN, "J1939 and CANopen on one bus"
        if want is None or proto == profiles.OBD2:
            return [], None
        p = next((x for x in self._profiles if x.id == profiles.GENERIC[want]), None)
        if p is None or p.id == current or p.id in self._detect_dismissed:
            return [], None
        return [profiles.Match(p, 0, 0)], f"{why} - use the {p.name} profile?"

    def _use_detected(self):
        if self._detected is not None:
            self.profile.setCurrentIndex(max(self.profile.findData(self._detected.id), 0))
            self.statusBar().showMessage(f"Profile: {self._detected.name}", 6000)
        self.detect_bar.hide()

    def _dismiss_detected(self):
        if self._detected is not None:
            self._detect_dismissed.add(self._detected.id)
        self.detect_bar.hide()

    def _run(self, preset):
        if not self.ctx.live:
            QtWidgets.QMessageBox.information(self, "Not connected", "Connect to a bus first.")
            return
        self.ctx.run_preset(preset)

    # ------------------------------------------------------------------
    # settings / profiles
    # ------------------------------------------------------------------
    def _restore_settings(self):
        s = self.settings
        kind = s.value("source", connection.SOCKETCAN)
        idx = self.source.findData(kind)
        self.source.setCurrentIndex(max(idx, 0))
        self._refresh_interfaces(preferred=s.value("iface", "can0"))
        idx = self.bitrate.findData(int(s.value("bitrate", 0)))       # Auto (listen first) until one is picked
        self.bitrate.setCurrentIndex(max(idx, 0))
        self.listen_only.setChecked(s.value("listen_only", "false") in (True, "true"))
        self.fd_rate.setCurrentIndex(max(self.fd_rate.findData(int(s.value("fd_rate", 0) or 0)), 0))
        s.beginGroup("units_custom")
        units.set_custom({k: s.value(k) for k in s.childKeys()})
        s.endGroup()
        idx = self.units.findData(s.value("units", units.METRIC))
        self.units.setCurrentIndex(max(idx, 0))
        self._load_profiles(preferred=s.value("profile", "generic"))
        geo = s.value("geometry")
        if geo is not None:
            self.restoreGeometry(geo)
        state = s.value("window_state")
        if state is not None:
            self.restoreState(state)
        self._first_layout = state is None      # first run: showEvent gives the panel a comfortable width
        self.autoconnect_action.setChecked(s.value("connect_on_startup", "false") in (True, "true"))
        self._source_changed()

    def _save_settings(self):
        s = self.settings
        s.setValue("source", self.source.currentData())
        s.setValue("iface", self.iface.currentText())
        s.setValue("bitrate", self.bitrate.currentData())
        s.setValue("listen_only", self.listen_only.isChecked())
        s.setValue("fd_rate", self.fd_rate.currentData())
        s.setValue("units", self.units.currentData())
        s.setValue("profile", self.profile.currentData() or "")
        s.setValue("geometry", self.saveGeometry())
        s.setValue("window_state", self.saveState())

    def _load_profiles(self, preferred=None, quiet: bool = False):
        current = preferred if isinstance(preferred, str) else self.profile.currentData()
        found, errors = profiles.available_profiles()
        self._all_profiles = found
        self._profiles = profiles.arrange(found)        # enabled ones, in the user's order (Manage profiles)
        self.profile.blockSignals(True)
        self.profile.clear()
        self.profile.addItem("(none)", "")
        own = [p for p in self._profiles if not p.by_auto]
        autos = [p for p in self._profiles if p.by_auto]
        for p in own + autos:
            if autos and p is autos[0]:             # the machines Auto worked out: under a line of their own
                self.profile.insertSeparator(self.profile.count())
            self.profile.addItem(p.name + ("" if p.builtin or p.by_auto else "  ★"), p.id)
            self.profile.setItemData(self.profile.count() - 1, p.description, Qt.ItemDataRole.ToolTipRole)
        idx = self.profile.findData(current)
        self.profile.setCurrentIndex(idx if idx >= 0 else 0)
        self.profile.blockSignals(False)
        self._profile_changed()
        if errors and not quiet:
            QtWidgets.QMessageBox.warning(self, "Profiles",
                                          "Some profiles could not be loaded:\n\n" + "\n".join(errors))

    # --- your own labels (core.labeling) ---
    def label_target(self) -> str | None:
        """The user profile labels are saved into: the one in use if it's yours, else a new one
        built on it (asks for a name; None if cancelled)."""
        active = profiles.active()
        if labeling.is_editable(active):
            return active.id
        base = f"built on '{active.name}', " if active else ""
        name, ok = QtWidgets.QInputDialog.getText(
            self, "Your labels",
            f"Labels are saved in a profile of your own ({base}so nothing built in is changed).\n"
            "Name it after the machine:", text=f"My {active.name}" if active else "My machine")
        if not ok:
            return None
        pid = labeling.create(name, active)
        self._load_profiles(preferred=pid, quiet=True)
        return pid

    @staticmethod
    def _module_count(s) -> str:
        """'2 ECU(s)', '3 CANopen node(s)' or both, as the profile's protocol has it."""
        parts = []
        if profiles.speaks_j1939():
            parts.append(f"{len(s.ecus)} ECU(s)")
        if profiles.speaks_canopen():
            parts.append(f"{len(s.canopen.nodes)} CANopen node(s)")
        return ", ".join(parts)

    def _labels_saved(self, pid: str):
        self._load_profiles(preferred=pid or None, quiet=True)

    def _save_profile_as(self):
        active = profiles.active()
        name, ok = QtWidgets.QInputDialog.getText(
            self, "Save profile as", "Name for the new profile (labels you add go into it):",
            text=f"{active.name} (copy)" if labeling.is_editable(active) else
            (f"My {active.name}" if active else "My machine"))
        if ok and name.strip():
            self._load_profiles(preferred=labeling.save_as(active, name), quiet=True)
            self.statusBar().showMessage(f"Profile: {profiles.active().name}", 6000)

    def _my_labels(self):
        from .label_dialog import open_label_dialog
        from .labels_dialog import LabelsDialog
        LabelsDialog(self.ctx, lambda pid, d, key: open_label_dialog(self.ctx, d, self, pid, key), self).exec()

    def _import_profile(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Import profile", "", "Profiles (*.json)")
        if not path:
            return
        try:
            pid = labeling.import_file(path)
        except profiles.ProfileError as e:
            QtWidgets.QMessageBox.warning(self, "Import profile", str(e))
            return
        self._load_profiles(preferred=pid)

    def _profile_picked(self, _i):
        """Picked from the list by hand: that one from now on, until Auto is ticked again."""
        if self.profile_auto.isChecked():
            self.profile_auto.setChecked(False)
            self.statusBar().showMessage("Profile pinned for every machine: tick Auto to pick one for each", 8000)

    def _guided_builder(self):
        from .guide_dialog import GuideDialog
        s = self.ctx.session
        if s is None or s.offline:
            QtWidgets.QMessageBox.information(self, "Profile builder", "Connect to the machine's bus first.")
            return
        old = getattr(self, "guide_dialog", None)
        if old is not None and old.isVisible():
            old.raise_()
            return
        self.guide_dialog = GuideDialog(self.ctx, self, self)
        self.guide_dialog.show()

    def _manage_profiles(self):
        from .profiles_dialog import ProfilesDialog
        ProfilesDialog(self._all_profiles, self.profile.currentData() or "", self).exec()
        self._load_profiles()                       # (renaming and deleting count on Cancel too)

    def _profile_changed(self, *_):
        pid = self.profile.currentData()
        profiles.apply(profiles.find(pid) if pid else None)
        self._show_protocol(profiles.protocol())
        self.ctx.profile_changed.emit()

    def _show_protocol(self, protocol: str):
        """Only the screens for the profile's protocol: the OBD-II reader for a car, the J1939
        tabs, lamp strip and scans for everything else (for CANopen the same tabs show nodes and
        their errors instead: no lamps, no J1939-only reads). Bus Monitor (and plugin tabs) always."""
        obd = protocol == profiles.OBD2
        self._place_monitor(inside_obd=obd)
        j1939_only = (self.codes, self.live, self.network, self.info, self.report)
        for t in self.tab_list:
            visible = (t is self.obd) == obd if (t is self.obd or t in j1939_only) else True
            if self.tabs.indexOf(t) >= 0:
                self.tabs.setTabVisible(self.tabs.indexOf(t), visible)
            if t in self._view_actions:
                self._view_actions[t].setEnabled(visible)
        j1939 = profiles.speaks_j1939(protocol)
        for preset, a in self._preset_actions.items():
            a.setEnabled(not obd and (j1939 or preset != "emissions"))
        self._pgn_action.setEnabled(j1939)
        self._dpf_action.setEnabled(j1939)
        self.lamps.setVisible(j1939)
        if protocol != self._protocol or not self.tabs.isTabVisible(self.tabs.currentIndex()):
            self.tabs.setCurrentWidget(self.obd if obd else self.codes)     # the new protocol's main screen
        # One visible tab (the OBD-II scan tool, with its own page row): no top row of tabs at all.
        self.tabs.tabBar().setVisible(sum(self.tabs.isTabVisible(i) for i in range(self.tabs.count())) > 1)
        if protocol != self._protocol and not obd:
            self.obd.stop_stream()
        self._protocol = protocol

    def _place_monitor(self, inside_obd: bool):
        """Bus Monitor is a top-level tab for J1939, and the last OBD-II page for a car."""
        if inside_obd and self.obd.pages.indexOf(self.monitor) < 0:
            self.obd.pages.addTab(self.monitor, self.monitor.title)
        elif not inside_obd and self.tabs.indexOf(self.monitor) < 0:
            self.tabs.insertTab(self.tab_list.index(self.monitor), self.monitor, self.monitor.title)

    def show_tab(self, w):
        """Bring a screen forward, wherever it lives (Bus Monitor may be an OBD-II page)."""
        if self.obd.pages.indexOf(w) >= 0:
            self.tabs.setCurrentWidget(self.obd)
            self.obd.pages.setCurrentWidget(w)
        else:
            self.tabs.setCurrentWidget(w)

    def _use_protocol(self, protocol: str):
        """Switch to a profile for this protocol if the current one is for the other (e.g. the
        OBD-II simulator picked while on a J1939 profile)."""
        if profiles.protocol() == protocol:
            return
        idx = self.profile.findData(profiles.GENERIC[protocol])
        if idx >= 0:
            self.profile.setCurrentIndex(idx)

    def _open_profile_dir(self):
        d = config.ensure_dir(profiles.user_dir())
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(d))

    # ------------------------------------------------------------------
    # connection
    # ------------------------------------------------------------------
    def _refresh_interfaces(self, *_, preferred=None, sync_bitrate=True):
        """Fill the interface list with the CAN interfaces that exist now. The text keeps the
        preferred / current name (default can0) even when it isn't connected, so Connect can say
        why. ``sync_bitrate`` matches the bitrate box to an interface that's already up; the
        re-check when the list opens skips that, so it doesn't undo a bitrate just picked."""
        cur = preferred or self.iface.currentText().strip() or "can0"
        found = interfaces.list_interfaces()
        if found and cur not in [i.name for i in found] and not pythoncan.is_spec(cur):
            # The adapter came up under another name (can1, or can0 after using vcan0): use it.
            cur = next((i.name for i in found if not i.virtual), cur)
        self.iface.blockSignals(True)
        self.iface.clear()
        for i in found:
            self.iface.addItem(i.name)
            self.iface.setItemData(self.iface.count() - 1, i.describe(), Qt.ItemDataRole.ToolTipRole)
        for spec in getattr(self, "_python_can_found", []):     # Connection > Find other adapters
            self.iface.addItem(spec)
            self.iface.setItemData(self.iface.count() - 1, "Opened through python-can",
                                   Qt.ItemDataRole.ToolTipRole)
        self.iface.setCurrentText(cur)
        self.iface.blockSignals(False)
        self.iface.setToolTip("CAN interfaces connected now: " + ", ".join(i.describe() for i in found)
                              if found else "No CAN adapter connected. Plug it in, then open this list "
                              "or press ⟳ to look again.")
        match = next((i for i in found if i.name == cur), None)
        # Not from a listen-only interface: that's usually a stopped signal finder's last guess, and
        # Connect in normal mode would then reconfigure it at that (wrong) bitrate. A lock sets the box.
        if sync_bitrate and match and match.bitrate and not match.listen_only:
            idx = self.bitrate.findData(match.bitrate)
            if idx >= 0:
                self.bitrate.setCurrentIndex(idx)

    def _iface_list_opening(self):
        self._refresh_interfaces(sync_bitrate=False)
        if self.iface.count() == 0:
            self.statusBar().showMessage(interfaces.no_adapter_hint().split("\n")[0], 10000)

    def _source_changed(self, *_):
        kind = self.source.currentData()
        self.conn_panel.show_source(kind)
        if kind in (connection.ELM, connection.ELM_SIM):
            self._refresh_bt_adapters()
            self.conn_panel.show_source(kind)
        self._link_checked = 0.0            # re-check the adapter lamp on the next tick

    # --- Bluetooth OBD ---
    def _refresh_bt_adapters(self):
        """Fill the Adapter picker: the adapters you named, plus paired ones that look like OBD adapters."""
        from ..core import bluetooth as bt
        from ..core.settings import Settings
        settings = Settings()
        try:
            paired = bt.paired_devices() if bt.available() else []
        except bt.BluetoothError:
            paired = []
        choices = bt.adapter_choices(settings, paired)
        self._bt_names = dict(choices)
        self.conn_panel.set_bt_adapters(choices, settings.get("elm.adapter") or "")
        from ..core import adapter_buses
        self.conn_panel.set_bt_vehicle(adapter_buses.current(settings))

    def _bt_adapter_changed(self, *_):
        from ..core.settings import Settings
        addr = self.conn_panel.bt_adapter.currentData()
        if addr:
            Settings().set("elm.adapter", addr)
        self._link_checked = 0.0

    def _bt_vehicle_changed(self, *_):
        from ..core import adapter_buses
        from ..core.settings import Settings
        adapter_buses.choose(Settings(), self.conn_panel.bt_vehicle.currentData() or adapter_buses.CAR)
        self.conn_panel.show_source(self.source.currentData())

    def _bt_label(self) -> str:
        from ..core import bluetooth as bt
        from ..core.settings import Settings
        addr = self.conn_panel.bt_adapter.currentData() or ""
        return bt.label(Settings(), addr, getattr(self, "_bt_names", {}).get(addr, "")) if addr else ""

    def manage_bluetooth(self):
        """Connection > Pair / manage Bluetooth OBD adapters (also the button under Adapter)."""
        from .bluetooth_dialog import BluetoothDialog
        conn = self.ctx.connection
        busy = conn.session.backend.channel if conn is not None and conn.kind == connection.ELM else ""
        dlg = BluetoothDialog(busy_address=busy, parent=self)
        used = dlg.exec()
        self._refresh_bt_adapters()
        if used:
            self.source.setCurrentIndex(self.source.findData(connection.ELM))

    def _listen_only_toggled(self, on):
        if self.ctx.session is not None and not self.ctx.session.offline:
            session = self.ctx.session
            session.listen_only = on or not session.backend.can_transmit
            self.conn_label.setText(self.ctx.connection.describe() + ("  [listen-only]" if session.listen_only else ""))
            self.network.claim_btn.setEnabled(not session.listen_only)

    def setup_interface(self):
        self.conn_panel.stop_finder()       # it owns the interface while running
        name = self.iface.currentText().strip()
        if pythoncan.is_spec(name):
            QtWidgets.QMessageBox.information(self, "Set up interface", PYTHON_CAN_SETUP.format(
                what="Set up", name=name))
            return
        if not interfaces.valid_name(name):
            QtWidgets.QMessageBox.critical(self, "Set up interface", f"Bad interface name {name!r}")
            return
        was = self.ctx.connection is not None
        if was:
            self.disconnect(quiet=False)    # it's set up again just below
        bitrate = self.bitrate.currentData()
        QtWidgets.QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            if bitrate == AUTO_BITRATE:
                bitrate = self._detect_bitrate(name)
                if bitrate is None:
                    return
            ok, msg = interfaces.bring_up(name, bitrate, self.listen_only.isChecked(),
                                          data_bitrate=int(self.fd_rate.currentData() or 0))
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
        if not ok:
            QtWidgets.QMessageBox.critical(self, "Set up interface", f"Failed:\n{msg}\n\nIf it complains about "
                                           "listen-only, untick it and retry (not every adapter supports it).")
            return
        self.statusBar().showMessage(f"{name} is up at {bitrate // 1000}k", 5000)
        self._refresh_interfaces(preferred=name)
        if was:
            self.connect()

    def show_simulators(self, on: bool, save: bool = True):
        """Connection > Show simulators (off by default, to keep Source short)."""
        if save:
            from ..core.settings import Settings
            Settings().set("show_simulators", on)
        self.simulators_action.blockSignals(True)
        self.simulators_action.setChecked(on)
        self.simulators_action.blockSignals(False)
        self.conn_panel.set_simulators(on)

    def find_python_can(self):
        """Connection > Find other adapters: what python-can can open (PEAK, Kvaser, gs_usb ...)."""
        if not pythoncan.available():
            QtWidgets.QMessageBox.information(self, "Find other adapters", pythoncan.INSTALL_HINT)
            return
        QtWidgets.QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self._python_can_found = pythoncan.detect()
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
        found = self._python_can_found
        if found:
            self._refresh_interfaces(preferred=found[0])
            self.source.setCurrentIndex(self.source.findData(connection.SOCKETCAN))
        QtWidgets.QMessageBox.information(
            self, "Find other adapters",
            ("Found: " + ", ".join(found) + ".\n\nThe first is picked under Interface: choose the bitrate and "
             "Connect.") if found else
            "python-can found no adapters. Is the adapter plugged in, and its vendor driver installed (PEAK, "
            "Kvaser, Vector ...)? You can also type one under Interface as interface:channel, e.g. "
            "pcan:PCAN_USBBUS1 or slcan:/dev/ttyACM0.")

    def _detect_bitrate(self, name: str):
        def progress(br):
            self.statusBar().showMessage(f"Listening on {name} at {br // 1000}k...")
            QtWidgets.QApplication.processEvents()

        found, log = interfaces.detect_bitrate(name, progress=progress)
        if found is None:
            stuck = any("stopped answering" in line for line in log)
            tail = "" if interfaces.is_slcan(name) or stuck else \
                "\n\nIs the key on and the harness connected? You can also pick a bitrate by hand."
            QtWidgets.QMessageBox.warning(
                self, "Auto bitrate", "Couldn't detect the bitrate:\n\n" + "\n".join(log) + tail)
            return None
        idx = self.bitrate.findData(found)
        if idx >= 0:
            self.bitrate.setCurrentIndex(idx)
        return found

    def _show_conn_panel(self):
        self.conn_panel.show()
        self.conn_panel.raise_()

    def _toggle_finder(self):
        self._show_conn_panel()
        self.conn_panel.toggle_finder()

    def _finder_locked(self, bitrate):
        """The signal finder heard steady traffic (it set the bitrate box and saved it already)."""
        where = f"{bitrate // 1000}k" if bitrate else self.iface.currentText()
        self.statusBar().showMessage(f"Signal found at {where}", 8000)
        self._refresh_interfaces(preferred=self.iface.currentText(), sync_bitrate=False)
        if self._auto_pending or self.conn_panel.connect_when_found.isChecked():
            auto, self._auto_pending = self._auto_pending, False
            self.connect()
            if auto and self.ctx.connection is not None:
                self._watch_for_suggestions()
                self._start_auto()

    # --- Auto-Connect (core.autoconnect) ---
    def auto_connect(self):
        """The Connection panel's big button: Disconnect when connected; Connect with what's set by
        hand; otherwise listen first (the finder, listen-only), connect at what it found, and a few
        seconds later offer the known profile that fits and the values other profiles know."""
        if self.ctx.connection is not None or (self.ctx.session and self.ctx.session.offline):
            self.disconnect()
            return
        if self.conn_panel.manual_settings():
            self.connect()
            return
        if self.conn_panel.start_finder():
            self._auto_pending = True

    def _start_auto(self):
        """Auto (core.auto) on the open connection, once a couple of seconds of traffic are in (it
        waits for them itself). Its steps fill the Connection panel's Auto box."""
        session = self.ctx.session
        if session is None or profiles.protocol() == profiles.OBD2:
            return
        bitrate = self.bitrate.currentData() if hasattr(self, "bitrate") else 0
        self.conn_panel.auto.start(session, int(bitrate or 0))

    def _auto_finished(self, machine):
        """Auto is done: the profile for this machine, then its codes, without anybody pressing Read."""
        from ..core import auto
        session = self.ctx.session
        if session is None:
            return
        before = profiles.active()
        self._auto_profile(machine)
        auto.keep_devices(machine)
        now = profiles.active()                 # (Auto checked the one that was in use when it started)
        said = auto.software_of(machine, now) if now is not None and (before is None or now.id != before.id) else None
        if said is not None:
            self.conn_panel.auto.note(said[1])
        if self.ctx.result is None and not session.listen_only and profiles.protocol() != profiles.OBD2:
            self.ctx.run_preset("full")

    def _auto_profile(self, machine):
        """Use the nodes' own PDO layout as the profile when the one in use is a generic one (a
        profile picked for this machine is kept: the layout is in the report)."""
        from ..core import autoconnect, machine_profiles
        session, note = self.ctx.session, self.conn_panel.auto.note
        if session is None:
            return
        if machine.protocol is not None:            # the profile for this machine, when it isn't pinned
            kind = autoconnect.same_kind(self._profiles, machine.protocol)
            got = machine_profiles.choose(machine.protocol, [p for p in kind if not p.id.startswith("sim-")],
                                          profiles.present_pgns(session), profiles.active(),
                                          self.profile_auto.isChecked())
            if got.pid is not None:
                self._load_profiles(preferred=got.pid, quiet=True)
            if got.text:
                note(got.text)
        doc, active = machine.profile_doc(), profiles.active()
        if doc is None:
            return
        try:
            path = machine_profiles.save(machine)       # one per machine: this run brings it up to date
        except (OSError, profiles.ProfileError) as e:
            note(f"The PDO layout couldn't be saved as a profile: {e}")
            return
        pid = os.path.splitext(os.path.basename(path))[0]
        if active is not None and not active.replaceable:
            self._load_profiles(preferred=active.id, quiet=True)        # (yours may be built on it)
            note(f"Kept {active.name} (picked for this machine); the PDO layout is in Details")
            return
        self._auto_applied = True
        self._load_profiles(preferred=pid)
        note(f"Using the nodes' own layout: {profiles.active().name}")

    def _watch_for_suggestions(self, seconds: float = 6.0):
        from ..core.fieldwatch import FieldWatch
        session = self.ctx.session
        self._auto_watch = (FieldWatch(), session)
        session.add_listener(self._auto_watch[0].feed)
        QtCore.QTimer.singleShot(int(seconds * 1000), self._offer_suggestions)

    def _offer_suggestions(self):
        from ..core import autoconnect, observed
        if self._auto_watch is None:
            return
        if self.conn_panel.auto.running:          # Auto first: it may give the machine its own layout
            QtCore.QTimer.singleShot(1000, self._offer_suggestions)
            return
        if getattr(self, "_auto_applied", False):
            self._auto_applied = False
            session = self._auto_watch[1]
            session.remove_listener(self._auto_watch[0].feed)
            self._auto_watch = None
            return
        watch, session = self._auto_watch
        self._auto_watch = None
        session.remove_listener(watch.feed)
        if session is not self.ctx.session:
            return                              # disconnected meanwhile
        watch.refresh()
        found = profiles.arrange(profiles.available_profiles()[0])
        sug = autoconnect.suggest_for(session, watch, found, profiles.active())
        current = profiles.active().name if profiles.active() is not None else "no profile"
        if sug.empty:
            self.statusBar().showMessage(f"Connected. Nothing fits better than {current}", 8000)
            return
        box = QtWidgets.QMessageBox(self)
        box.setWindowTitle("Auto-Connect")
        box.setText("Connected: " + sug.summary() + ".")
        both = use = borrow = None
        if sug.profile is not None:
            name = sug.profile.profile.name
            if sug.borrowed:
                both = box.addButton(f"Use {name} + {sug.values} value(s)", QtWidgets.QMessageBox.ButtonRole.AcceptRole)
            use = box.addButton(f"Use {name}", QtWidgets.QMessageBox.ButtonRole.AcceptRole)
        elif sug.borrowed:
            borrow = box.addButton(f"Add {sug.values} value(s) to {current}",
                                   QtWidgets.QMessageBox.ButtonRole.AcceptRole)
        box.addButton(f"Keep {current}", QtWidgets.QMessageBox.ButtonRole.RejectRole)
        box.exec()
        hit = box.clickedButton()
        if hit is not None and hit in (both, use):
            idx = self.profile.findData(sug.profile.profile.id)
            if idx >= 0:
                self.profile.setCurrentIndex(idx)
        if hit is not None and hit in (both, borrow) and sug.borrowed:
            proto = profiles.protocol() if profiles.protocol() in profiles.GENERIC else profiles.J1939
            try:
                path = observed.save_entries(sug.entries(), profiles.active(), protocol=proto,
                                             source="borrowed from " + ", ".join(sug.sources()))
            except (OSError, profiles.ProfileError) as e:
                QtWidgets.QMessageBox.warning(self, "Auto-Connect", f"Couldn't save the profile: {e}")
                return
            self._load_profiles(preferred=os.path.splitext(os.path.basename(path))[0])
            self.statusBar().showMessage(f"Added {sug.values} value(s) from {', '.join(sug.sources())}", 8000)

    def toggle_connect(self):
        if self.ctx.connection is not None or (self.ctx.session and self.ctx.session.offline):
            self.disconnect()
        else:
            self.connect()

    def _connect_on_startup(self):
        """'Connect on startup' without an error dialog on every launch when the adapter isn't
        plugged in: just say so in the status bar."""
        self._refresh_interfaces()
        name = self.iface.currentText()
        if not pythoncan.is_spec(name) and not any(i.name == name for i in interfaces.list_interfaces()):
            self.statusBar().showMessage("Not connected: " + interfaces.no_adapter_hint().split("\n")[0], 15000)
            return
        self.connect()

    def _ensure_up(self, name: str) -> bool:
        """Bring a real SocketCAN interface up at the selected bitrate and listen-only setting if
        it's down or set differently, so Connect works in one click without a trip to the terminal.
        A USB adapter like the CANable comes up 'down' on every plug-in, and a stopped signal finder
        leaves it listen-only at whatever bitrate it was trying; this configures it (using the
        passwordless rule if installed, else one graphical prompt). Returns False only if bring-up
        was needed and failed."""
        if name.startswith("vcan"):
            return True
        info = next((i for i in interfaces.list_interfaces() if i.name == name), None)
        if info is None:
            return True                     # missing: let open_connection give the 'plugged in?' error
        bitrate = self.bitrate.currentData()
        listen_only = self.listen_only.isChecked()
        fd = int(self.fd_rate.currentData() or 0)
        if bitrate != AUTO_BITRATE and not interfaces.needs_setup(info, bitrate, listen_only, fd):
            return True
        QtWidgets.QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            if bitrate == AUTO_BITRATE:     # listen first: one already up may be at another machine's bitrate
                bitrate = self._detect_bitrate(name)
                if bitrate is None:
                    return False
            ok, msg = interfaces.bring_up(name, bitrate, listen_only, data_bitrate=fd)
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
        if not ok:
            QtWidgets.QMessageBox.critical(
                self, "Connect", f"Couldn't bring {name} up:\n{msg}\n\nIf it mentions a password, set up "
                "Settings → passwordless CAN access once. If it mentions listen-only, untick it.")
            return False
        self.statusBar().showMessage(f"{name} is up at {bitrate // 1000}k", 4000)
        self._refresh_interfaces(preferred=name)
        return True

    def connect(self, kind=None):
        self.conn_panel.stop_finder()       # (from the menu / shortcut while it runs)
        kind = kind or self.source.currentData()
        channel = self.iface.currentText().strip() or "can0"
        if kind == connection.REPLAY:
            if not self._replay_path:
                path, _ = QtWidgets.QFileDialog.getOpenFileName(
                    self, "Replay candump log", config.data_dir(), "CAN logs (*.log *.txt *.asc *.trc);;All files (*)")
                if not path:
                    return
                self._replay_path = path
            channel = self._replay_path
        from ..core.settings import Settings
        elm_j1939 = (Settings().get("elm.protocol") or "0").upper() == "A"
        if kind == connection.OBD_SIM or (kind in (connection.ELM, connection.ELM_SIM) and not elm_j1939):
            self._use_protocol(profiles.OBD2)
        elif kind in (connection.ELM, connection.ELM_SIM) and not profiles.speaks_j1939():
            self._use_protocol(profiles.J1939)
        elif kind == connection.SIMULATOR and not profiles.speaks_j1939():
            self._use_protocol(profiles.J1939)
        elif kind == connection.PROFILE_SIM and profiles.protocol() == profiles.OBD2:
            self._use_protocol(profiles.J1939)
        elif kind == connection.CANOPEN_SIM and not profiles.speaks_canopen():
            self.profile.setCurrentIndex(max(self.profile.findData("sim-canopen"), 0))
        if kind == connection.SOCKETCAN:
            if channel not in [i.name for i in interfaces.list_interfaces()]:
                self._refresh_interfaces()          # plugged in since the list was filled?
                channel = self.iface.currentText().strip() or "can0"
            if not self._ensure_up(channel):
                return
        if kind in (connection.ELM, connection.ELM_SIM):
            self._connect_elm(kind)
            return
        try:
            conn = open_connection(kind, channel, listen_only=self.listen_only.isChecked(),
                                   profile=profiles.active(), bitrate=self.bitrate.currentData())
        except Exception as e:
            missing = kind == connection.SOCKETCAN and not pythoncan.is_spec(channel) and not any(
                i.name == channel for i in interfaces.list_interfaces())
            hint = ("\n\n" + interfaces.no_adapter_hint() + "\n\nA different kind of adapter (PEAK, Kvaser, "
                    "Vector ...)? Try Connection → Find other adapters.") if missing else ""
            QtWidgets.QMessageBox.critical(self, "Connect", f"Could not open {channel}: {e}{hint}")
            self._replay_path = ""
            return
        self.ctx.bitrate = (self.bitrate.currentData() or 250000) if kind == connection.SOCKETCAN else 250000
        self.ctx.result = None
        self.ctx.set_connection(conn)
        self._replay_path = ""

    def _connect_elm(self, kind: str):
        """Open a Bluetooth OBD adapter on a worker thread: the Bluetooth link, the adapter's reset
        and the vehicle's protocol search can take several seconds."""
        if self._elm_connecting:
            return
        from ..core.settings import Settings
        settings = Settings()
        protocol = settings.get("elm.protocol") or "0"
        addr = self.conn_panel.bt_adapter.currentData() if kind == connection.ELM else (
            "sim:j1939" if protocol.upper() == "A" else f"sim:{settings.get('elm.sim_vehicle') or '11'}")
        if not addr:
            r = QtWidgets.QMessageBox.question(
                self, "Connect", "No Bluetooth OBD adapter is picked yet. Pair one now?",
                QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
                QtWidgets.QMessageBox.StandardButton.Yes)
            if r == QtWidgets.QMessageBox.StandardButton.Yes:
                self.manage_bluetooth()
            return
        label = self._bt_label() if kind == connection.ELM else "the simulated adapter"
        bus = settings.get("elm.bus") or ""
        self._elm_connecting = True
        self.connect_btn.setEnabled(False)
        self.connect_btn.setText("Connecting…")
        self.statusBar().showMessage(f"Connecting to {label}…")

        def work():
            try:
                conn = open_connection(kind, addr, elm_protocol=protocol, listen_only=self.listen_only.isChecked(),
                                       elm_bus=bus if kind == connection.ELM else "")
            except Exception as e:          # reported in the window
                self._elm_opened.emit(None, (label, e))
                return
            self._elm_opened.emit(conn, None)
        import threading
        threading.Thread(target=work, name="elm-connect", daemon=True).start()

    def _elm_connected(self, conn, error):
        self._elm_connecting = False
        self.connect_btn.setEnabled(True)
        self.connect_btn.setText("Connect")
        if conn is None:
            label, e = error
            self.statusBar().clearMessage()
            QtWidgets.QMessageBox.critical(
                self, "Connect", f"Couldn't connect to {label}:\n{e}\n\nIs the adapter plugged into the vehicle "
                "and paired with this computer (Pair / Manage Adapters)? Some adapters only wake with the key on.")
            return
        if self.ctx.connection is not None:     # connected to something else meanwhile
            conn.close()
            return
        self.ctx.bitrate = getattr(conn.session.backend, "bitrate", 0) or 500000
        self.ctx.result = None
        self.ctx.set_connection(conn)
        b = conn.session.backend
        self.statusBar().showMessage(f"Connected: {conn.describe()}" + (f", battery {b.voltage}" if b.voltage else "")
                                     + (f", {b.protocol_name}" if b.protocol_name else ""), 8000)

    def disconnect(self, quiet: bool = True):
        self.conn_panel.auto.forget()           # (what it found stays on screen)
        conn = self.ctx.connection
        iface = str(getattr(conn.session.backend, "channel", "") or "") \
            if conn is not None and conn.kind == connection.SOCKETCAN else ""
        self.ctx.set_connection(None)       # the Log tool stops a running capture by itself
        if quiet and iface and not iface.startswith("vcan") and not pythoncan.is_spec(iface):
            # down where that needs no password: it can't disturb the next machine it's plugged into
            threading.Thread(target=interfaces.go_quiet, args=(iface,), name="can-quiet", daemon=True).start()

    def replay_log(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Replay candump log", config.data_dir(), "CAN logs (*.log *.txt *.asc *.trc);;All files (*)")
        if not path:
            return
        self.disconnect()
        self.source.setCurrentIndex(self.source.findData(connection.REPLAY))
        self._replay_path = path
        self.connect(connection.REPLAY)

    def open_log(self, path=None):
        if not path:
            path, _ = QtWidgets.QFileDialog.getOpenFileName(
                self, "Open candump log", config.data_dir(), "CAN logs (*.log *.txt *.asc *.trc);;All files (*)")
            if not path:
                return
        self.disconnect()
        QtWidgets.QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            session, n, markers = load_log_session(path)
            result = scan.offline_result(session)
            result.source = f"{path} ({n} frames)"
        except Exception as e:
            QtWidgets.QMessageBox.critical(self, "Open log", str(e))
            return
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
        self._offline_label = f"Log: {os.path.basename(path)} ({n} frames)"
        self.ctx.set_offline_session(session, result)
        if markers:
            t0 = session.raw[0].timestamp if session.raw else markers[0][0]
            lines = "\n".join(f"  +{t - t0:7.2f}s   {label}" for t, label in markers)
            QtWidgets.QMessageBox.information(
                self, "Markers in log",
                f"Found {len(markers)} timestamp marker(s) written by the capture tool:\n\n{lines}")

    def export_csv(self):
        s = self.ctx.session
        if s is None or not s.raw:
            QtWidgets.QMessageBox.information(self, "Export CSV", "No frames to export yet.")
            return
        d = config.ensure_dir(config.logs_dir())
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Export frames as CSV",
                                                        os.path.join(d, f"frames_{stamp}.csv"), "CSV (*.csv)")
        if not path:
            return
        with s.lock:
            frames = list(s.raw)
        n = storage.write_csv(path, frames)
        if path not in self.ctx.saved_paths:
            self.ctx.saved_paths.append(path)
        self.statusBar().showMessage(f"Wrote {n} frames to {path}", 8000)

    def export_logs(self):
        ExportDialog(self.ctx, self).exec()

    def _install_sudoers(self):
        if interfaces.sudoers_installed():
            QtWidgets.QMessageBox.information(self, "Passwordless CAN access",
                                              "Already set up — bringing up a CAN interface won't ask "
                                              "for a password.")
            return
        import getpass
        user = getpass.getuser()
        if QtWidgets.QMessageBox.question(
                self, "Set up passwordless CAN access",
                f"This adds a system rule so your user ({user}) can bring CAN interfaces up without "
                "a password.\n\nIt only permits 'ip link set canN ...' as root — nothing else — and "
                "stores no password anywhere. You'll be asked for your password once now to install "
                "it.\n\nProceed?",
                QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.Cancel,
                QtWidgets.QMessageBox.StandardButton.Cancel) != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        QtWidgets.QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            ok, msg = interfaces.install_sudoers(user)
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
        box = QtWidgets.QMessageBox.information if ok else QtWidgets.QMessageBox.warning
        box(self, "Passwordless CAN access", msg)

    def edit_units(self):
        start = units.prefs(self.units.currentData())
        dlg = UnitsDialog(start, self)
        if not dlg.exec():
            return
        units.set_custom(dlg.choice())
        self.settings.beginGroup("units_custom")
        for q, u in units.custom().items():
            self.settings.setValue(q, u)
        self.settings.endGroup()
        if self.units.currentData() != units.CUSTOM:
            self.units.setCurrentIndex(self.units.findData(units.CUSTOM))    # emits units_changed
        else:
            self.ctx.units_changed.emit(units.CUSTOM)
        self.statusBar().showMessage(f"Units: {units.describe(units.CUSTOM)}", 6000)

    def edit_sound(self):
        s = self.settings
        dlg = SoundDialog(s.value("sound/speaker", "true") in (True, "true"),
                          str(s.value("sound/buzzer", "auto")), self)
        if dlg.exec():
            s.setValue("sound/speaker", dlg.speaker.isChecked())
            s.setValue("sound/buzzer", dlg.buzzer())

    def edit_keys(self):
        if KeybindDialog(self.hotkeys, self).exec():
            self.log_panel._sync()

    def _obd_reports(self) -> dict:
        sn = self.obd.model.sniffer
        if self._protocol != profiles.OBD2 or not (sn.dtcs or sn.values or sn.info):
            return {}
        return {"obd_report.txt": report.build_obd_report(sn, system=self.ctx.units)}

    def _capture_meta(self) -> dict:
        s = self.ctx.session
        meta = {"source": self.ctx.connection.describe() if self.ctx.connection else "offline",
                "profile": self.profile.currentData() or "none", "units": self.ctx.units}
        if self.ctx.connection is not None and self.ctx.connection.kind == connection.SOCKETCAN:
            meta.update(interface=self.iface.currentText(), bitrate=self.ctx.bitrate)
        elif self.ctx.connection is not None and self.ctx.connection.kind in (connection.ELM, connection.ELM_SIM):
            b = self.ctx.connection.session.backend
            meta.update(adapter=b.channel, adapter_chip=b.stn or b.version, vehicle_protocol=b.protocol_name,
                        timestamps="taken on this computer when each answer arrived over Bluetooth")
        if s is not None:
            meta["listen_only"] = s.listen_only
        found = getattr(getattr(self.conn_panel, "auto", None), "machine", None)
        jobs = found.roles_meta() if found is not None else []
        if jobs:
            meta["roles"] = jobs            # which controller does which job, so the log's states can say
        meta["front_end"] = f"desktop {__version__}"
        from .. import plugins
        loaded = [f"{p.name or p.id} {p.version}".strip() for p in plugins.loaded()]
        if loaded:
            meta["plugins"] = loaded
        return meta

    # ------------------------------------------------------------------
    # periodic updates
    # ------------------------------------------------------------------
    def _open_transmit(self):
        conn = self.ctx.connection
        if conn is not None and getattr(conn.session.backend, "kind", "") == "elm327":
            QtWidgets.QMessageBox.information(
                self, "Transmit a frame", "Transmit needs a CAN interface. A Bluetooth OBD adapter only sends "
                "OBD-II and UDS requests (Diagnostics → Read a module works through it).")
            return
        TransmitDialog(self.ctx, self.transmitter, self).exec()

    def _open_dpf(self):
        from .dpf_dialog import DpfDialog
        if getattr(self, "_dpf_dialog", None) is None:
            self._dpf_dialog = DpfDialog(self.ctx, self)
        self._dpf_dialog.show()
        self._dpf_dialog.raise_()

    def _open_uds(self):
        from .uds_dialog import UdsDialog
        UdsDialog(self.ctx, self).exec()

    def _session_changed(self, session):
        # Fresh transmitter per connection: transmit mode is always off again on a new bus.
        self.transmitter = transmit.Transmitter(session)
        live = self.ctx.live
        offline = session is not None and session.offline
        self.connect_btn.setText("Disconnect" if (live or offline) else "Connect")
        self.conn_panel.set_connected(bool(live or offline))
        self.conn_panel.auto.refresh()
        self._bus_session, self._bus_level, self._bus_was_ok = session, link.OFF, False
        self._module_alerts, self._module_t = roster.Alerts(), 0.0
        for w in (self.source, self.iface, self.rescan_btn, self.bitrate, self.conn_panel.bt_adapter,
                  self.conn_panel.bt_vehicle):
            w.setEnabled(not live)
        if live:
            self.conn_label.setText(self.ctx.connection.describe()
                                    + ("  [listen-only]" if session.listen_only else ""))
        elif offline:
            self.conn_label.setText(getattr(self, "_offline_label", "Log file"))
        else:
            self.conn_label.setText("Not connected")
            self.lamps.set_lamps({})
        self.detect_bar.hide()
        self._detect_dismissed.clear()
        self._last_counts = (time.time(), session.rx_count if session else 0, session.bytes_count if session else 0)
        self._tick()

    def _result_ready(self, result):
        if result.offline:
            self.tabs.setCurrentWidget(self.codes)
        msg = f"{result.title}: {result.code_count} code(s)"
        if result.unsure:
            msg = f"{result.title}: codes not known. {result.unsure}"
        elif result.listen_only and not result.offline:
            msg += " (listen-only: only broadcast data)"
        self.statusBar().showMessage(msg, 8000)
        # Results populate the lamp strip and tables; make sure that growth didn't push the
        # window off-screen (belt-and-suspenders on top of the wrapping layouts).
        QtCore.QTimer.singleShot(0, self._fit_to_screen)

    def _tick(self):
        s = self.ctx.session
        if self._protocol == profiles.OBD2:
            self.obd.tick()
        else:
            self.live.sample()
        self.pack.tick()
        self.log_panel.refresh()
        for fn in self._plugin_refresh:
            try:
                fn()
            except Exception as e:
                self.statusBar().showMessage(f"Plugin error: {e}", 5000)
        self._update_link_lamps(s)
        cur = self.tabs.currentWidget()
        self.monitor.refresh()              # always: it consumes the frame stream
        for t in (self.codes, self.live, self.network):
            if t is cur:
                t.refresh()
        if s is None:
            self.traffic_label.setText("")
            self.error_label.setText("")
            self.rec_label.setText("")
            return
        self.lamps.set_lamps(s.current_lamps())
        if not s.offline:
            self._check_detection(s)
            self._check_modules(s)
            now = time.time()
            t0, n0, b0 = self._last_counts
            if now - t0 >= 1.0:
                dn, db = s.rx_count - n0, s.bytes_count - b0
                # ~67 overhead bits per extended frame + data, plus ~10% bit stuffing
                self._bus_load = ((dn * 67 + db * 8) * 1.1) / (now - t0) / self.ctx.bitrate * 100
                self._fps = dn / (now - t0)
                self._last_counts = (now, s.rx_count, s.bytes_count)
            who = f"{len(self.obd.model.sniffer.modules())} module(s)" if self._protocol == profiles.OBD2 \
                else self._module_count(s)
            backend = s.backend
            if getattr(backend, "kind", "") == "elm327":     # an OBD adapter: no bus load to show
                volts = self.ctx.hub.latest("obd.battery")
                bat = f"  battery {volts.value:.1f} V" if volts is not None and volts.value is not None else ""
                if backend.answers_only:
                    rt = f", last answer {backend.last_round_trip * 1000:.0f} ms" if backend.last_round_trip else ""
                    self.traffic_label.setText(f"{getattr(self, '_fps', 0):.0f} answers/s{rt}{bat}  {who}")
                else:                       # J1939: listening through the adapter
                    self.traffic_label.setText(f"{getattr(self, '_fps', 0):.0f} frames/s (Bluetooth){bat}  {who}")
            else:
                fps = getattr(self, "_fps", 0)
                self.traffic_label.setText(f"{fps:.0f} frames/s  ~{self._bus_load:.0f}% load  {who}")
            if getattr(backend, "finished", False):
                self.traffic_label.setText("Replay finished")
        else:
            self.traffic_label.setText(f"{s.rx_count} frames  {self._module_count(s)}")
        h = s.health
        recent = h.last_error if h.last_error and time.time() - h.last_error_t < 10 else None
        err = h.link_error or h.tx_error or recent
        self.error_label.setText(f"⚠ {err}" if err else "")
        self.error_label.setStyleSheet("color: #e03131" if err else "")
        c = self.log_panel.capture
        rec = self.log_panel.recording
        self.rec_label.setText(f"● REC {c.elapsed():.0f} s, {c.recorded_frames:,} frames" if rec else "")
        self.rec_label.setStyleSheet("color: #e03131; font-weight: bold" if rec else "")

    def _update_link_lamps(self, session):
        """Adapter lamp (re-checked once a second) and bus lamp, in the status bar and the
        Connection sidebar. While connected, a chime when traffic drops out or comes back, so
        someone moving probes hears it without looking."""
        now = time.time()
        kind = self.source.currentData()
        if self.ctx.connection is not None:
            kind = self.ctx.connection.kind
        if now - self._link_checked >= LINK_CHECK_SECS or kind == connection.ELM:
            self._link_checked = now
            if kind == connection.ELM:
                backend = self.ctx.connection.session.backend if self.ctx.connection is not None else None
                self._adapter = link.adapter_status(kind, self._bt_label(), backend=backend)
            else:
                self._adapter = link.adapter_status(kind, self.iface.currentText().strip())
        adapter = self._adapter
        if self.conn_panel.finding:
            bus = link.Status(link.WAIT, "Bus: finding signal…", "The signal finder is listening; see Connection.")
        elif self._protocol == profiles.OBD2 and session is not None and not session.offline:
            bus = link.bus_status(session, now, last_answer=self.obd.model.sniffer.last_answer_t,
                                  polling=self.obd.polling)
        else:
            bus = link.bus_status(session, now)
        self.adapter_lamp.set_status(adapter.level, adapter.text, adapter.detail)
        self.bus_lamp.set_status(bus.level, bus.text, bus.detail)
        self.conn_panel.show_status(adapter, bus)
        if session is None or session is not self._bus_session or not self.ctx.live:
            return
        if bus.level != link.OK and now - session.started_at < link.QUIET_SECS:
            return                  # just connected: the first frames haven't had time to arrive
        was, self._bus_level = self._bus_level, bus.level
        if bus.level == link.IDLE or was == link.IDLE:
            pass                    # a gatewayed car going quiet between requests (or asked again): fine
        elif was == link.OK and bus.level != link.OK:
            self.conn_panel.cue("lost", link_status=True)
        elif was in (link.WAIT, link.BAD) and bus.level == link.OK:
            # Connected first, probes moved after: the first good traffic is "found", later ones "back".
            self.conn_panel.cue("back" if self._bus_was_ok else "found", link_status=True)
        if bus.level == link.OK:
            self._bus_was_ok = True

    # ------------------------------------------------------------------
    def _toggle_fullscreen(self):
        self.showNormal() if self.isFullScreen() else self.showFullScreen()

    def _about(self):
        QtWidgets.QMessageBox.about(
            self, "About CANopener",
            f"<h3>CANopener {__version__}</h3><p>J1939 diagnostics for equipment and vehicles.</p>"
            "<p><b>Reads are free; commands ask first.</b> Reading sends standard requests (J1939, OBD-II, "
            "UDS) and transport-protocol flow control. Clearing codes, on-board tests and module resets "
            "each ask before sending. Tick Listen-only to send nothing.</p>"
            "<p>GPL-2.0-or-later. Car code book from obdex (CC0), VIN makers from NHTSA vPIC, car module "
            "addresses from opendbc (MIT, comma.ai), Mode 06 scaling from python-OBD. Extended live data "
            "you import from OBDb is CC BY-SA 4.0.</p>"
            f"<p>This computer: <b>{install.serial()}</b> (Help &gt; Team access)<br>Qt binding: {QT_API}</p>"
            + self._plugins_html())

    def _set_bundled(self, plugin_id: str, on: bool):
        from .. import plugins
        from ..core.settings import Settings
        plugins.set_bundled(Settings(), plugin_id, on)
        self.statusBar().showMessage(f"{'Switched on' if on else 'Switched off'}: restart CANopener for it to "
                                     f"{'appear' if on else 'go'}.", 8000)

    def _plugins_html(self) -> str:
        from .. import plugins
        found = plugins.discover()
        if not found:
            return ""
        rows = "".join(f"<li>{p.name or p.id} {p.version}" + (f" - <i>{p.error}</i>" if p.error else "") + "</li>"
                       for p in found)
        return f"<p><b>Plugins:</b><ul>{rows}</ul></p>"

    def showEvent(self, ev):
        super().showEvent(ev)
        if getattr(self, "_first_layout", False):
            self._first_layout = False      # (the panel itself never goes below what its content needs)
            QtCore.QTimer.singleShot(0, lambda: self.resizeDocks([self.conn_panel], [CONN_PANEL_WIDTH],
                                                                 Qt.Orientation.Horizontal))
        if not getattr(self, "_checked_pending", False):
            self._checked_pending = True
            QtCore.QTimer.singleShot(300, self.log_panel.check_pending)
            QtCore.QTimer.singleShot(3000, self._startup_check)

    # ------------------------------------------------------------------
    # updates
    # ------------------------------------------------------------------
    def check_updates(self):
        """Help > Check for updates (also where the startup check's result goes)."""
        from .update_dialog import UpdateDialog
        UpdateDialog(self.restart_app, self, status=self._update_status).exec()
        self._update_status = None
        self.update_action.setText("Check for &updates…")

    def _startup_check(self, updates_too: bool | None = None):
        """Every start, in the background (core.startup_check): team access always (a withdrawn
        computer loses the team plugin without being asked); the app and plugins too when Help >
        Check for updates at startup is ticked (on by default). Speaks up only when there's
        something to say: offline in the field is normal, so a failed check says nothing."""
        import threading

        from ..core import startup_check
        if updates_too is None:
            updates_too = self.update_on_start.isChecked()

        def work():
            self._startup_found.emit(startup_check.check(self.core_settings, updates_too=updates_too))
        threading.Thread(target=work, name="startup-check", daemon=True).start()

    def _team_check_if_due(self):
        from ..core import team
        if team.due():
            self._startup_check(updates_too=False)

    def _show_startup_found(self, found):
        t = found.team
        if found.withdrawn:
            QtWidgets.QMessageBox.information(
                self, "Team access withdrawn",
                f"{t.message}\n\nThe team plugin's files are already deleted; restart CANopener to finish.")
        elif t is not None and t.changed:
            self.statusBar().showMessage(t.message, 30000)
        if t is not None and t.update:
            self.team_action.setText(f"&Team access (update {t.update})…")
        if found.app:
            self._show_update_found(found.app)
        if found.any:
            self._found_dialog = dlg = update_dialog.FoundDialog(found, self.restart_app, self)
            dlg.show()

    def team_access(self):
        """Help > Team access: the serial, joining, what's installed (gui/team_dialog.py)."""
        from .team_dialog import TeamDialog
        hint = self.core_settings.get("upload.url") or ""
        TeamDialog(self.restart_app, self, server_hint=hint).exec()
        self.team_action.setText("&Team access…")

    def _show_update_found(self, status):
        self._update_status = status
        self.update_action.setText(f"Update available ({status.latest or 'new'}): install…")
        self.statusBar().showMessage(f"{status.message} Help > Update available to install it.", 30000)

    def _switch_to_handheld(self, on: bool):
        """Settings > Handheld (Pi) screen: save the choice and become the Pygame UI."""
        if not on:
            return
        from .. import frontends
        from ..core.settings import Settings
        ok, why = frontends.available(frontends.DEVICE)
        if not ok:
            QtWidgets.QMessageBox.information(self, "Handheld (Pi) screen", why)
        elif QtWidgets.QMessageBox.question(
                self, "Handheld (Pi) screen",
                "Switch to the handheld's touch UI? CANopener closes and reopens as the Raspberry Pi "
                "screen, in a window here (the mouse is your finger, the keyboard the buttons: F1-F5, "
                "arrows, Enter, mouse wheel for the encoder).\n\nIt opens that way every time until you pick "
                "System > Software > Desktop app instead on the handheld.") == QtWidgets.QMessageBox.StandardButton.Yes:
            settings = Settings()
            settings.set("ui", frontends.DEVICE)
            self.switch_to, self.was_fullscreen = frontends.DEVICE, self.isFullScreen()
            if self.close():
                QtWidgets.QApplication.instance().quit()
                return
            settings.set("ui", frontends.DESKTOP)           # closing was cancelled (unsaved capture)
            self.switch_to = None
        self.handheld_action.blockSignals(True)
        self.handheld_action.setChecked(False)
        self.handheld_action.blockSignals(False)

    def restart_app(self) -> bool:
        """Close (asking about an unsaved capture as usual), then start the new version: under the
        Pi's systemd service by exiting with the code it restarts on, else a fresh process."""
        from ..core import updates
        if not self.close():
            return False
        if updates.under_systemd():
            QtWidgets.QApplication.instance().exit(updates.RESTART_EXIT_CODE)
        else:
            cmd = updates.restart_command()
            from ..core import config  # (start it from the app's folder: see config.install_dir)
            QtCore.QProcess.startDetached(cmd[0], cmd[1:], config.install_dir())
            QtWidgets.QApplication.instance().quit()
        return True

    def closeEvent(self, ev):
        if not self.log_panel.confirm_unsaved():
            ev.ignore()
            return
        QtWidgets.QApplication.instance().removeEventFilter(self.hotkeys)
        QtWidgets.QApplication.instance().removeEventFilter(self._box_watch)
        self.conn_panel.stop_finder()
        self._save_settings()
        self.timer.stop()
        self.uploads.stop()
        if self.ctx.connection is not None:
            self.ctx.connection.close()
        super().closeEvent(ev)

    def edit_upload(self):
        from .upload_dialog import UploadDialog
        if UploadDialog(self.core_settings, self).exec():
            self.uploads.retry_now()
            self.log_panel._sync_upload()
