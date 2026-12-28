"""The launcher: one big tile per mode (CAN, Meter, Data log, System, and whatever comes next).

Press and hold a tile, then drag it, to move it: the others make room as it goes, and the order is
kept (``modes.ORDER`` in settings.json).

In the "big" layout (``modes.HOME``) CAN and Car take most of the screen and say what's going on
(``home_info``), with Meter, Data log, Other and Settings in a row under them; ``OtherScreen`` holds
the rest.
"""

from dataclasses import replace

import pygame

from ... import __version__
from .. import input as inp
from .. import modes
from ..ui import GridView, icon_other
from . import home_info
from .base import Screen, SoftKey, log_key


def tile_gap(ui) -> int:
    return max(4, round(ui.theme.touch * 3.2) // 12)


class TileDrag:
    """A tile picked up by a long press (``ui.hold``): follows the finger until it's let go."""

    def __init__(self, screen, mode_id: str, rect: pygame.Rect):
        self.screen, self.mode_id, self.rect = screen, mode_id, pygame.Rect(rect)
        self.pos = self.grab = (0, 0)

    def begin(self, pos):
        self.grab = (pos[0] - self.rect.x, pos[1] - self.rect.y)    # where on the tile the finger is
        self.pos = pos
        self.screen.drag = self

    def move(self, pos):
        self.pos = pos

    def end(self, pos):
        self.pos = pos
        self.screen.drop(self)


class HomeScreen(Screen):
    title = ""

    def __init__(self, app):
        super().__init__(app)
        self.grid = GridView()
        self.drag: TileDrag | None = None
        self._slots: list[pygame.Rect] = []
        self._main = 0                      # the "big" layout's focused tile

    def _modes(self) -> list:
        return modes.shown(self.ctx)

    @property
    def big(self) -> bool:
        return self.ctx.settings.get(modes.HOME) == "big"

    def _open(self, mode_id: str):
        if mode_id == "other":
            self.app.push(OtherScreen(self.app))
        else:
            self.app.open_mode(mode_id)

    def _order(self, ms) -> list:
        """The tiles as they're drawn: while one is carried, it sits in the slot nearest the finger."""
        d = self.drag
        if d is None or not self._slots:
            return ms
        rest = [m for m in ms if m.id != d.mode_id]
        if len(rest) == len(ms):
            return ms
        carried = next(m for m in ms if m.id == d.mode_id)
        x, y = d.pos
        to = min(range(len(self._slots)), key=lambda i: (self._slots[i].centerx - x) ** 2
                 + (self._slots[i].centery - y) ** 2)
        return rest[:to] + [carried] + rest[to:]

    def drop(self, d: TileDrag):
        order = self._order(self._modes())
        self.drag = None
        ids = [m.id for m in order]
        if ids != [m.id for m in self._modes()]:
            moved = iter(ids)               # (tiles that aren't on this screen keep their places)
            modes.save_order(self.ctx, [next(moved) if m.id in ids else m.id for m in modes.shown(self.ctx)])
        self.grid.focus = ids.index(d.mode_id) if d.mode_id in ids else self.grid.focus

    def on_leave(self):
        self.drag = None

    def softkeys(self):
        """Shortcuts to the main tiles (fixed, so a button always opens the same one), and the log.
        With four buttons the log is button 4, as on the Meter; with five, button 5."""
        return [SoftKey("CAN", lambda: self.app.open_mode("can")),
                SoftKey("Car", lambda: self.app.open_mode("car")),
                SoftKey("Meter", lambda: self.app.open_mode("meter")),
                log_key(self.ctx)]

    def softkeys5(self):
        return self.softkeys()[:3] + [SoftKey("Data log", lambda: self.app.open_mode("log")), log_key(self.ctx)]

    def on_action(self, action, n=1):
        if self.big and type(self) is HomeScreen:
            return self._big_action(action, n)
        g = self.grid
        if action == inp.ROTATE:
            g.move(n)
        elif action in (inp.LEFT, inp.RIGHT):
            g.move2d(-1 if action == inp.LEFT else 1, 0)
        elif action in (inp.UP, inp.DOWN):
            g.move2d(0, -1 if action == inp.UP else 1)
        elif action == inp.SELECT:
            ms = self._modes()
            if ms:
                self._open(ms[g.focus].id)
        else:
            return False
        return True

    # --- the "big" layout ---
    @staticmethod
    def big_slots(area, gap: int) -> list[pygame.Rect]:
        """``modes.MAIN``'s tiles on a 4 x 3 grid: two of 2 x 2, then four in a row. On a tall screen
        2 x 4: the big ones full width, one over the other, then 2 x 2."""
        area = pygame.Rect(area)
        wide = area.w >= area.h
        cols, rows = (4, 3) if wide else (2, 4)
        cells = [(0, 0, 2, 2), (2, 0, 2, 2)] + [(i, 2, 1, 1) for i in range(4)] if wide else \
            [(0, 0, 2, 1), (0, 1, 2, 1)] + [(i % 2, 2 + i // 2, 1, 1) for i in range(4)]
        w, h = (area.w - gap * (cols - 1)) / cols, (area.h - gap * (rows - 1)) / rows
        return [pygame.Rect(round(area.x + c * (w + gap)), round(area.y + r * (h + gap)),
                            round(cw * w + (cw - 1) * gap), round(ch * h + (ch - 1) * gap)) for c, r, cw, ch in cells]

    def _main_modes(self) -> list:
        """The six tiles: Other stands for the rest (their names, and a code count one of them has)."""
        rest = modes.others(self.ctx)

        def badge(ctx):
            got = [b for b in (m.badge(ctx) for m in rest if m.badge) if b is not None]
            return next((b for b in got if b[1] == "bad"), None)
        out = []
        for mode_id in modes.MAIN:
            m = modes.get(mode_id)
            if mode_id == "other":
                m = modes.Mode("other", "Other", icon_other, None, lambda ctx: ", ".join(x.title for x in rest),
                               badge=badge)
            elif mode_id == "settings" and m is not None:
                m = replace(m, title="Settings")
            out.append(m)
        return out

    def _big_action(self, action, n) -> bool:
        if action == inp.ROTATE:
            self._main = max(0, min(len(modes.MAIN) - 1, self._main + n))
        elif action in (inp.LEFT, inp.RIGHT, inp.UP, inp.DOWN):
            dx, dy = {inp.LEFT: (-1, 0), inp.RIGHT: (1, 0), inp.UP: (0, -1), inp.DOWN: (0, 1)}[action]
            if self._slots:
                at = self._slots[self._main]
                ahead = [i for i, r in enumerate(self._slots)       # wholly past this one's edge that way
                         if (dx and (r.centerx - at.centerx) * dx > 0 and r.top < at.bottom and at.top < r.bottom)
                         or (dy and (r.centery - at.centery) * dy > 0 and r.left < at.right and at.left < r.right)]
                if ahead:
                    self._main = min(ahead, key=lambda i: (abs(self._slots[i].centerx - at.centerx)
                                                           + abs(self._slots[i].centery - at.centery), i))
        elif action == inp.SELECT:
            self._open(modes.MAIN[self._main])
        else:
            return False
        return True

    def _draw_big(self, ui, area):
        self._slots = self.big_slots(area, tile_gap(ui))
        for i, (m, r) in enumerate(zip(self._main_modes(), self._slots)):
            if m is None:
                continue
            if m.id in ("can", "car"):
                self._info_tile(ui, m, r, i == self._main)
            else:
                self._tile(ui, m, r, i == self._main)

    def _info_tile(self, ui, m, r, focused):
        """CAN or Car, big: icon, title and status across the top, then rows of what's known."""
        t = ui.theme
        status, rows, badge = home_info.info(self.ctx, m.id)
        ui.card(r, "panel_hi" if focused else "panel", t.radius * 2)
        if focused:
            ui.fill(r, "focus", t.radius * 2, max(3, t.pad // 2))
        pad = round(t.pad * 1.6)
        size = round(min(r.h * .3, t.touch * 1.1))
        box = pygame.Rect(r.x + pad, r.y + pad, size, size)
        ui.fill(box, "accent" if focused else "accent_dim", t.radius * 2)
        m.icon(ui, box.inflate(-size * .4, -size * .4), ui.color("on_accent" if focused else "accent"))
        x = box.right + pad
        room = r.right - pad - x - (round(t.touch * .9) if badge is not None else 0)
        ui.text(m.title, (x, box.y + size * .3), "big", "text", max_w=room)
        ui.text(status, (x, box.y + size * .78), "small", "dim", max_w=room)
        top = box.bottom + round(pad * .6)
        body = t.font("body").get_linesize()
        avail = r.bottom - pad // 2 - top
        line = max(round(body * 1.2), min(round(body * 2.3), avail // max(1, len(rows))))    # they fill the tile
        fits = max(0, avail // line)
        roomy = line >= t.font("big").get_linesize() * 1.25
        for i, (label, value, color) in enumerate(rows[:fits]):
            cy = top + line * i + line // 2
            if i:
                y = cy - line // 2
                pygame.draw.line(ui.surface, ui.color("line"), (r.x + pad, y), (r.right - pad, y))
            inner = r.w - 2 * pad
            # the value first (it's what's read), then the label in what's left of the line
            v = ui.text(value, (r.right - pad, cy), "big" if roomy else "body", color, align="right",
                        max_w=round(inner * .66))
            ui.text(label, (r.x + pad, cy), "body" if roomy else "small", "dim", max_w=v.left - r.x - 2 * pad)
        if badge is not None:
            self._badge(ui, r, *badge)
        ui.hit(r, lambda: self._open(m.id))

    def _tiles(self, area, count: int, ui) -> list[pygame.Rect]:
        return self.grid.layout(area, count, round(ui.theme.touch * 3.2), round(ui.theme.touch * 2.4))

    def draw(self, ui, rect):
        t = ui.theme
        ms = self._modes()
        foot = round(t.touch * .5)
        area = pygame.Rect(rect.x, rect.y + t.pad, rect.w, rect.h - foot - t.pad)
        if self.big and type(self) is HomeScreen:
            self._draw_big(ui, area)
            ui.text(f"CANopener {__version__}", (rect.right, rect.bottom - foot // 2), "small", "faint", align="right")
            return
        tiles = self._tiles(area, len(ms), ui)
        self._slots = tiles
        ms = self._order(ms)
        carried = None
        for i, (m, r) in enumerate(zip(ms, tiles)):
            if self.drag is not None and m.id == self.drag.mode_id:
                ui.fill(r, "line", t.radius * 2, 2)         # where it will land
                carried = m
                continue
            self._tile(ui, m, r, i == self.grid.focus and self.drag is None)
            ui.hold(r, TileDrag(self, m.id, r))
        if carried is not None:                             # the carried tile: over the others, on the finger
            d = self.drag
            r = pygame.Rect(d.pos[0] - d.grab[0], d.pos[1] - d.grab[1], *d.rect.size)
            self._tile(ui, carried, r, True, carried=True)
            ui.fill(r, "accent", t.radius * 2, max(3, t.pad // 2))      # lifted: drawn ringed
        if self.drag is not None:
            ui.text("Let go to put it here", (rect.x, rect.bottom - foot // 2), "small", "accent")
        ui.text(f"CANopener {__version__}", (rect.right, rect.bottom - foot // 2), "small", "faint", align="right")

    def _tile(self, ui, m, r, focused, carried=False):
        t = ui.theme
        if t.style["tile"] == "chip":
            self._chip_tile(ui, m, r, focused, carried)
        else:
            self._disc_tile(ui, m, r, focused, carried)
        b = m.badge(self.ctx) if m.badge else None
        if b is not None:
            self._badge(ui, r, *b)

    def _badge(self, ui, r, text: str, level: str):
        """A count (codes found) in the tile's top right corner; "" is a tick (none)."""
        t = ui.theme
        rad = round(t.touch * .32)
        c = (r.right - t.pad - rad, r.y + t.pad + rad)
        w = max(rad * 2, ui.theme.font("body").size(text)[0] + t.pad * 2) if text else rad * 2
        box = pygame.Rect(0, 0, w, rad * 2)
        box.center = (r.right - t.pad - w // 2, c[1])
        ui.fill(box, level, rad)
        fg = ui.color("on_bad") if level == "bad" else ui.color("black")
        if text:
            ui.text(text, box.center, "body", fg, align="center")
        else:
            pts = [(box.x + box.w * .3, box.y + box.h * .52), (box.x + box.w * .45, box.y + box.h * .68),
                   (box.x + box.w * .72, box.y + box.h * .34)]
            pygame.draw.lines(ui.surface, fg, False, pts, max(2, rad // 4))

    def _disc_tile(self, ui, m, r, focused, carried=False):
        """A tile with its icon on a disc in the middle, the title and status under it."""
        t = ui.theme
        ui.card(r, "panel_hi" if focused else "panel", t.radius * 2)
        if focused:
            ui.fill(r, "focus", t.radius * 2, max(3, t.pad // 2))
        size = round(min(r.h * .3, r.w * .3))
        block = size * 1.5 + t.touch * 1.2              # icon (on its disc), title and status, centred
        ir = pygame.Rect(0, 0, size, size)
        ir.midtop = (r.centerx, r.centery - block / 2 + size * .25)
        badge = ir.inflate(size * .5, size * .5)        # a soft disc behind the icon
        pygame.draw.circle(ui.surface, ui.color("accent_dim" if focused else "panel2"), badge.center,
                           badge.w // 2)
        m.icon(ui, ir, ui.color("text"))
        below = ir.bottom + size * .25                  # under the icon's disc
        ui.text(m.title, (r.centerx, below + t.touch * .45), "big", "text", align="center", max_w=r.w - t.pad)
        status = m.status(self.ctx) if m.status else ""
        if status:
            ui.text(status, (r.centerx, below + t.touch * .95), "small", "dim", align="center",
                    max_w=r.w - 2 * t.pad)
        if not carried:
            ui.hit(r, lambda m=m: self._open(m.id))

    def _chip_tile(self, ui, m, r, focused, carried=False):
        """A tile with its icon on a rounded square at the top left, the title and status under it."""
        t = ui.theme
        ui.card(r, "panel_hi" if focused else "panel", t.radius * 2)
        if focused:
            ui.fill(r, "focus", t.radius * 2, max(3, t.pad // 2))
        pad = round(t.pad * 1.6)
        size = round(min(r.h * .34, r.w * .34, t.touch * 1.6))
        box = pygame.Rect(r.x + pad, r.y + pad, size, size)
        ui.fill(box, "accent" if focused else "accent_dim", t.radius * 2)
        icon = box.inflate(-size * .4, -size * .4)
        m.icon(ui, icon, ui.color("on_accent" if focused else "accent"))
        status = m.status(self.ctx) if m.status else ""
        small, big = t.font("small").get_linesize(), t.font("big").get_linesize()
        y = r.bottom - pad - (small if status else 0) - big
        ui.text(m.title, (r.x + pad, y), "big", "text", valign="top", max_w=r.w - 2 * pad)
        if status:
            ui.text(status, (r.x + pad, y + big), "small", "dim", valign="top", max_w=r.w - 2 * pad)
        if not carried:
            ui.hit(r, lambda m=m: self._open(m.id))


class OtherScreen(HomeScreen):
    """Other, in the "big" layout: the tiles without a place on Home, on the same 4 x 3 grid the equal
    tiles use, however few there are. Back from one of them comes back here."""

    title = "Other"

    def _modes(self) -> list:
        return modes.others(self.ctx)

    def _open(self, mode_id: str):
        m = modes.get(mode_id)
        if m is not None:
            self.app.push(m.factory(self.app))

    def _tiles(self, area, count: int, ui) -> list[pygame.Rect]:
        g = self.grid
        g.cols, g.count, g.focus = (4 if area.w >= area.h else 2), count, max(0, min(g.focus, count - 1))
        gap = tile_gap(ui)
        rows = max(12 // g.cols, -(-count // g.cols))           # (more than twelve: lower tiles)
        w, h = (area.w - gap * (g.cols - 1)) / g.cols, (area.h - gap * (rows - 1)) / rows
        return [pygame.Rect(round(area.x + i % g.cols * (w + gap)), round(area.y + i // g.cols * (h + gap)),
                            round(w), round(h)) for i in range(count)]
