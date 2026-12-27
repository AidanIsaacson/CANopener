"""An on-screen keyboard, for the few things that have to be typed (a Wi-Fi password, a value's name). Tap the keys,
or move with the d-pad / encoder and press Select. ``done(text)`` gets what was typed."""

import pygame

from .. import input as inp
from .base import Screen, SoftKey

LETTERS = ["1234567890", "qwertyuiop", "asdfghjkl-", "zxcvbnm_.@"]
SIGNS = ["1234567890", "!@#$%^&*()", "-_=+[]{}\\|", ";:'\",.<>/?`~"]


class KeyboardScreen(Screen):
    def __init__(self, app, title: str, done, secret: bool = False, hint="", check=None, initial: str = "",
                 allow_empty: bool = False):
        super().__init__(app)
        self.title, self.done = title, done
        self.allow_empty = allow_empty               # Done with nothing typed (a unit: none)
        self.hint = hint                            # text, or text -> text (said again as it changes)
        self.check = check or (lambda text: "")     # text -> '' or why it can't be right yet
        self.secret, self.shown = secret, not secret
        self.text = initial                         # (a name to change: Erase takes it back a letter at a time)
        self.upper = self.signs = False
        self.row, self.col = 1, 0

    def rows(self) -> list[list[str]]:
        rows = [list(r) for r in (SIGNS if self.signs else LETTERS)]
        if self.upper and not self.signs:
            rows = [[c.upper() for c in r] for r in rows]
        return rows + [["Space"]]

    def press(self, key: str):
        self.text += " " if key == "Space" else key

    def erase(self):
        self.text = self.text[:-1]

    def _flag(self, name: str):
        setattr(self, name, not getattr(self, name))

    def finish(self):
        why = self.check(self.text)
        if why:
            self.ctx.toast(why)
            return
        self.app.pop(self)
        self.done(self.text)

    def softkeys(self):
        return [SoftKey("Done", self.finish, enabled=bool(self.text) or self.allow_empty),
                SoftKey("Erase", self.erase, enabled=bool(self.text)),
                SoftKey("abc" if self.signs else "#+=", lambda: self._flag("signs"), active=self.signs),
                SoftKey("Shift", lambda: self._flag("upper"), active=self.upper, enabled=not self.signs)]

    def on_action(self, action, n=1):
        rows = self.rows()
        self.row = min(self.row, len(rows) - 1)
        if action in (inp.UP, inp.DOWN):
            self.row = (self.row + (1 if action == inp.DOWN else -1)) % len(rows)
        elif action in (inp.LEFT, inp.RIGHT, inp.ROTATE):
            step = n if action == inp.ROTATE else 1 if action == inp.RIGHT else -1
            flat = [(r, c) for r, keys in enumerate(rows) for c in range(len(keys))]
            at = flat.index((self.row, min(self.col, len(rows[self.row]) - 1)))
            self.row, self.col = flat[(at + step) % len(flat)]
        elif action == inp.SELECT:
            keys = rows[self.row]
            self.press(keys[min(self.col, len(keys) - 1)])
        else:
            return False
        return True

    def draw(self, ui, rect):
        t = ui.theme
        field = pygame.Rect(rect.x + t.pad, rect.y + t.pad, rect.w - 2 * t.pad, round(t.touch * 1.1))
        ui.panel(field, "panel2", t.radius)
        right = field.right - t.pad
        if self.secret:
            r = ui.text("Hide" if self.shown else "Show", (right, field.centery), "body", "accent", align="right")
            right = r.left - t.pad
            ui.hit(pygame.Rect(r.left - t.pad, field.y, field.right - r.left + t.pad, field.h),
                   lambda: self._flag("shown"))
        shown = self.text if self.shown else "•" * max(0, len(self.text) - 1) + self.text[-1:]
        room = right - field.x - t.pad * 2
        while shown and t.font("big").size(shown + "|")[0] > room:
            shown = shown[1:]                       # the end is where the typing is
        ui.text(shown + "|", (field.x + t.pad, field.centery), "big", "text")
        y = field.bottom + t.pad
        hint = self.hint(self.text) if callable(self.hint) else self.hint    # (a callable: a live preview)
        if hint:
            ui.text(hint if callable(self.hint) else f"{hint}   {len(self.text)} typed" if self.text else hint,
                    (rect.x + t.pad * 2, y + t.pad), "small", "dim", max_w=rect.w - 4 * t.pad)
            y += t.font("small").get_linesize() + t.pad
        rows = self.rows()
        gap = max(3, t.pad // 2)
        h = (rect.bottom - t.pad - y - gap * (len(rows) - 1)) // len(rows)
        for i, keys in enumerate(rows):
            w = (rect.w - 2 * t.pad - gap * (len(keys) - 1)) / len(keys)
            for j, key in enumerate(keys):
                r = pygame.Rect(round(rect.x + t.pad + j * (w + gap)), y + i * (h + gap), round(w), h)
                ui.panel(r, "panel", t.radius)
                if i == self.row and j == min(self.col, len(keys) - 1):
                    ui.fill(r, "focus", t.radius, max(2, t.pad // 3))
                ui.text(key, r.center, "big" if len(key) == 1 else "body", "text", align="center")
                ui.hit(r, lambda i=i, j=j, key=key: self._tap(i, j, key))

    def _tap(self, i, j, key):
        self.row, self.col = i, j
        self.press(key)
