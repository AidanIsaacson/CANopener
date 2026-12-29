"""The profiles on the unit: rename, reorder, hide and delete them (core.machine_profiles does the work).

Opened from the profile list on CAN > Connect. The soft keys act on the focused profile; Select offers the same,
for a unit with four buttons."""

from ...core import labeling, machine_profiles, profiles
from .base import Row, RowList, Screen, SoftKey, choose, confirm
from .keyboard import KeyboardScreen


class ProfilesScreen(Screen):
    title = "Profiles"

    def __init__(self, app):
        super().__init__(app)
        self.rows = RowList(self._rows)
        self.found: list = []
        self.load()

    def load(self):
        """Read them again: after a change, and on the way in."""
        self.found = profiles.arrange(profiles.available_profiles()[0], include_disabled=True)
        self.hidden = profiles.list_prefs()[1]

    def on_enter(self):
        self.load()

    # --- the list ---
    def _tags(self, p) -> str:
        tags = []
        if self.ctx.settings.get("profile") == p.id:
            tags.append("in use")
        if p.id in self.hidden:
            tags.append("hidden")
        tags.append("made by Auto" if p.by_auto else "yours" if labeling.is_editable(p) else profiles.origin(p))
        return ", ".join(tags)

    def _rows(self):
        rows = [Row("Move one with Up and Down; the order is the one you pick from", kind="header")]
        for p in self.found:
            on = machine_profiles.built_on(p) if labeling.is_editable(p) else []
            rows.append(Row(p.name, self._tags(p), select=lambda p=p: self.menu(p),
                            hint=f"Built on it: {', '.join(on[:2])}" if on else ""))
        old = len(machine_profiles.older_copies())
        if old:
            rows.append(Row(f"Tidy up: put {old} older copies away", kind="action", select=self.tidy,
                            hint="Ones Auto made that a newer one of the same machine replaces. Nothing is deleted"))
        return rows

    def current(self):
        """The profile the focus is on, or None."""
        i = self.rows.view.focus - 1
        return self.found[i] if 0 <= i < len(self.found) else None

    # --- what can be done with one ---
    def menu(self, p):
        mine = labeling.is_editable(p)
        opts = [("Use it", self.use)] + ([("Rename...", self.rename)] if mine else [])
        opts += [("Move up", lambda q: self.move(q, -1)), ("Move down", lambda q: self.move(q, 1)),
                 ("Show it in the list", self.hide) if p.id in self.hidden else ("Hide it from the list", self.hide)]
        opts += [("Delete...", self.delete)] if mine else []
        choose(self.app, p.name, opts, None, lambda fn: fn(p))

    def use(self, p):
        self.ctx.set_profile_auto(False)
        self.ctx.apply_profile(p.id)
        self.ctx.toast(f"Profile: {self.ctx.profile_name()}, for every machine until you pick Auto again")

    def rename(self, p):
        if not labeling.is_editable(p):
            self.ctx.toast(f"{p.name} comes with the app or a plugin: it can't be renamed")
            return

        def done(text):
            try:
                machine_profiles.rename(p, text)
            except (OSError, profiles.ProfileError) as e:
                self.ctx.toast(f"Couldn't rename it: {e}")
                return
            if self.ctx.settings.get("profile") == p.id:
                self.ctx.apply_profile(p.id)
            self.load()
        self.app.push(KeyboardScreen(self.app, "Rename the profile", done, initial=p.name))

    def move(self, p, by: int):
        if machine_profiles.move(self.found, p.id, by):
            self.load()
            self.rows.view.focus = 1 + next(i for i, q in enumerate(self.found) if q.id == p.id)

    def hide(self, p):
        machine_profiles.hide(p.id, p.id not in self.hidden)
        self.load()

    def delete(self, p):
        why = machine_profiles.why_not_removed(p)
        if why:
            self.ctx.toast(why)
            return
        n = len(p.signals)
        confirm(self.app, f"Delete {p.name}?",
                f"It names {n} value{'s' * (n != 1)}." + (" It's in use now: the profile goes back to Auto."
                                                          if self.ctx.settings.get("profile") == p.id else "")
                + "\n\nIts file is kept in the profile folder's 'older', so it can be brought back from a computer.",
                "Delete it", lambda: (self.ctx.remove_profile(p), self.load()))

    def tidy(self):
        n = machine_profiles.tidy()
        self.ctx.toast(f"{n} older copies put away (in the profile folder's 'older')")
        self.load()

    # --- keys ---
    def softkeys(self):
        p = self.current()
        if p is None:
            return [None, None, None, None]
        mine = labeling.is_editable(p)
        i = self.found.index(p)
        return [SoftKey("Move up", lambda: self.move(p, -1), enabled=i > 0),
                SoftKey("Move down", lambda: self.move(p, 1), enabled=i < len(self.found) - 1),
                SoftKey("Rename", lambda: self.rename(p), enabled=mine),
                SoftKey("Delete", lambda: self.delete(p)) if mine else
                SoftKey("Show" if p.id in self.hidden else "Hide", lambda: self.hide(p))]

    def on_action(self, action, n=1):
        return self.rows.on_action(action, n)

    def draw(self, ui, rect):
        self.rows.draw(ui, rect)
