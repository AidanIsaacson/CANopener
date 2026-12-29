"""Profiles > Manage profiles: which installed profiles the picker offers, and in what order; your own renamed or
deleted (``core.machine_profiles``: a deleted one's file goes to ``older/`` in the profile folder).

Untick a profile to hide it (from the picker and from machine detection) without uninstalling it,
e.g. a plugin's profiles you keep but don't use. Drag, or use Up / Down, to order the picker. The
choice is saved by ``core.profiles.save_list_prefs``.
"""

import os

from ..core import labeling, machine_profiles, profiles
from .qt import Qt, QtWidgets


class ProfilesDialog(QtWidgets.QDialog):
    def __init__(self, found: list, current: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle("Manage profiles")
        self.resize(560, 440)
        self._default = [p.id for p in found]
        self._by_id = {p.id: p for p in found}
        lay = QtWidgets.QVBoxLayout(self)
        note = QtWidgets.QLabel("Ticked profiles appear in the profile picker, in this order (drag to reorder). "
                                "Unticked ones stay installed but aren't offered or auto-detected.")
        note.setWordWrap(True)
        lay.addWidget(note)

        row = QtWidgets.QHBoxLayout()
        self.list = QtWidgets.QListWidget()
        self.list.setDragDropMode(QtWidgets.QAbstractItemView.DragDropMode.InternalMove)
        self.list.setDefaultDropAction(Qt.DropAction.MoveAction)
        row.addWidget(self.list, 1)
        side = QtWidgets.QVBoxLayout()
        self.buttons = {}
        for text, fn in (("Up", lambda: self._move(-1)), ("Down", lambda: self._move(1)),
                         ("Enable all", lambda: self._check_all(True)), ("Reset order", self._reset),
                         ("Rename…", self.rename), ("Delete…", self.delete), ("Tidy up…", self.tidy)):
            b = QtWidgets.QPushButton(text)
            b.clicked.connect(lambda _=False, fn=fn: fn())
            side.addWidget(b)
            self.buttons[text] = b
        side.addStretch(1)
        row.addLayout(side)
        lay.addLayout(row, 1)
        self.current_note = QtWidgets.QLabel("")
        self.current_note.setStyleSheet("color: gray")
        self.current_note.setWordWrap(True)
        lay.addWidget(self.current_note)

        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok
                                        | QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

        self.current = current
        _, disabled = profiles.list_prefs()
        self._fill([p.id for p in profiles.arrange(found, include_disabled=True)], disabled)
        self.list.itemChanged.connect(lambda _: self._note())
        self.list.currentRowChanged.connect(lambda _: self._sync())
        self._sync()

    def _fill(self, order: list[str], disabled):
        self.list.clear()
        for pid in order:
            p = self._by_id[pid]
            it = QtWidgets.QListWidgetItem(self._title(p))
            it.setData(Qt.ItemDataRole.UserRole, pid)
            it.setToolTip(p.description or p.path)
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsDragEnabled)
            it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsDropEnabled)      # drop between items, not onto them
            it.setCheckState(Qt.CheckState.Unchecked if pid in disabled else Qt.CheckState.Checked)
            self.list.addItem(it)
        self._note()

    @staticmethod
    def _title(p) -> str:
        return f"{p.name}   ({'made by Auto' if p.by_auto else profiles.origin(p)})"

    def selected(self):
        it = self.list.currentItem()
        return self._by_id.get(it.data(Qt.ItemDataRole.UserRole)) if it is not None else None

    def _sync(self):
        p = self.selected()
        for text in ("Rename…", "Delete…"):
            self.buttons[text].setEnabled(p is not None and labeling.is_editable(p))
        self.buttons["Tidy up…"].setEnabled(bool(machine_profiles.older_copies()))

    def _drop(self, pid: str):
        """It's gone from the unit: take it off the list."""
        self._by_id.pop(pid, None)
        self._default = [i for i in self._default if i != pid]
        for r in range(self.list.count()):
            if self.list.item(r).data(Qt.ItemDataRole.UserRole) == pid:
                self.list.takeItem(r)
                break

    # These work at once (Cancel doesn't undo them): each asks, and a deleted file is kept.
    def rename(self, name: str | None = None):
        p = self.selected()
        if p is None or not labeling.is_editable(p):
            return
        if name is None:
            name, ok = QtWidgets.QInputDialog.getText(self, "Rename profile", "Name:", text=p.name)
            if not ok:
                return
        if machine_profiles.rename(p, name):
            p.name = name.strip()
            self.list.currentItem().setText(self._title(p))

    def delete(self):
        p = self.selected()
        if p is None:
            return
        why = machine_profiles.why_not_removed(p)
        if why:
            QtWidgets.QMessageBox.information(self, "Delete profile", why)
            return
        yes = QtWidgets.QMessageBox.question(
            self, "Delete profile", f"Delete {p.name}?\n\nIt names {len(p.signals)} value(s). Its file is kept in the "
            "profile folder's 'older', so it can be brought back.", QtWidgets.QMessageBox.StandardButton.Yes
            | QtWidgets.QMessageBox.StandardButton.No, QtWidgets.QMessageBox.StandardButton.No)
        if yes == QtWidgets.QMessageBox.StandardButton.Yes and machine_profiles.remove(p):
            self._drop(p.id)
            self._sync()

    def tidy(self):
        old = machine_profiles.older_copies()
        ids = [os.path.splitext(os.path.basename(x))[0] for x in old]
        names = [self._by_id[i].name for i in ids if i in self._by_id]
        yes = QtWidgets.QMessageBox.question(
            self, "Tidy up", f"Put {len(old)} older copies away? A newer profile of the same machine replaces each. "
            "Their files are kept in the profile folder's 'older'.\n\n" + "\n".join(names[:12]),
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.No)
        if yes == QtWidgets.QMessageBox.StandardButton.Yes:
            machine_profiles.tidy(old)
            for pid in ids:
                self._drop(pid)
            self._sync()

    def _move(self, delta: int):
        r = self.list.currentRow()
        to = r + delta
        if r < 0 or not 0 <= to < self.list.count():
            return
        it = self.list.takeItem(r)
        self.list.insertItem(to, it)
        self.list.setCurrentRow(to)

    def _check_all(self, on: bool):
        for i in range(self.list.count()):
            self.list.item(i).setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)

    def _reset(self):
        self._fill(list(self._default), self.disabled())

    def _note(self):
        hidden = self.current and self.current in self.disabled()
        self.current_note.setText("The profile in use now is unticked: the picker switches to (none) when you "
                                  "press OK." if hidden else "")

    def order(self) -> list[str]:
        return [self.list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.list.count())]

    def disabled(self) -> set[str]:
        return {self.list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.list.count())
                if self.list.item(i).checkState() != Qt.CheckState.Checked}

    def accept(self):
        profiles.save_list_prefs(self.order(), self.disabled())
        super().accept()
