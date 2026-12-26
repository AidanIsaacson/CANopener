"""Screens, soft keys, row lists and dialogs: the pieces every page is built from.

A ``Screen`` draws into the content area and handles actions (``device/input.py``). The app
draws the chrome around it: the soft-key labels along the hardware buttons' edge, and the status
strip (back / home, title, connection lamps, REC, clock) on the other.
"""

from dataclasses import dataclass

import pygame

from .. import input as inp
from ..ui import UI, ListView


@dataclass
class SoftKey:
    label: str
    fn: object = None
    enabled: bool = True
    active: bool = False        # drawn highlighted (a mode that's on)


def log_key(ctx) -> SoftKey:
    """Start / stop the data log: the same button on every page that has it (button 5 with five
    soft keys, else button 4 on Home, the Meter and Connect)."""
    return SoftKey("Stop log" if ctx.recording else "Start log", ctx.toggle_log, active=ctx.recording)


class Screen:
    title = ""
    modal = False               # dialogs: drawn over the screen underneath

    def __init__(self, app):
        self.app = app
        self.ctx = app.ctx

    def softkeys(self) -> list:
        return []

    def softkeys5(self) -> list:
        """The keys when the fifth button is a soft key too (System > Controls > Button 5 does: Soft
        key 5, with Back on a button of its own): the usual four, then ``key5()``. A screen whose
        keys read better in another order with five overrides this."""
        keys = list(self.softkeys() or [])
        if len(keys) >= 5:
            return keys[:5]
        return (keys + [None] * 4)[:4] + [self.key5()]

    def key5(self):
        """The fifth button's job on this screen (None: the app puts Home there)."""
        return None

    def back_key(self):
        """A key of this page's own in place of **Back** when button 5 is Back (the usual setup),
        or None to keep Back there. Back is still a long press of Select and the status strip's
        arrow. Only for a page whose screen space is better spent on one more key."""
        return None

    def on_action(self, action: str, n: int = 1) -> bool:
        return False

    def draw(self, ui: UI, rect: pygame.Rect):
        pass

    def on_enter(self):
        pass

    def on_leave(self):
        pass


# ----------------------------------------------------------------------------
# Buttons laid out freely (cards, tiles): the encoder steps through them
# ----------------------------------------------------------------------------
class Targets:
    """For a page drawn as cards and tiles rather than a list: each frame the page ``add``s its
    buttons in reading order; rotating the encoder (or up / down) moves the focus through them and
    Select presses the focused one. Taps go through ``ui.hit`` as usual."""

    def __init__(self):
        self.focus = 0
        self.items: list = []           # (rect, fn) from the last frame drawn
        self._next: list = []

    def begin(self):
        self._next = []

    def add(self, rect, fn) -> bool:
        """Register a button; True when it's the focused one (draw its ring)."""
        self._next.append((pygame.Rect(rect), fn))
        return len(self._next) - 1 == self.focus

    def end(self, ui: UI):
        self.items = self._next
        if self.items and self.focus >= len(self.items):
            self.focus = len(self.items) - 1
        if 0 <= self.focus < len(self.items):
            ui.focus_ring(self.items[self.focus][0])

    def on_action(self, action: str, n: int = 1) -> bool:
        if action in (inp.UP, inp.DOWN, inp.ROTATE):
            if self.items:
                delta = n if action == inp.ROTATE else (-1 if action == inp.UP else 1)
                self.focus = max(0, min(len(self.items) - 1, self.focus + delta))
            return True
        if action == inp.SELECT and 0 <= self.focus < len(self.items):
            fn = self.items[self.focus][1]
            if fn is not None:
                fn()
            return True
        return False


def progress_card(ui: UI, rect, ctx, title: str = "") -> pygame.Rect:
    """What the running job is doing: a spinner, its step, how long it's taken and (when it can
    say) a bar against how long it usually takes. Returns the card's rect."""
    import time
    t = ui.theme
    rect = pygame.Rect(rect)
    ui.card(rect, "panel")
    rad = min(rect.h * .28, t.touch * .45)
    ui.spinner((rect.x + t.pad * 2 + rad, rect.centery - (t.pad if ctx.busy_expect else 0)), rad)
    x = rect.x + t.pad * 4 + rad * 2
    label = title or (ctx.busy or "Working")
    step = ctx.progress
    lh = t.font("big").get_linesize()
    y = rect.centery - (lh * .5 if step else 0) - (t.pad if ctx.busy_expect else 0)
    ui.text(label + "…", (x, y), "big", "text", max_w=rect.right - x - t.pad * 6)
    elapsed = max(0.0, time.time() - ctx.busy_since) if ctx.busy_since else 0.0
    ui.text(f"{elapsed:.0f} s", (rect.right - t.pad * 2, y), "body", "dim", align="right")
    if step:
        ui.text(step, (x, y + lh * .9), "body", "dim", max_w=rect.right - x - t.pad * 2)
    if ctx.busy_expect:
        frac = min(0.95, elapsed / ctx.busy_expect)
        ui.bar(pygame.Rect(x, rect.bottom - t.pad * 2.2, rect.right - x - t.pad * 2, max(4, t.pad // 2)), frac)
    return rect


def empty_state(ui: UI, rect, title: str, text: str = "", button: str = "", fn=None, icon=None,
                level: str = "dim", targets: "Targets | None" = None):
    """A page with nothing to show yet: a short title, a line on why, and the one thing to do."""
    t = ui.theme
    rect = pygame.Rect(rect)
    lines = ui.wrap(text, "body", min(rect.w - 4 * t.pad, t.touch * 12)) if text else []
    lh = t.font("body").get_linesize()
    block = t.touch * (1.2 if icon else 0) + t.font("big").get_linesize() + lh * len(lines) + \
        (t.touch * 1.5 if button else 0)
    y = rect.centery - block / 2
    if icon is not None:
        size = round(t.touch * .9)
        ir = pygame.Rect(0, 0, size, size)
        ir.midtop = (rect.centerx, round(y))
        icon(ui, ir, ui.color(level))
        y += t.touch * 1.2
    ui.text(title, (rect.centerx, y + t.font("big").get_linesize() / 2), "big", "text", align="center",
            max_w=rect.w - 2 * t.pad)
    y += t.font("big").get_linesize()
    for line in lines:
        ui.text(line, (rect.centerx, y + lh / 2), "body", "dim", align="center")
        y += lh
    if button:
        w = min(rect.w - 4 * t.pad, max(t.touch * 4, ui.theme.font("big").size(button)[0] + t.touch))
        b = pygame.Rect(0, 0, w, round(t.touch * 1.1))
        b.midtop = (rect.centerx, round(y + t.touch * .35))
        ui.button(b, button, fn, active=True, font="big")
        if targets is not None:
            targets.add(b, fn)


# ----------------------------------------------------------------------------
# Row lists (settings, connection setup, anything that's "label: value")
# ----------------------------------------------------------------------------
@dataclass
class Row:
    label: str
    value: object = ""          # text, or a function returning it
    select: object = None       # Select / tap
    adjust: object = None       # adjust(+1 / -1): left / right on the d-pad
    kind: str = "row"           # row / header / info (not selectable) / action (a button-like row) /
    #                             menu (opens a page: drawn with a chevron)
    check: object = None        # function -> bool: draw a checkbox
    level: object = None        # function -> lamp level: draw a status dot
    hint: str = ""              # small second line

    def value_text(self) -> str:
        v = self.value() if callable(self.value) else self.value
        return "" if v is None else str(v)

    @property
    def selectable(self) -> bool:
        return self.kind in ("row", "action", "menu") and (self.select is not None or self.adjust is not None)


class RowList:
    def __init__(self, rows_fn):
        self.rows_fn = rows_fn
        self.view = ListView()
        self.rows: list[Row] = []

    def refresh(self) -> list[Row]:
        self.rows = self.rows_fn()
        return self.rows

    def focused(self) -> Row | None:
        if 0 <= self.view.focus < len(self.rows):
            return self.rows[self.view.focus]
        return None

    def on_action(self, action: str, n: int = 1) -> bool:
        rows = self.refresh()
        sel = lambda i: rows[i].selectable  # noqa: E731
        if action in (inp.UP, inp.DOWN, inp.ROTATE):
            delta = n if action == inp.ROTATE else (-1 if action == inp.UP else 1)
            self.view.move(delta, len(rows), sel)
            return True
        row = self.focused()
        if row is None or not row.selectable:
            return False
        if action == inp.SELECT and row.select is not None:
            row.select()
            return True
        if action in (inp.LEFT, inp.RIGHT) and row.adjust is not None:
            row.adjust(-1 if action == inp.LEFT else 1)
            return True
        return False

    def draw(self, ui: UI, rect):
        rows = self.refresh()
        t = ui.theme

        def draw_row(ui: UI, i, r, focused):
            row = rows[i]
            if row.kind == "header":
                lr = ui.text(row.label.upper(), (r.x + t.pad, r.bottom - t.pad), "small", "accent", valign="center")
                if lr.right + t.pad < r.right - t.pad:          # a hairline running on from the heading
                    pygame.draw.line(ui.surface, ui.color("line"), (lr.right + t.pad, lr.centery),
                                     (r.right - t.pad * 2, lr.centery), 1)
                return
            inner = r.inflate(-t.pad // 2, -t.pad // 3)
            lit = focused and row.selectable
            if row.kind != "info":
                ui.panel(inner, "panel2" if row.kind == "action" or lit else "panel", t.radius)
            if lit:
                ui.fill(inner, "focus", t.radius, max(2, t.pad // 3))
                ui.fill(pygame.Rect(inner.x, inner.y, max(4, t.pad // 2), inner.h), "focus", t.radius)
            x = inner.x + t.pad
            if row.check is not None:
                box = pygame.Rect(0, 0, t.touch * .5, t.touch * .5)
                box.midleft = (x, inner.centery)
                ui.checkbox(box, bool(row.check()))
                x = box.right + t.pad
            if row.level is not None:
                lvl = row.level()
                pygame.draw.circle(ui.surface, ui.color(lvl if lvl in ("ok", "wait", "bad", "sim", "idle") else "off"),
                                   (x + t.pad // 2, inner.centery), t.pad // 1.5)
                x += t.pad * 2
            value = row.value_text()
            right = inner.right
            if row.kind == "menu":                      # a chevron: this opens a page
                c = ui.color("dim")
                h = inner.h * .16
                cx = right - t.pad - h * .5
                pygame.draw.lines(ui.surface, c, False, [(cx - h * .5, inner.centery - h), (cx + h * .5, inner.centery),
                                                         (cx - h * .5, inner.centery + h)], max(2, t.pad // 4))
                right = cx - h - t.pad
            vw = ui.theme.font("body").size(value)[0] if value else 0
            vw = min(vw, inner.w // 2)
            label_w = right - x - vw - 3 * t.pad
            if row.hint:
                ui.text(row.label, (x, inner.y + inner.h * .34), "body", "text", max_w=label_w)
                ui.text(row.hint, (x, inner.y + inner.h * .74), "small", "dim", max_w=inner.right - x - t.pad)
            else:
                ui.text(row.label, (x, inner.centery), "body", "text" if row.kind != "info" else "dim",
                        max_w=label_w)
            if value:
                color = "dim" if row.kind == "menu" else (
                    "accent" if row.adjust is not None or row.select is not None else "text")
                ui.text(value, (right - t.pad, inner.centery if not row.hint else inner.y + inner.h * .34),
                        "body", color, align="right", max_w=inner.w // 2)

        def tap(i):
            row = rows[i]
            if row.select is not None:
                row.select()
            elif row.adjust is not None:
                row.adjust(1)

        self.view.draw(ui, rect, len(rows), t.row, draw_row, tap, lambda i: rows[i].selectable)


def cycle(options: list, current, delta: int):
    """The option ``delta`` steps from ``current`` (wrapping) in a list of (label, value)."""
    values = [v for _, v in options]
    i = values.index(current) if current in values else 0
    return values[(i + delta) % len(values)]


def label_of(options: list, value, default: str = "") -> str:
    return next((lb for lb, v in options if v == value), default or str(value))


# ----------------------------------------------------------------------------
# Dialogs
# ----------------------------------------------------------------------------
class Dialog(Screen):
    modal = True

    def panel(self, ui: UI, rect, w_frac=0.86, h_frac=0.86, need_h: int | None = None) -> pygame.Rect:
        """The dialog's card, centred. ``need_h``: the height its content needs, so a short one
        isn't a big empty box (never taller than ``h_frac`` of the screen)."""
        shade = pygame.Surface(rect.size, pygame.SRCALPHA)
        shade.fill((0, 0, 0, 170))
        ui.surface.blit(shade, rect.topleft)
        ui.hit(rect, lambda: None)                  # swallow taps outside the panel
        h = rect.h * h_frac
        if need_h is not None:
            h = max(min(h, need_h), ui.theme.touch * 3)
        p = pygame.Rect(0, 0, rect.w * w_frac, h)
        p.center = rect.center
        ui.card(p, "panel", ui.theme.radius * 2)
        ui.fill(p, "line", ui.theme.radius * 2, 1)
        return p


class ConfirmDialog(Dialog):
    """'Are you sure?' with No as the default (encoder push on arrival = No)."""

    def __init__(self, app, title: str, text: str, yes_label: str, on_yes, danger: bool = True, on_no=None):
        super().__init__(app)
        self.title, self.text, self.yes_label, self.on_yes, self.danger = title, text, yes_label, on_yes, danger
        self.on_no = on_no      # told about a No too (someone is waiting for the answer)
        self.focus = 0          # 0 = No, 1 = Yes

    def _answer(self, yes: bool):
        self.app.pop(self)
        if yes:
            self.on_yes()
        elif self.on_no is not None:
            self.on_no()

    def softkeys(self):
        return [SoftKey("No", lambda: self._answer(False)), None, None,
                SoftKey(self.yes_label, lambda: self._answer(True))]

    def on_action(self, action, n=1):
        if action in (inp.ROTATE, inp.LEFT, inp.RIGHT, inp.UP, inp.DOWN):
            self.focus = 1 - self.focus if action != inp.ROTATE or n % 2 else self.focus
            return True
        if action == inp.SELECT:
            self._answer(self.focus == 1)
            return True
        if action == inp.BACK:
            self._answer(False)
            return True
        return False

    def draw(self, ui, rect):
        t = ui.theme
        long = len(self.text) > 200             # a full warning (clearing codes): use the whole screen
        if long:
            p = self.panel(ui, rect, 0.94, 0.96)
        else:
            lines = len(ui.wrap(self.text, "body", rect.w * 0.8 - 4 * t.pad))
            need = t.touch * 2.6 + lines * t.font("body").get_linesize() + t.pad * 2
            p = self.panel(ui, rect, 0.8, 0.8, round(need))
        ui.text(self.title, (p.x + t.pad * 2, p.y + t.pad * 2), "big", "text", valign="top", max_w=p.w - 4 * t.pad)
        body = pygame.Rect(p.x + t.pad * 2, p.y + t.touch * 1.1, p.w - 4 * t.pad, p.h - t.touch * 2.6)
        font = "body"
        if len(ui.wrap(self.text, font, body.w)) * t.font(font).get_linesize() > body.h:
            font = "small"                      # never cut a warning short: smaller text instead
        ui.paragraph(self.text, body, font, "text")
        bw = (p.w - 5 * t.pad) // 2
        no = pygame.Rect(p.x + t.pad * 2, p.bottom - t.touch - t.pad * 2, bw, t.touch)
        yes = pygame.Rect(no.right + t.pad, no.y, bw, t.touch)
        ui.button(no, "No", lambda: self._answer(False), focused=self.focus == 0)
        ui.button(yes, self.yes_label, lambda: self._answer(True), focused=self.focus == 1,
                  color="bad" if self.danger else "accent")


class ChoiceDialog(Dialog):
    """Pick one of a list of (label, value). Back cancels."""

    def __init__(self, app, title: str, options: list, current, on_pick):
        super().__init__(app)
        self.title, self.options, self.on_pick = title, options, on_pick
        self.view = ListView()
        values = [v for _, v in options]
        self.view.focus = values.index(current) if current in values else 0
        self.current = current

    def _pick(self, i: int):
        self.app.pop(self)
        self.on_pick(self.options[i][1])

    def softkeys(self):
        return [SoftKey("Cancel", lambda: self.app.pop(self))]

    def on_action(self, action, n=1):
        if action in (inp.UP, inp.DOWN, inp.ROTATE):
            self.view.move(n if action == inp.ROTATE else (-1 if action == inp.UP else 1), len(self.options))
            return True
        if action == inp.SELECT and self.options:
            self._pick(self.view.focus)
            return True
        if action == inp.BACK:
            self.app.pop(self)
            return True
        return False

    def draw(self, ui, rect):
        t = ui.theme
        p = self.panel(ui, rect, 0.7, 0.92, t.touch + len(self.options) * t.row + t.pad * 2)
        ui.text(self.title, (p.x + t.pad * 2, p.y + t.touch * .5), "big", "text", max_w=p.w - 4 * t.pad)
        area = pygame.Rect(p.x + t.pad, p.y + t.touch, p.w - 2 * t.pad, p.h - t.touch - t.pad)

        def draw_row(ui, i, r, focused):
            label, value = self.options[i]
            inner = r.inflate(-t.pad // 2, -t.pad // 3)
            ui.panel(inner, "accent_dim" if value == self.current else "panel2", t.radius)
            if value == self.current:
                ui.fill(pygame.Rect(inner.x, inner.y, max(4, t.pad // 2), inner.h), "accent", t.radius)
            if focused:
                ui.fill(inner, "focus", t.radius, max(2, t.pad // 3))
            ui.text(label, (inner.x + t.pad, inner.centery), "body", "text", max_w=inner.w - 2 * t.pad)

        self.view.draw(ui, area, len(self.options), t.row, draw_row, self._pick)


def _line_color(line) -> tuple[str, str]:
    """An InfoDialog line: plain text, or (text, a theme colour role such as "bad" or "ok")."""
    return (line[0], line[1]) if isinstance(line, tuple) else (line, "text")


KEEP_LINES = 6      # an InfoDialog(keep=True) result in Messages: this many of its lines, then a count


class InfoDialog(Dialog):
    """Text to read (a fault code's details, about, an error), with optional extra soft keys and a
    small button in the top corner (``corner``: (label or a function returning it, fn)). A line can
    be (text, colour role) to stand out: a failure in "bad", a pass in "ok"."""

    def __init__(self, app, title: str, lines: list[str], keys: list | None = None, corner=None, keep: bool = False):
        super().__init__(app)
        self.title, self.lines, self.keys, self.corner = title, lines, keys or [], corner
        if keep:                            # a result (what each module answered): Messages keeps it
            texts = [text for text, _ in map(_line_color, lines) if text]
            more = f" ... ({len(texts) - KEEP_LINES} more lines)" if len(texts) > KEEP_LINES else ""
            app.ctx.note(f"{title}: " + "; ".join(texts[:KEEP_LINES]) + more)
        self.view = ListView()

    def softkeys(self):
        return [SoftKey("Close", lambda: self.app.pop(self))] + list(self.keys)

    def on_action(self, action, n=1):
        if action in (inp.UP, inp.DOWN, inp.ROTATE):
            self.view.move(n if action == inp.ROTATE else (-1 if action == inp.UP else 1))
            return True
        if action in (inp.BACK, inp.SELECT):
            self.app.pop(self)
            return True
        return False

    def draw(self, ui, rect):
        t = ui.theme
        lh = t.font("body").get_linesize() + 2
        p_w = round(rect.w * 0.92)                  # (the panel's width, as panel() makes it)
        wrapped = [(w, color) for text, color in map(_line_color, self.lines)
                   for w in (ui.wrap(text, "body", p_w - 5 * t.pad) or [""])]
        p = self.panel(ui, rect, 0.92, 0.94, t.touch + len(wrapped) * lh + t.pad * 2)
        title_w = p.w - 4 * t.pad
        if self.corner is not None:
            label, fn = self.corner
            label = label() if callable(label) else label
            b = pygame.Rect(0, 0, min(p.w * .45, t.font("small").size(label)[0] + 3 * t.pad), t.touch * .8)
            b.topright = (p.right - t.pad, p.y + t.pad)
            ui.button(b, label, fn, font="small")
            title_w = b.x - p.x - 3 * t.pad
        ui.text(self.title, (p.x + t.pad * 2, p.y + t.touch * .5), "big", "text", max_w=title_w)
        area = pygame.Rect(p.x + t.pad * 2, p.y + t.touch, p.w - 4 * t.pad, p.h - t.touch - t.pad)

        def draw_row(ui, i, r, focused):
            ui.text(wrapped[i][0], (r.x, r.centery), "body", wrapped[i][1])

        self.view.draw(ui, area, len(wrapped), lh, draw_row)


def show_messages(app):
    """What the unit has said lately (toasts, jobs started and done, failures), newest first: a
    toast clears in a few seconds, so this is where to read one again."""
    import time as _time
    msgs = list(app.ctx.messages)[::-1]
    lines = [f"{_time.strftime('%H:%M:%S', _time.localtime(t))}  {text}" for t, text in msgs]
    app.push(InfoDialog(app, f"Messages ({len(msgs)})" if msgs else "Messages",
                        lines or ["Nothing yet: messages that pop up at the bottom of the screen are kept here."]))


def choose(app, title: str, options: list, current, on_pick):
    app.push(ChoiceDialog(app, title, options, current, on_pick))


def confirm(app, title: str, text: str, yes_label: str, on_yes, danger: bool = True):
    app.push(ConfirmDialog(app, title, text, yes_label, on_yes, danger))
