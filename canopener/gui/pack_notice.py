"""The desktop's low-battery alarm for electric trucks (``core.pack_voltage``): a sound, the value's row in red on
Live Data, and a red notice in the window's corner when that row isn't on the screen."""

import time

from ..core import pack_voltage, profiles
from .qt import QtCore, QtGui, QtWidgets


class PackNotice(QtWidgets.QFrame):
    def __init__(self, window):
        super().__init__(window)
        self.window_ = window
        self.watch = pack_voltage.PackWatch()
        self._session = None
        self.setObjectName("packNotice")
        self.setStyleSheet("#packNotice { background: #c92a2a; border: 2px solid white; border-radius: 6px; } "
                           "QLabel { color: white; } QPushButton { background: white; color: #c92a2a; border: none; "
                           "border-radius: 4px; padding: 7px 18px; font-weight: bold; }")
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(14, 8, 14, 10)
        self.head, self.why = QtWidgets.QLabel(), QtWidgets.QLabel()
        font = QtGui.QFont(self.font())
        font.setPointSizeF(max(font.pointSizeF(), 9.0) * 1.7)
        font.setBold(True)
        self.head.setFont(font)
        self.why.setWordWrap(True)
        lay.addWidget(self.head)
        lay.addWidget(self.why)
        row = QtWidgets.QHBoxLayout()
        self.view_btn, self.ok_btn = QtWidgets.QPushButton("View"), QtWidgets.QPushButton("Yeah, ok")
        self.view_btn.setToolTip("The battery's voltage readings on Live Data")
        self.ok_btn.setToolTip("Closes this for five minutes; it won't sound again until the next connection")
        self.view_btn.clicked.connect(self.view)
        self.ok_btn.clicked.connect(self.dismiss)
        for b in (self.view_btn, self.ok_btn):
            b.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)     # (Space and Enter are the log's keys)
            row.addWidget(b)
        lay.addLayout(row)
        self.setFixedWidth(400)
        self.hide()

    @property
    def setting(self):
        return self.window_.core_settings.get(pack_voltage.SETTING)

    def tick(self):
        """A few times a second, whatever tab shows."""
        w = self.window_
        s = w.ctx.session
        if s is not self._session:
            self._session = s
            self.watch.reset()
        live = w.ctx.live and profiles.protocol() != profiles.OBD2
        if self.watch.update(pack_voltage.readings(s) if live else {}, time.time(), self.setting):
            w.conn_panel.cue("alert", always=True)
            w.statusBar().showMessage(". ".join(self.watch.text(self.setting)), 15000)
        w.live.model.alarm = self.watch.low | self.watch.marked
        head, why = self.watch.notice(self.setting)
        if not head or w.live.shows_alarm():
            self.hide()
            return
        self.head.setText(head)
        self.why.setText(why)
        self.adjustSize()
        self.place()
        self.show()
        self.raise_()

    def dismiss(self):
        self.watch.dismiss()
        self.hide()

    def view(self):
        """Live Data, with every battery voltage ticked and charted, the low ones first."""
        w = self.window_
        self.dismiss()
        w.show_tab(w.live)
        w.live.focus_keys(self.watch.keys())
        w.live.table.clearSelection()               # (a selected row would hide its red)

    def place(self):
        area = self.window_.centralWidget()
        corner = QtCore.QPoint(area.width() - self.width() - 12, area.height() - self.height() - 12)
        at = area.mapTo(self.window_, corner)
        self.move(max(0, at.x()), max(0, at.y()))         # the bottom corner: the buttons are at the top


def add_menu(window, menu):
    """Settings > Truck battery alarm: which battery, or none."""
    sub = menu.addMenu("Truck &battery alarm")
    group = QtGui.QActionGroup(sub)
    now = window.core_settings.get(pack_voltage.SETTING)
    for label, value in pack_voltage.CHOICES:
        text = "Auto (from what it reads when connected)" if value == "auto" else label
        a = QtGui.QAction(text, sub, checkable=True)
        a.setChecked(value == now)
        a.triggered.connect(lambda _=False, v=value: window.core_settings.set(pack_voltage.SETTING, v))
        group.addAction(a)
        sub.addAction(a)
    return sub
