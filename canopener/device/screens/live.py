"""Live Data: every decoded value on the bus *and* every meter probe, in one list.

Tick (Select / tap) the values that matter, then Grid shows them big with a trace, a probe
voltage next to engine speed (DESIGN.md's pedal-sensor use case, step 4). Double-tapping a tile
in the grid enlarges it, with the others stacked beside it. The models are
``core.live`` (J1939 / OBD-II) and ``core.measure.MeasurementLiveData`` (meters).

What's picked, the grid and the enlarged value are kept (``device.live_view`` in settings.json,
``SavedView``), so they're still there after another screen or a restart: a picked value comes
back as soon as it's on the bus again.

**Group** (button 5, in place of Back, while the list shows) puts the values under a heading per
controller (who sends each value) or per group (``core.live.sections``), and folds or opens every
heading. When button 5 does something else, a **Group** row at the top of the list does the same.
Select (or a tap) on a heading folds it away; the grouping and which headings are folded are kept.
"""

import re
import time
from collections import Counter

import pygame

from ... import canopen
from ...core import profiles, units
from ...core.canopen import source_name
from ...core.live import GROUP_KIND, GROUP_NONE, GROUP_SOURCE, Collapsed, named_first, sections
from ...obd import pid_name
from .. import input as inp
from ..ui import GridView, ListView, draw_scroll_bar, scroll_bar_w
from .base import Screen, SoftKey, choose, empty_state, log_key

TRACE_SECONDS = 60
VIEW = "device.live_view"           # {"grid": bool, "picks": [[model, signal key, source], ...], "zoom": pick,
#                                      "collapsed": {grouping: [section id, ...]}}
GROUPING = "device.live_group"      # none / source / group (the Group key, or the list's Group row)
GROUPINGS = [("One list", GROUP_NONE), ("By controller", GROUP_SOURCE), ("By group", GROUP_KIND)]
FOLD_ALL, OPEN_ALL = "fold-all", "open-all"
NAME_IT = "name"                    # (Group dialog) name the value under the cursor
SCALE_IT = "scale"                  # ... give it a unit and scale
NAME_MODULE = "module"              # ... name the module it's from
STATE_IT = "state"                  # ... say what the machine is doing while it reads above a threshold


class GroupRow:
    """The list's first row when button 5 isn't free for the Group key: how it's grouped."""


class Head:
    """A section heading in the list: the model it's from and its ``core.live.Section``."""

    def __init__(self, model_id: str, model, section):
        self.model_id, self.model, self.section = model_id, model, section

    @property
    def id(self) -> str:
        return f"{self.model_id}:{self.section.id}"


def _ident(model_id: str, key) -> tuple:
    return (model_id, *key)


class SavedView:
    """The Live page's picks, grid and enlarged value, kept in settings. Picks saved earlier are
    picked again as their values turn up (a model's rows only exist once something arrives), and
    stay saved meanwhile, so a value that's slow to appear isn't forgotten."""

    def __init__(self, settings, key: str = VIEW):
        self.settings, self.key = settings, key
        saved = settings.get(key) or {}
        self.grid = bool(saved.get("grid"))
        self.zoom = tuple(saved["zoom"]) if saved.get("zoom") else None
        self.pending = [tuple(p) for p in saved.get("picks") or []]     # saved, not picked again yet
        self.collapsed = Collapsed(saved.get("collapsed"))

    def restore(self, models: dict):
        """Pick again the saved values that have turned up. ``models``: id -> LiveData."""
        still = []
        for p in self.pending:
            m = models.get(p[0])
            key = tuple(p[1:])
            if m is not None and key in m.rows:
                m.select(key, True)
            else:
                still.append(p)
        self.pending = still

    def picks(self, models: dict) -> list[tuple]:
        now = [_ident(mid, k) for mid, m in models.items() for k in m.selected if k in m.rows]
        return now + [p for p in self.pending if p not in now]

    def save(self, models: dict, grid: bool):
        self.grid = grid
        value = {"grid": grid, "picks": [list(p) for p in self.picks(models)],
                 "zoom": list(self.zoom) if self.zoom else None}
        if self.collapsed.to_dict():
            value["collapsed"] = self.collapsed.to_dict()
        if value != (self.settings.get(self.key) or {}):
            self.settings.set(self.key, value)

    def forget(self):
        self.pending, self.zoom = [], None


RAW = "raw"         # the unit of bytes nothing decodes yet: drawn small, so they don't pass for a reading
UNNAMED = re.compile(r"^[0-9A-F]{4}:[0-9A-F]{2}$")     # a CANopen object nothing names yet (core.auto)


def split_name(name: str, shared: set) -> tuple[str, str]:
    """A value of a reading with several ("Emission control device run time (AECD 6-10): AECD 9
    timer 1 ?") -> (its own part, the reading's name), when other rows share that reading; else
    (name, "")."""
    head, sep, tail = name.partition(": ")
    return (tail, head) if sep and head in shared else (name, "")


def fmt_value(model, row, system: str) -> tuple[str, str, str, bool]:
    """(value, unit, "min - max" once it has moved, out of range) for one live row."""
    sig = row.sig
    flag = getattr(model, "flags", {}).get(row.key, "")
    if row.value is None:
        return (flag or "--"), "", "", bool(flag)
    if isinstance(row.value, str):          # a text signal: the message, and the others it showed
        others = [m for m in getattr(row, "recent", ()) if m != row.value]
        return row.value, RAW if sig.unit == RAW else "", " · ".join(others[-3:]), False
    text = sig.text(row.value) if getattr(sig, "enum", False) else None
    if text is not None:
        return text, "", "", False
    v, unit = units.convert(row.value, sig.unit, system)
    nd = units.display_decimals(sig.unit, unit, sig.decimals)
    lo = units.convert(row.lo, sig.unit, system)[0]
    hi = units.convert(row.hi, sig.unit, system)[0]
    lohi = "" if lo is None or f"{lo:.{nd}f}" == f"{hi:.{nd}f}" else f"{lo:.{nd}f} - {hi:.{nd}f}"   # once it moves
    return f"{v:.{nd}f}", unit, lohi, sig.out_of_range(row.value)


def trace_points(row, system: str) -> list:
    cut = (row.t or time.time()) - TRACE_SECONDS       # back from the newest value (a replayed log too)
    pts = list(row.points)[-TRACE_SECONDS * 20:]
    return [(t, units.convert(v, row.sig.unit, system)[0]) for t, v in pts if t >= cut]


def draw_fold_arrow(ui, r, folded: bool, color="accent"):
    """A heading's triangle: pointing right when folded, down when open (drawn: not every font
    has the arrow characters)."""
    if folded:
        pts = [(r.left, r.top), (r.right, r.centery), (r.left, r.bottom)]
    else:
        pts = [(r.left, r.top + r.h * .2), (r.right, r.top + r.h * .2), (r.centerx, r.bottom - r.h * .1)]
    pygame.draw.polygon(ui.surface, ui.color(color), pts)


def digits_px(ui, texts, px: int, max_w: int) -> int:
    """The biggest size up to ``px`` where the widest of ``texts`` fits: a cut-off number is worse
    than a smaller one. Below the list's size it stops, and a long word is shortened instead."""
    w = max(ui.theme.font("huge", px).size(x)[0] for x in texts)
    return px if w <= max_w else max(ui.theme.font_px["big"], int(px * max_w / w))


def draw_value_tile(ui, r, model, row, system: str, focused: bool = False, source: str = ""):
    t = ui.theme
    value, unit, lohi, bad = fmt_value(model, row, system)
    alarm = row.key in getattr(model, "alarm", ())      # the whole tile in red: it has to be seen
    dim, faint = ("on_bad", "on_bad") if alarm else ("dim", "faint")
    ui.panel(r, "bad" if alarm else "panel", t.radius * 2)
    if focused:
        ui.fill(r, "focus", t.radius * 2, max(3, t.pad // 2))
    pad = t.pad
    ui.text(row.sig.name, (r.x + pad, r.y + pad), "body", dim, valign="top", max_w=r.w - 2 * pad)
    if source:
        ui.text(source, (r.right - pad, r.y + pad + t.font("body").get_linesize()), "small", faint,
                align="right", valign="top", max_w=r.w - 2 * pad)
    roomy = r.h > t.touch * 4.5                         # an enlarged tile: bigger digits, a taller trace
    # the digits as big as the tile allows (they're read from arm's length), up to the enlarged size
    px = min(round(t.font_px["huge"] * 1.7), round(r.h * .34) if roomy else round(r.h * .36))
    if unit == RAW:                                     # bytes nothing decodes yet: not a reading
        px = t.font_px["body"]
    # sized for the lowest and highest seen too, so the digits don't change size as the value moves
    px = digits_px(ui, [value, *(lohi.split(" - ") if row.lo is not None and lohi else ())], px,
                   r.w - 2 * pad - t.touch)
    vr = ui.text(value, (r.x + pad, r.y + r.h * (.33 if roomy else .48)), "huge", "on_bad" if alarm else
                 "dim" if unit == RAW else "bad" if bad else "text", px=px,
                 max_w=r.w - 2 * pad - t.touch)
    if unit:
        ui.text(unit, (vr.right + pad // 2, vr.bottom - t.pad), "body", dim, valign="center")
    small = t.font("small").get_linesize()
    top = r.y + r.h * (.52 if roomy else .68)           # the trace ends above the min - max line
    spark = pygame.Rect(r.x + pad, top, r.w - 2 * pad, max(4, r.bottom - pad - small - top))
    ui.sparkline(spark, trace_points(row, system), "on_bad" if alarm else "warn" if bad else "accent")
    if lohi:
        ui.text(lohi, (r.right - pad, r.bottom - pad - small // 2), "small", faint, align="right", valign="center")


class LivePage(Screen):
    title = "Live"

    def __init__(self, app):
        super().__init__(app)
        self.view = ListView()
        self.grid = GridView()
        self.saved = SavedView(self.ctx.settings)
        self.big = self.saved.grid
        self.only_picked = False
        self.entries: list = []
        self._naming = None                 # the value the Group dialog offered to name

    # --- data ---
    def models(self):
        return list(self._by_id().values())

    def _by_id(self) -> dict:
        """The main bus, the watched second bus while there is one, the meters."""
        ctx = self.ctx
        out = {"can": ctx.can_model}
        if ctx.second is not None:
            out["can2"] = ctx.second_live
        out["meter"] = ctx.meter_live
        return out

    def _keep(self):
        """Pick again what was saved, and save what's picked now (only writes on a change)."""
        models = self._by_id()
        self.saved.restore(models)
        self.saved.save(models, self.big)

    def _ident_of(self, m, k) -> tuple:
        mid = next((i for i, mm in self._by_id().items() if mm is m), "can")
        return _ident(mid, k)

    def _tap_tile(self, i, items):
        if self.grid.tap(i):                    # a double tap: enlarged, or back in the grid
            z = self.grid.zoom
            self.saved.zoom = self._ident_of(*items[z]) if z is not None and z < len(items) else None

    @property
    def grouping(self) -> str:
        """Headings as chosen; until somebody chooses, by controller on a machine with values to ask for."""
        return self.ctx.settings.get(GROUPING) or (GROUP_SOURCE if canopen.READS else GROUP_NONE)

    def _entries(self):
        """The ``GroupRow``, then (model, key) per value, with a ``Head`` before each section when
        the list is grouped (a folded section's values are left out). Empty when there's nothing."""
        by = self.grouping
        out = []
        for mid, m in self._by_id().items():
            keys = [k for k in list(m.order) if not self.only_picked or k in m.selected]
            if by == GROUP_NONE or not keys:
                out += [(m, k) for k in named_first(m, keys)]
                continue
            for sec in sections(m, by, keys):
                head = Head(mid, m, sec)
                out.append(head)
                if not self.saved.collapsed.is_folded(by, head.id):
                    out += [(m, k) for k in sec.keys]
        if out and not self.app.back_on_button5():      # no Group key: the choice is the first row
            out.insert(0, GroupRow())
        return out

    def _open_car_keys(self) -> set | None:
        """The car's values in open sections when some are folded (None: nothing folded), so the
        folded ones are asked in the background and what's on screen refreshes faster."""
        heads = [e for e in self.entries if isinstance(e, Head)]
        if not any(self.saved.collapsed.is_folded(self.grouping, h.id) for h in heads):
            return None
        car = self.ctx.obd_live
        return {k for e in self.entries if isinstance(e, tuple) and e[0] is car for k in [e[1]]}

    def _heads(self) -> list:
        """Every heading under the current grouping, folded ones included."""
        by = self.grouping
        if by == GROUP_NONE:
            return []
        return [Head(mid, m, sec) for mid, m in self._by_id().items()
                for sec in sections(m, by, [k for k in m.order if not self.only_picked or k in m.selected])
                if sec.keys]

    def choose_grouping(self):
        """The Group row: one list, by controller or by group; fold or open every heading; and name
        the value under the cursor (it goes into the profile)."""
        options = list(GROUPINGS)
        got = self.focused_row()
        row = got[0].rows.get(got[1]) if got else None       # (gone if the list changed under the cursor)
        self._naming = row.sig if row is not None else None
        self._naming_row = row
        if self._naming is not None and self.ctx.can_name(self._naming):
            options.append((f"Name '{self._naming.name}'...", NAME_IT))
            if self.ctx.can_scale(self._naming):
                options.append((f"Unit and scale of '{self._naming.name}'...", SCALE_IT))
                options.append((f"What '{self._naming.name}' means for the machine...", STATE_IT))
        self._module = self._focused_module(got, row)
        if self._module is not None:
            options.append((f"Name module '{source_name(self._module)}'...", NAME_MODULE))
        heads = self._heads()
        if heads:
            folded = all(self.saved.collapsed.is_folded(self.grouping, h.id) for h in heads)
            options.append(("Open every heading", OPEN_ALL) if folded else ("Fold every heading", FOLD_ALL))
        named = any(v in (NAME_IT, NAME_MODULE, STATE_IT) for _, v in options)
        choose(self.app, "Group, or name a value" if named else "Group the values",
               options, self.grouping, self._grouping_picked)

    def _grouping_picked(self, value):
        if value == NAME_IT:
            self.ask_name(self._naming)
            return
        if value == SCALE_IT:
            self.ask_unit(self._naming, self._naming_row)
            return
        if value == NAME_MODULE:
            self.ask_module_name(self._module)
            return
        if value == STATE_IT:
            self.ask_state(self._naming)
            return
        if value in (FOLD_ALL, OPEN_ALL):
            self.saved.collapsed.fold_all(self.grouping, [h.id for h in self._heads()], value == FOLD_ALL)
        else:
            self.ctx.settings.set(GROUPING, value)
        self.entries = self._entries()

    def picked(self):
        return [(m, k) for m in self.models() for k in m.selected if k in m.rows]

    def on_leave(self):
        self.ctx.live_open = None
        self.ctx.live_closed()             # a car's streaming stops with the page (not while logging)

    def on_enter(self):
        ctx = self.ctx
        ctx.live_opened()                  # a car only sends values when asked: ask while the page is open
        if ctx.focus_code is not None:
            self._take_code_focus()

    def show_values(self, keys):
        """These values big, before any others that are picked (the battery notice's View)."""
        model = self.ctx.j1939_live
        keys = [k for k in keys if k in model.rows]
        if keys:
            model.selected[:] = keys + [k for k in model.selected if k not in keys]
            self.big, self.saved.zoom, self.grid.focus = True, None, 0

    def _take_code_focus(self):
        """A fault code's values (``core.code_live``): picked and shown big, the code's own
        value focused; a toast says how many and how many aren't on the bus."""
        from ...core import code_live, profiles
        ctx = self.ctx
        model = ctx.j1939_live
        rel = code_live.resolve(model, ctx.focus_code, profiles.active())
        ctx.focus_code = None
        if not rel.keys:
            ctx.toast("None of this code's values are on the bus (yet)")
            return
        for k in rel.keys:
            model.select(k, True)
        self.big = True
        picked = self.picked()
        self.grid.focus = next((i for i, (m, k) in enumerate(picked) if m is model and k == rel.keys[0]),
                               len(picked) - 1)
        extra = f" ({len(rel.missing)} not on the bus)" if rel.missing else ""
        guess = ", a guess" if rel.guess else ""
        ctx.toast(f"{len(rel.keys)} value(s) for this code{guess}{extra}")

    def _take_obd_focus(self):
        ctx = self.ctx
        if not ctx.focus_pids:
            return
        if ctx.obd_offered is not None:         # don't wait for values this car doesn't have
            has = {pid for _, pid in ctx.obd_offered}
            gone = [p for p in ctx.focus_pids if p not in has]
            if gone:
                ctx.focus_pids = [p for p in ctx.focus_pids if p in has]
                ctx.toast("This car doesn't report " + ", ".join(pid_name(p) for p in gone))
        found = ctx.obd_live.find_pids(ctx.focus_pids)
        for k in found:
            ctx.obd_live.select(k, True)
        if found:
            self.big = True
            ctx.focus_pids = [p for p in ctx.focus_pids if p not in {ctx.obd_live.rows[k].sig.pid for k in found}]

    # --- input ---
    def softkeys(self):
        ctx = self.ctx
        # toggles keep their label and light up while on
        keys = [SoftKey("Grid", self.toggle_big, enabled=bool(self.picked()) or self.big, active=self.big),
                SoftKey("Picked only", self.toggle_picked, active=self.only_picked),
                SoftKey("Try anyway", ctx.try_obd_anyway, enabled=not ctx.busy)
                if ctx.protocol == profiles.OBD2 and ctx.obd_none_listed else SoftKey("Reset min/max", self.reset)]
        if ctx.protocol == profiles.OBD2:
            st = ctx.obd_streamer
            keys.append(SoftKey("Ask", ctx.toggle_obd_stream, enabled=st is not None, active=bool(st and st.running)))
        elif ctx.can_ask:
            keys.append(SoftKey("Ask", ctx.toggle_asking, active=ctx.asking))
        else:
            keys.append(SoftKey("Clear picks", self.clear_picks, enabled=bool(self.picked())))
        return keys

    def back_key(self):
        """Group in place of Back while the list shows (Back: long-press Select, or the arrow)."""
        if self.big:
            return None
        return SoftKey("Group", self.choose_grouping, enabled=bool(self.entries),
                       active=self.grouping != GROUP_NONE)

    def key5(self):
        """Watching values is when a log is wanted."""
        return log_key(self.ctx)

    def toggle_big(self):
        self.big = not self.big

    def _connect(self):
        self.ctx.auto_connect()
        parent = getattr(self, "parent", None)
        if parent is not None:
            parent.show_page_titled("Connect")

    def toggle_picked(self):
        self.only_picked = not self.only_picked

    def reset(self):
        for m in self.models():
            m.reset_minmax()

    def focused_row(self):
        """(model, key) of the value under the cursor in the list, or None."""
        i = self.view.focus
        if self.big or not 0 <= i < len(self.entries):
            return None
        e = self.entries[i]
        return e if isinstance(e, tuple) else None

    def ask_name(self, sig):
        from .keyboard import KeyboardScreen
        hint = f"{sig.ref}: saved in the profile, so Live, logs and reports use it"
        self.app.push(KeyboardScreen(self.app, f"Name for {sig.name}", lambda text: self.ctx.name_value(sig, text),
                                     hint=hint, initial="" if UNNAMED.match(sig.name) else sig.name))

    def _focused_module(self, got, row):
        """The module under the cursor a profile can name: a value's own source, or a heading's
        when the list is grouped by controller. None for a car, a meter, a plain 11-bit ID or nothing."""
        src = None
        i = self.view.focus
        e = self.entries[i] if not self.big and 0 <= i < len(self.entries) else None
        if isinstance(e, Head) and self.grouping == GROUP_SOURCE:
            keys = [k for k in e.section.keys if k in e.model.rows]
            src = e.model.rows[keys[0]].sa if keys and e.model is self.ctx.j1939_live else None
        elif row is not None and got is not None and got[0] is self.ctx.j1939_live:
            src = row.sa
        return src if src is not None and self.ctx.can_name_module(src) else None

    def ask_module_name(self, src):
        from .keyboard import KeyboardScreen
        name = source_name(src)
        self.app.push(KeyboardScreen(
            self.app, f"Name for {name}", lambda text: self.ctx.name_module(src, text),
            hint="Saved in the profile, so every screen, log and report uses it. Nothing typed: the name it had",
            initial="", allow_empty=True))

    def ask_state(self, sig):
        """A state (Lifting), then the threshold above which the value means it: a log's time is
        split by it (``core.capture_states``). Nothing typed for the state takes it away."""
        from .keyboard import KeyboardScreen

        def threshold(state):
            state = " ".join(state.split())
            if not state:
                self.ctx.state_value(sig, "", 0.0)
                return

            def check(text):
                try:
                    float(text)
                except ValueError:
                    return f"'{text}' isn't a number: type the value above which it's {state}"
                return ""
            self.app.push(KeyboardScreen(
                self.app, f"{state}: while above", lambda text: self.ctx.state_value(sig, state, float(text)),
                hint=f"The machine is {state} while {sig.name} reads above this ({sig.unit or 'its own units'})",
                check=check, initial=f"{sig.state_above:g}" if sig.state else "0"))
        self.app.push(KeyboardScreen(
            self.app, f"While {sig.name} is up, the machine is", threshold,
            hint="Lifting, Travelling, Steering ... a saved log says how long. Nothing typed: none",
            initial=sig.state, allow_empty=True))

    def ask_unit(self, sig, row):
        """Unit, then scale: two keyboards, the second showing what the value would read."""
        from .keyboard import KeyboardScreen
        self.app.push(KeyboardScreen(
            self.app, f"Unit of {sig.name}", lambda text: self.ask_scale(sig, row, text),
            hint="rpm, V, A, %, km/h ... Nothing typed: no unit. Next: the scale",
            initial=sig.unit, allow_empty=True))

    def ask_scale(self, sig, row, unit):
        from ...core import labeling
        from .keyboard import KeyboardScreen
        value = row.value if row is not None and isinstance(row.value, (int, float)) else None
        raw = None if value is None or not sig.scale else (value - sig.offset) / sig.scale

        def check(text):
            try:
                labeling.parse_scale(text)
            except ValueError as e:
                return str(e)
            return ""

        def preview(text):
            base = "raw x scale + offset: 0.125, /8, 1/8 -40"
            try:
                scale, offset = labeling.parse_scale(text)
            except ValueError:
                return base
            if raw is None:
                return f"{base}   (no value yet to try it on)"
            v = raw * scale + offset
            return f"Raw {raw:.6g} now reads {v:.{labeling.decimals_for(scale)}f} {unit}".rstrip() + f"   ({base})"

        self.app.push(KeyboardScreen(
            self.app, f"Scale of {sig.name}", lambda text: self.ctx.scale_value(sig, unit, *labeling.parse_scale(text)),
            hint=preview, check=check, initial=labeling.scale_text(sig.scale, sig.offset)))

    def clear_picks(self):
        for m in self.models():
            m.selected.clear()
        self.saved.forget()
        self.grid.unzoom()
        self.big = False

    def toggle(self, i):
        if 0 <= i < len(self.entries):
            e = self.entries[i]
            if isinstance(e, GroupRow):
                self.choose_grouping()
                return
            if isinstance(e, Head):         # a heading: fold or unfold its section
                self.saved.collapsed.toggle(self.grouping, e.id)
                self.entries = self._entries()
                return
            m, k = e
            m.select(k, k not in m.selected)

    def on_action(self, action, n=1):
        if self.big:
            if action == inp.ROTATE:
                self.grid.move(n)
            elif action in (inp.UP, inp.DOWN):
                self.grid.move2d(0, -1 if action == inp.UP else 1)
            elif action == inp.BACK and self.grid.unzoom():
                self.saved.zoom = None          # Back first puts an enlarged value back in the grid
            elif action in (inp.SELECT, inp.BACK):
                self.big = False
            else:
                return False
            return True
        if action in (inp.UP, inp.DOWN, inp.ROTATE):
            self.view.move(n if action == inp.ROTATE else (-1 if action == inp.UP else 1), len(self.entries))
        elif action == inp.SELECT:
            self.toggle(self.view.focus)
        else:
            return False
        return True

    # --- drawing ---
    def _draw_grid(self, ui, rect, items, system):
        """The picked values big: 2 x 2, up to 3 x 3, and scrolling past that."""
        t = ui.theme
        min_w, min_h = round(t.touch * 3.2), round(t.touch * 1.9)
        tiles, total = self.grid.squares(rect, len(items), min_w, min_h)
        if total > rect.h:                      # leave room for the scroll bar
            tiles, total = self.grid.squares((rect.x, rect.y, rect.w - scroll_bar_w(ui) - t.pad // 2, rect.h),
                                             len(items), min_w, min_h)
        clip = ui.surface.get_clip()
        ui.surface.set_clip(rect.clip(clip) if clip else rect)
        for i, ((m, k), r) in enumerate(zip(items, tiles)):
            if r.colliderect(rect):
                draw_value_tile(ui, r, m, m.rows[k], system, i == self.grid.focus, m.source_label(m.rows[k].sa))
                self.ctx.pack_on_screen |= k in getattr(m, "alarm", ())
                ui.hit(r.clip(rect), lambda i=i: self._tap_tile(i, items))
        ui.surface.set_clip(clip)
        if total > rect.h:
            draw_scroll_bar(ui, rect, total, self.grid.offset)
            ui.drag(rect, self.grid)

    def draw(self, ui, rect):
        self._take_obd_focus()
        self._keep()
        self.ctx.live_picks_first = self.big or self.only_picked
        system = self.ctx.units
        self.entries = self._entries()
        self.ctx.live_open = self._open_car_keys()
        if self.big:
            items = self.picked()
            if not items and self.saved.pending:    # picked before: wait for them to turn up
                ui.paragraph("Waiting for the picked values to come in. Connect to the bus (Connect page), or "
                             "press List to pick others.", rect.inflate(-ui.theme.pad * 4, -ui.theme.pad * 4),
                             "body", "dim")
                return
            if not items:
                self.big = False
            else:
                ids = [self._ident_of(m, k) for m, k in items]
                self.grid.zoom = ids.index(self.saved.zoom) if self.saved.zoom in ids else None
                self._draw_grid(ui, rect, items, system)
                return
        if not self.entries:
            ctx = self.ctx
            if self.only_picked:
                empty_state(ui, rect, "Nothing picked", "Press All, then tick values with Select.")
            elif not ctx.live:
                empty_state(ui, rect, "Not connected", "Connect to a machine, or switch on a meter (Meter).",
                            "Connect", self._connect)
            elif ctx.protocol == profiles.OBD2:
                st = ctx.obd_streamer
                if ctx.busy or (st is not None and st.running):
                    t = ui.theme
                    ui.spinner((rect.centerx, rect.centery - t.touch), t.touch * .4)
                    ui.text("Asking the car for its values…", (rect.centerx, rect.centery), "big", "text",
                            align="center")
                elif ctx.obd_none_listed:
                    empty_state(ui, rect, "The car lists no live values",
                                "Some older computers still answer the common ones (engine speed, coolant "
                                "temperature ...) when asked. Reads only.", "Try anyway", ctx.try_obd_anyway)
                else:
                    empty_state(ui, rect, "Live data stopped", "A car only sends values when asked.", "Ask",
                                ctx.toggle_obd_stream)
            else:
                empty_state(ui, rect, "Nothing decoded yet", "Values show up as the machine sends them.")
            return
        t, ctx = ui.theme, self.ctx
        unit_w, self._unit_w = getattr(self, "_unit_w", 0) or t.touch, 0       # from the last frame
        names = [e[0].rows[e[1]].sig.name for e in self.entries if isinstance(e, tuple)]
        heads = Counter(n.partition(": ")[0] for n in names if ": " in n)
        shared = {h for h, n in heads.items() if n > 1}

        def draw_row(ui, i, r, focused):
            e = self.entries[i]
            inner = r.inflate(-t.pad // 2, -t.pad // 3)
            if isinstance(e, GroupRow):
                ui.panel(inner, "panel2", t.radius)
                if focused:
                    ui.fill(inner, "focus", t.radius, max(2, t.pad // 3))
                label = dict((v, lb) for lb, v in GROUPINGS).get(self.grouping, "One list")
                hint = ui.text("Select to change" if self.grouping == GROUP_NONE else "Select: change, fold all",
                               (inner.right - t.pad, inner.centery), "small", "faint", align="right")
                ui.text(f"Group: {label}", (inner.x + t.pad, inner.centery), "body", "text",
                        max_w=hint.left - inner.x - 3 * t.pad)
                return
            if isinstance(e, Head):
                folded = self.saved.collapsed.is_folded(self.grouping, e.id)
                ui.panel(inner, "panel2", t.radius)
                if focused:
                    ui.fill(inner, "focus", t.radius, max(2, t.pad // 3))
                n = len(e.section.keys)
                what = "value" if n == 1 else "values"
                if e.model is self.ctx.meter_live and self.grouping != GROUP_SOURCE:
                    what = "probe" if n == 1 else "probes"
                count = ui.text(f"{n} {what}", (inner.right - t.pad, inner.centery), "small", "dim", align="right")
                arrow = pygame.Rect(0, 0, t.touch * .3, t.touch * .3)
                arrow.midleft = (inner.x + t.pad + t.touch * .1, inner.centery)
                draw_fold_arrow(ui, arrow, folded)
                ui.text(e.section.title, (arrow.right + t.pad, inner.centery), "body", "accent",
                        max_w=count.left - arrow.right - 3 * t.pad)
                return
            m, k = e
            row = m.rows[k]
            alarm = k in getattr(m, "alarm", ())            # too low: the whole row in red
            ctx.pack_on_screen |= alarm
            ui.panel(inner, "bad" if alarm else "panel", t.radius)
            if focused:
                ui.fill(inner, "focus", t.radius, max(2, t.pad // 3))
            box = pygame.Rect(0, 0, t.touch * .5, t.touch * .5)
            box.midleft = (inner.x + t.pad, inner.centery)
            ui.checkbox(box, k in m.selected)
            value, unit, lohi, bad = fmt_value(m, row, system)
            if unit:
                self._unit_w = max(self._unit_w, t.font("small").size(unit)[0])
            # the units in a column just wide enough for the widest, each value right beside its unit
            vx = inner.right - t.pad * 2 - unit_w
            ui.text(unit, (inner.right - t.pad, inner.centery), "small", "on_bad" if alarm else "dim", align="right")
            raw = unit == RAW
            vr = ui.text(value, (vx, inner.centery), "body" if raw else "big", "on_bad" if alarm else
                         "dim" if raw else "bad" if bad else "text", align="right", max_w=round(inner.w * .3))
            name_w = vr.left - box.right - 3 * t.pad
            title, reading = split_name(row.sig.name, shared)
            src = m.source_label(row.sa)
            if reading and src.startswith(reading):         # "Node 01: ..." under "Node 01 TRACTION ...": once
                reading = ""
            if UNNAMED.match(title):
                title += " (no name yet)"
            ui.text(title, (box.right + t.pad, inner.y + inner.h * .36), "body", "on_bad" if alarm else "text",
                    max_w=name_w)
            src = "" if self.grouping == GROUP_SOURCE else src      # the heading says it
            note = getattr(row.sig, "note", "")       # a profile's caveat, first: it's what a reader needs
            ours = getattr(row.sig, "ours", "")       # an OBDb value we added or corrected: on what evidence
            sub = "   ".join(x for x in (f"! {note}" if note else "", f"ours: {ours}" if ours else "", src, reading,
                                         lohi) if x)
            ui.text(sub, (box.right + t.pad, inner.y + inner.h * .76), "small", "on_bad" if alarm else "faint",
                    max_w=name_w)

        self.view.draw(ui, rect, len(self.entries), round(t.row * 1.15), draw_row, self.toggle)
