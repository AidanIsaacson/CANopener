"""The handheld's full-screen instrument UI (Pygame): ``canopener-device``.

    canopener-device --sim                    # try it on a desktop: simulated machine + meter
    canopener-device --size 1280x720          # the 7" Touch Display 2 in landscape
    canopener-device --fullscreen --rotate 90 # on the Pi: a portrait panel used landscape

The layout is fixed, like an instrument: soft-key labels on the edge with the hardware buttons
(top by default), a status strip on the opposite edge, one screen in between. Screens stack:
Back pops, Home goes to the launcher. See docs/DEVICE.md.
"""

import argparse
import os
import subprocess
import sys
import threading
import time
import traceback

import pygame

from .. import __version__, plugins
from ..core import battery as batt
from ..core import pack_voltage, sound, system, themes
from ..core.settings import Settings
from . import input as inp
from . import modes, ui
from .context import DeviceContext
from .screens.base import Screen, SoftKey, show_messages
from .ui import UI, Theme

TAP_SLOP_MM = 2.5           # a finger moving less than this is a tap, more is a drag
HOLD_S = 0.5                # a finger held still this long picks up what's under it (ui.hold)
PACK_OK = "Yeah, ok"        # the low-battery notice's own word for "I've seen it"
PACK_KEYS_AFTER = 0.8       # seconds the notice is up before the hardware buttons above it are its own
MIN_WINDOW = 320            # pixels: the smallest a window may be dragged to, either way


class MixerSpeaker:
    """Tones through Pygame's mixer, for ``DeviceContext.speaker``: they start within a few
    milliseconds, so a tap's chirp lands with the tap (a player command takes ~100 ms to start).
    The audio device is opened on the first sound; without one, core.sound's player command."""

    def __init__(self):
        self.ok: bool | None = None
        self._sounds: dict = {}

    def _open(self):
        try:
            pygame.mixer.init(frequency=sound.RATE, size=-16, channels=1, buffer=512, allowedchanges=0)
            self.ok = pygame.mixer.get_init() is not None
        except (pygame.error, TypeError):
            self.ok = False

    def __call__(self, tone: str, volume: float) -> bool:
        if self.ok is None:
            self._open()
        if not self.ok:
            return sound.play_speaker(tone, volume)
        try:
            snd = self._sounds.get(tone)
            if snd is None:
                snd = self._sounds[tone] = pygame.mixer.Sound(buffer=sound.wav_bytes(sound.TONES[tone]))
            snd.set_volume(min(1.0, sound.amplitude(volume) / 0.8))
            snd.play()
        except pygame.error:
            return False
        return True


BUTTON_SETTINGS = ("device.button_map", "device.button_tuning", "device.button_levels", "device.stacks_off")


class DeviceApp:
    def __init__(self, ctx: DeviceContext, size: tuple[int, int] = (800, 480), *, rotate: int | None = None,
                 fullscreen: bool = False, encoder: bool = True):
        self.ctx = ctx
        s = ctx.settings
        self.rotate = (s.get("device.rotate") if rotate is None else rotate) % 360
        if self.rotate not in (0, 90, 180, 270):
            self.rotate = 0
        self.fullscreen = fullscreen
        if fullscreen:
            self.screen = pygame.display.set_mode((0, 0), pygame.FULLSCREEN)
            pygame.mouse.set_visible(False)
        else:                               # a window (trying it on a laptop): resizable, maximizable
            self.screen = pygame.display.set_mode(self._physical(size), pygame.RESIZABLE)
        self._fit()
        self.keymap = inp.KeyMap(s.get("device.keys"), s.get("device.button5"))
        self.press = inp.PressTracker(float(s.get("device.long_press_s") or 0.7))
        self.encoder = None
        if encoder and s.get("device.encoder") not in ("none", "", None) and sys.platform.startswith("linux"):
            self.encoder = inp.EvdevReader(s.get("device.encoder"))
        self.buttons = None                 # the button ADC's stacks and battery (Installed options)
        self._buttons_tried = -1e9
        self._buttons_lost = False
        self._flooding: set = set()
        self.clock = pygame.time.Clock()
        self.running = True
        self.switch_to: str | None = None   # another front-end to start once this one has closed
        self.restart = False                # System > Software > Check for updates: start the new version on closing
        self._pack_up: float | None = None  # since when the low-battery notice is up
        self._pressed = None                # the tap area under the finger, drawn lit while it's down
        self._chirped = False               # one touch chirp per frame (a tap can also be a soft key)
        self._touch = None              # (start pos, tap fn, scroller, moved, last pos)
        self._hold = None               # [when the finger went down, hold target, dragging]
        self.now = time.monotonic       # the clock for long presses (tests turn it forward)
        if not modes.modes():
            modes.register_builtin()
        for p in plugins.loaded():
            hook = p.hook("register_device")
            if hook:
                try:
                    hook(modes.DeviceApi(self))
                except Exception as e:      # a broken plugin must not stop the instrument
                    ctx.toast(f"Plugin {p.name}: {e}")
        from .screens.home import HomeScreen
        self.stack: list[Screen] = [HomeScreen(self)]
        s.on_change(self._setting_changed)
        ctx.remote_app = self               # remote help: a screenshot, and questions asked on this screen
        ctx.remote_show_ask = self._remote_ask

    def _remote_ask(self, text: str, on_yes, on_no):
        from .screens.base import ConfirmDialog
        self.ctx.cue("codes")
        self.push(ConfirmDialog(self, "Remote helper asks", f"Allow this? The remote helper wants to {text}.",
                                "Allow", on_yes, on_no=on_no))

    def _setting_changed(self, key, value):
        if key in ("device.keys", "device.button5"):
            self.keymap = inp.KeyMap(self.ctx.settings.get("device.keys"), self.ctx.settings.get("device.button5"))
        elif key in BUTTON_SETTINGS:            # Control mapping changed a stack: read them again with it
            if self.buttons is not None:
                self.buttons.stop()
            self.buttons, self._buttons_tried = None, -1e9
        elif key in ("device.diagonal_in", "device.theme", "device.accent"):
            self._fit()
        elif key == "device.window" and not self.fullscreen:     # System > Display > Window size: apply now
            try:
                size = _size(str(value))
            except ValueError:
                return
            if size != self.size:
                self.resize_window(*self._physical(size))
        elif key == "device.long_press_s":
            self.press.long_press = float(value or 0.7)

    # ------------------------------------------------------------------
    # the display
    # ------------------------------------------------------------------
    def _physical(self, size: tuple[int, int]) -> tuple[int, int]:
        """UI size -> window size (swapped when the picture is rotated sideways)."""
        return (size[1], size[0]) if self.rotate in (90, 270) else tuple(size)

    def _fit(self):
        """(Re)build the drawing surfaces and sizes for the current window."""
        pw, ph = self.screen.get_size()
        self.size = (ph, pw) if self.rotate in (90, 270) else (pw, ph)
        self.canvas = pygame.Surface(self.size) if self.rotate else self.screen
        s = self.ctx.settings
        look = themes.load(s.get("device.theme"), s.get("device.accent") or "")
        if look.problems and look.problems != getattr(self, "_theme_problems", None):
            self.ctx.toast(look.problems[0])        # once, not on every resize
        self._theme_problems = look.problems
        self.theme = Theme(self.size, float(s.get("device.diagonal_in") or 7.0), look)
        self.ui = UI(self.canvas, self.theme)
        self.content = pygame.Rect(0, 0, *self.size)

    def resize_window(self, w: int, h: int):
        """The window was resized or maximized (or a size picked in System): fill it. The layout
        is proportional, so the same screen just gets bigger, like a bigger panel."""
        if self.fullscreen:
            return
        w, h = max(MIN_WINDOW, w), max(MIN_WINDOW, h)
        surf = pygame.display.get_surface()
        if surf is None or surf.get_size() != (w, h):
            surf = pygame.display.set_mode((w, h), pygame.RESIZABLE)
        self.screen = surf
        self._fit()

    def run_external(self, argv: list[str]) -> tuple[bool, str]:
        """Hand the screen and the sound to another full-screen program, wait for it to finish,
        then take them back. Returns (it ran and ended normally, what went wrong)."""
        if pygame.mixer.get_init():                 # MixerSpeaker opens it again on the next tone
            pygame.mixer.quit()
        speaker = getattr(self.ctx, "speaker", None)
        if isinstance(speaker, MixerSpeaker):
            speaker.ok, speaker._sounds = None, {}
        size = self.screen.get_size()
        caption = pygame.display.get_caption()[0]
        pygame.display.quit()                       # with no desktop, only one program can hold the screen
        try:
            r = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                               text=True, errors="replace")
            ok, msg = r.returncode == 0, (r.stderr or "").strip()[-400:] or f"exit status {r.returncode}"
        except OSError as e:
            ok, msg = False, str(e)
        finally:
            pygame.display.init()
            pygame.display.set_caption(caption)
            if self.fullscreen:
                self.screen = pygame.display.set_mode((0, 0), pygame.FULLSCREEN)
                pygame.mouse.set_visible(False)
            else:
                self.screen = pygame.display.set_mode(size, pygame.RESIZABLE)
            self._fit()
            self._touch = self._pressed = self._hold = None
            if self.encoder is not None:
                self.encoder.read()                 # turns made in the other program aren't ours
        return ok, "" if ok else msg

    def window_size(self) -> str:
        return f"{self.size[0]}x{self.size[1]}"

    def show_saving(self):
        """One frame saying a log is being saved (closing, switching, powering off)."""
        self.ctx.toast("Saving the log...")
        self.draw()
        pygame.display.flip()

    # ------------------------------------------------------------------
    # screens
    # ------------------------------------------------------------------
    @property
    def top(self) -> Screen:
        return self.stack[-1]

    def push(self, screen: Screen):
        if not screen.modal:
            self.top.on_leave()
        self.stack.append(screen)
        screen.on_enter()

    def pop(self, screen: Screen | None = None):
        if len(self.stack) <= 1 or (screen is not None and self.top is not screen):
            return
        old = self.stack.pop()
        old.on_leave()
        if not old.modal:
            self.top.on_enter()

    def home(self):
        while len(self.stack) > 1:
            self.pop()

    def open_mode(self, mode_id: str):
        m = modes.get(mode_id)
        if m is None:
            return
        self.home()
        self.push(m.factory(self))

    def breadcrumb(self) -> str:
        """The status strip's text: where you are; on Home, the app and its version."""
        if getattr(self.top, "drag", None) is not None:
            return "Let go to put it here"          # (a tile being carried)
        titles = [s.title for s in self.stack[1:] if s.title and not s.modal]
        return " › ".join(titles) if titles else f"CANopener {__version__}"

    # ------------------------------------------------------------------
    # input
    # ------------------------------------------------------------------
    def back_on_button5(self) -> bool:
        """Is button 5 a Back key right now (five buttons, set to Back)? A page's ``back_key()`` can
        take its place."""
        return int(self.ctx.settings.get("device.buttons") or 5) >= 5 and self.keymap.button5 == inp.BACK

    def _back_key(self):
        """The top page's key in place of Back on button 5, or None."""
        if not self.back_on_button5() or self.top.modal:
            return None
        return self.top.back_key()

    def _button5_down(self) -> bool:
        """Button 5 went down: True when a page's own key (``back_key``) took it instead of Back."""
        key = self._back_key()
        if key is None:
            return False
        if key.enabled and key.fn is not None:
            key.fn()
        return True

    def softkey_slots(self) -> list:
        """What each hardware button does right now: SoftKey or None, one per button."""
        n = 5 if int(self.ctx.settings.get("device.buttons") or 5) >= 5 else 4
        five_soft = n == 5 and self.keymap.button5 == inp.SOFT[4]
        keys = list((self.top.softkeys5() if five_soft else self.top.softkeys()) or [])
        slots = (keys + [None] * 5)[: (5 if five_soft else 4)]
        if five_soft and slots[4] is None and not self.top.modal and len(self.stack) > 1:
            slots[4] = SoftKey("Home", self.home)           # nothing of the page's own: a way home
        if n == 5 and not five_soft:
            b5 = self.keymap.button5
            if b5 == inp.BACK:
                slots.append(self._back_key()
                             or SoftKey("Back", lambda: self.action(inp.BACK), enabled=len(self.stack) > 1))
            elif b5 == inp.LOG:
                slots.append(SoftKey("Stop log" if self.ctx.recording else "Log", self.ctx.toggle_log,
                                     active=self.ctx.recording))
            elif b5 == inp.TAG:
                slots.append(SoftKey("Timestamp", self.ctx.tag))
            elif b5 == inp.HOLD:
                slots.append(SoftKey("Hold", lambda: self.action(inp.HOLD), active=self.ctx.held))
        return self._pack_keys(slots)

    def chirp(self):
        """Touch / button feedback (System > Sound > Chirp on taps), at most once a frame."""
        if not self._chirped:
            self._chirped = True
            self.ctx.cue("touch")

    def action(self, action: str, n: int = 1):
        if action == inp.QUIT:
            self.running = False
        elif action == inp.HOME:
            self.home()
        elif action == inp.LOG:
            self.ctx.toggle_log()
        elif action == inp.TAG:
            self.ctx.tag()
        elif action == inp.HOLD:
            hold = getattr(self.top, "toggle_hold", None)      # a page with its own Hold (the Meter)
            if hold is not None:
                hold()
            else:
                self.ctx.toggle_hold()
        elif action in inp.SOFT:
            slots = self.softkey_slots()
            i = inp.SOFT.index(action)
            key = slots[i] if i < len(slots) else None
            if key is not None and key.enabled and key.fn is not None:
                key.fn()
        elif not self.top.on_action(action, n) and action == inp.BACK:
            self.pop()

    def to_logical(self, pos) -> tuple[int, int]:
        """A point on the physical screen -> the same point in the (rotated) UI."""
        x, y = pos
        pw, ph = self.screen.get_size()
        if self.rotate == 90:
            return y, pw - 1 - x
        if self.rotate == 180:
            return pw - 1 - x, ph - 1 - y
        if self.rotate == 270:
            return ph - 1 - y, x
        return x, y

    def handle_event(self, ev):
        if ev.type == pygame.QUIT:
            self.running = False
        elif ev.type == pygame.VIDEORESIZE:
            self.resize_window(ev.w, ev.h)
        elif ev.type == pygame.KEYDOWN:
            if ev.key == pygame.K_q and ev.mod & pygame.KMOD_CTRL:
                self.running = False
                return
            if self._testing("key", pygame.key.name(ev.key), True):
                return
            if self.keymap.keys.get(pygame.key.name(ev.key).lower()) == inp.BUTTON5 and self._button5_down():
                self.chirp()
                return
            a = self.keymap.action(pygame.key.name(ev.key))
            if a in (inp.ROTATE_CW, inp.ROTATE_CCW):
                self.action(inp.ROTATE, 1 if a == inp.ROTATE_CW else -1)
            elif a is not None:
                self.chirp()
                a = self.press.down(a)
                if a is not None:
                    self.action(a)
        elif ev.type == pygame.KEYUP:
            if self._testing("key", pygame.key.name(ev.key), False):
                return
            a = self.keymap.action(pygame.key.name(ev.key))
            if a is not None:
                a = self.press.up(a)
                if a is not None:
                    self.action(a)
        elif ev.type == pygame.MOUSEWHEEL:
            self.action(inp.ROTATE, -ev.y)
        elif ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
            pos = self.to_logical(ev.pos)
            rect, fn = self.ui.hit_rect_at(pos)
            self._touch = [pos, fn, self.ui.drag_at(pos), False, pos]
            target = self.ui.hold_at(pos)
            self._hold = [self.now(), target, False] if target is not None else None
            self._pressed = rect if fn is not None and rect.w * rect.h < self.size[0] * self.size[1] / 3 else None
            if fn is not None:
                self.chirp()
        elif ev.type == pygame.MOUSEMOTION and self._touch is not None:
            pos = self.to_logical(ev.pos)
            if self._hold is not None and self._hold[2]:        # carrying something
                self._touch[4] = pos
                self._hold[1].move(pos)
                return
            start, _, scroller, moved, last = self._touch
            if not moved and abs(pos[1] - start[1]) + abs(pos[0] - start[0]) > TAP_SLOP_MM * self.theme.px_per_mm:
                self._touch[3] = moved = True
                self._pressed = self._hold = None           # moved before the long press: a scroll
            if moved and scroller is not None:
                scroller.scroll_by(last[1] - pos[1])
            self._touch[4] = pos
        elif ev.type == pygame.MOUSEBUTTONUP and ev.button == 1 and self._touch is not None:
            _, fn, _, moved, _ = self._touch
            hold = self._hold
            self._touch = self._pressed = self._hold = None
            if hold is not None and hold[2]:
                hold[1].end(self.to_logical(ev.pos))
            elif not moved and fn is not None:
                fn()

    def check_hold(self):
        """A finger that has stayed still on a hold area long enough picks it up."""
        h = self._hold
        if h is None or h[2] or self._touch is None or self.now() - h[0] < HOLD_S:
            return
        h[2] = True
        self._pressed = None
        self.ctx.cue("touch")
        h[1].begin(self._touch[4])

    def _testing(self, kind: str, *what) -> bool:
        """The Control mapping page in test mode takes the hardware's input for itself (to show
        it) instead of it doing anything: True when it did. Touch always works."""
        page = next((scr for scr in reversed(self.stack) if not scr.modal), None)    # a dialog over it too
        if page is None or not getattr(page, "testing", False):
            return False
        top = page
        top.capture(kind, *what)
        return True

    def poll_hardware(self):
        if self.encoder is not None:
            steps = self.encoder.read()
            if steps and self.ctx.settings.get("device.encoder_reverse"):
                steps = -steps
            if steps and not self._testing("encoder", steps):
                self.action(inp.ROTATE, steps)
        self._poll_buttons()
        a = self.press.poll()
        if a is not None:
            self.action(a)

    def button(self, kind: str, a: str):
        """A button press or release that didn't come as a key (the button ADC's stacks): the same
        path as a key, so holding the encoder's push is still Back."""
        if a == inp.BUTTON5:
            if kind == "down" and self._button5_down():
                self.chirp()
                return
            a = self.keymap.button5
        if kind == "down":
            self.chirp()
            a = self.press.down(a)
        else:
            a = self.press.up(a)
        if a is not None:
            self.action(a)

    def _poll_buttons(self):
        """The button ADC, when it's installed: found again every few seconds until it's up, and
        said on screen when it stops answering (every hardware button is on it)."""
        if not self.ctx.hardware.available("button_adc"):
            if self.buttons is not None:
                self.buttons.stop()
                self.buttons = None
            return
        if self.buttons is None:
            if time.monotonic() - self._buttons_tried < 5.0:
                return
            self._buttons_tried = time.monotonic()
            s = self.ctx.settings
            self.buttons = inp.button_adc(s.get("device.button_levels"),
                                          stacks=inp.stack_actions(s.get("device.button_map")),
                                          tuning=s.get("device.button_tuning"), muted=s.get("device.stacks_off") or ())
            if self.buttons is None:
                if not self._buttons_lost:
                    self._buttons_lost = True
                    self.ctx.toast("Buttons: the button ADC (0x49) isn't there. Touch still works; "
                                   "System > Installed options says what to check.")
                return
            if self._buttons_lost:
                self.ctx.toast("Buttons working again")
            self._buttons_lost = False
        events = self.buttons.poll()
        if not self._testing("stacks", events):             # the page reads the stacks itself
            for kind, a in events:
                self.button(kind, a)
        flooding = set(self.buttons.flooding)
        for ch in sorted(flooding - self._flooding):
            self.ctx.toast(f"A{ch} ({inp.STACK_NAMES.get(ch, '')}) is sending presses on its own: ignored "
                           "until it settles. Not wired yet?")
        for ch in sorted(self._flooding - flooding):
            self.ctx.toast(f"Buttons: A{ch} has settled: its buttons work again")
        self._flooding = flooding
        if self.buttons.lost != self._buttons_lost:
            self._buttons_lost = self.buttons.lost
            self.ctx.toast("Buttons: the button ADC stopped answering. Touch still works; check its wiring."
                           if self._buttons_lost else "Buttons working again")
        if self.buttons.read_battery is not None:
            bat, self.buttons.battery = self.buttons.battery, None
            if bat is not None and self.ctx.battery_reading(bat) == batt.EMPTY:
                self.battery_power_off()

    def battery_power_off(self):
        """The pack is flat: save a log, close the bus, power off (System > Power > Power off without
        the question: nobody may be there to answer, and the pack is what's at stake)."""
        if self.ctx.unsaved:
            self.show_saving()
        self.ctx.shutdown()
        try:
            subprocess.Popen(system.POWER_OFF, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        except OSError as e:
            self.ctx.toast(f"Power off failed: {e}")

    # ------------------------------------------------------------------
    # drawing
    # ------------------------------------------------------------------
    def layout(self) -> tuple[pygame.Rect, pygame.Rect, pygame.Rect]:
        w, h = self.size
        bar = self.theme.touch
        status = self.theme.touch
        if self.ctx.settings.get("device.softkeys_edge") == "bottom":
            keys = pygame.Rect(0, h - bar, w, bar)
            stat = pygame.Rect(0, 0, w, status)
            content = pygame.Rect(0, status, w, h - bar - status)
        else:
            keys = pygame.Rect(0, 0, w, bar)
            stat = pygame.Rect(0, h - status, w, status)
            content = pygame.Rect(0, bar, w, h - bar - status)
        return keys, stat, content

    def draw(self):
        u = self.ui
        u.begin(self.canvas)
        self.canvas.fill(u.color("bg"))
        keys, stat, content = self.layout()
        self.content = content
        # the screens: everything from the top-most full screen up, so a dialog shows over its page
        base = max(i for i, s in enumerate(self.stack) if not s.modal)
        inner = content.inflate(-self.theme.pad * 2, -self.theme.pad)
        self.ctx.pack_on_screen = False
        for s in self.stack[base:]:
            self.canvas.set_clip(content)
            s.draw(u, inner if not s.modal else content)
        self.canvas.set_clip(None)
        self._draw_softkeys(u, keys)
        self._draw_status(u, stat)
        self._draw_toast(u, content)
        self._draw_pack_alarm(u, content)
        if self._pressed is not None:           # the finger's on it: show it took the tap
            u.glow(self._pressed)
        if self.rotate:
            self.screen.blit(pygame.transform.rotate(self.canvas, -self.rotate), (0, 0))

    def _draw_softkeys(self, u: UI, rect):
        t = self.theme
        u.fill(rect, "bar")
        self._hairline(u, rect)
        slots = self.softkey_slots()
        n = len(slots)
        gap = t.pad
        w = (rect.w - gap * (n + 1)) // n
        for i, key in enumerate(slots):
            r = pygame.Rect(rect.x + gap + i * (w + gap), rect.y + t.pad // 2, w, rect.h - t.pad)
            if key is None:
                if t.style["border"]:               # an empty slot: just its outline
                    u.fill(r, "line", t.radius, 1)
                else:
                    u.fill(r, "panel_hi", t.radius)
                continue
            u.button(r, key.label, (lambda a=inp.SOFT[i]: self.action(a)) if key.fn else None,
                     enabled=key.enabled, active=key.active)

    def _draw_status(self, u: UI, rect):
        t, ctx = self.theme, self.ctx
        u.fill(rect, "bar")
        self._hairline(u, rect)
        x = rect.x + t.pad // 2
        bw = round(t.touch * 1.05)
        for icon, fn, on in ((ui.icon_back, lambda: self.action(inp.BACK), len(self.stack) > 1),
                             (ui.icon_home, self.home, len(self.stack) > 1)):
            r = pygame.Rect(x, rect.y + t.pad // 2, bw, rect.h - t.pad)
            u.button(r, "", fn, enabled=on, icon=icon)
            x = r.right + t.pad // 2
        right = rect.right - t.pad
        right = u.text(time.strftime("%H:%M"), (right, rect.centery), "body", "dim", align="right").left - t.pad
        b = ctx.battery
        if b is not None and b.shown:   # the pack, from the button ADC: dim while fine, coloured when it isn't
            role = {"ok": "dim", "wait": "warn", "bad": "bad"}.get(b.level, "dim")
            right = u.text(b.text, (right, rect.centery), "body", role, align="right").left - t.pad
        if ctx.recording:
            c = ctx.capture
            label = f"REC {int(c.elapsed()) // 60:02d}:{int(c.elapsed()) % 60:02d}"
            r = u.text(label, (right, rect.centery), "body", "rec", align="right")
            pygame.draw.circle(u.surface, u.color("rec"), (r.left - t.pad, rect.centery), t.pad * .7)
            right = r.left - t.pad * 2.5
        if ctx.held:
            r = u.text("HOLD", (right, rect.centery), "body", "warn", align="right")
            u.hit(r, ctx.toggle_hold)
            right = r.left - t.pad * 2
        two = ctx.second is not None
        pw = min(round(t.touch * 4.4), (right - x) // (3 if two else 2))
        srcs = ctx.hub.sources()
        if srcs and ctx.hub.channels():     # every channel switched off: nothing to say "Meter" about
            worst = _worst([s.status.level for s in srcs])
            r = pygame.Rect(right - round(t.touch * 2), rect.y + t.pad, round(t.touch * 2), rect.h - 2 * t.pad)
            u.pill(r, worst, "Meter")
            u.hit(r, lambda: self.open_mode("meter"))
            right = r.left - t.pad
        r = pygame.Rect(right - pw, rect.y + t.pad, pw, rect.h - 2 * t.pad)
        if two:                     # the second bus's lamp, to the right of the main one
            u.pill(r, ctx.bus2.level, ctx.bus2.text.replace("Bus:", ctx.second_port.label + ":"))
            u.hit(r, lambda: self.open_mode("can"))
            right = r.left - t.pad
            r = pygame.Rect(right - pw, rect.y + t.pad, pw, rect.h - 2 * t.pad)
        self._chain_pill(u, r, ctx.port_label() if two else "")
        u.hit(r, lambda: self.open_mode("can"))
        right = r.left - t.pad
        if ctx.session is not None and ctx.session.listen_only and not ctx.session.offline:
            lr = u.text("LISTEN", (right, rect.centery), "small", "warn", align="right")
            right = lr.left - t.pad
        title = f"{ctx.busy}…" if ctx.busy else self.breadcrumb()
        u.text(title, (x + t.pad, rect.centery), "body", "accent" if ctx.busy else "text", max_w=right - x - t.pad)

    def _chain_pill(self, u: UI, r, port: str = ""):
        """The connection at a glance: three lamps (adapter, bus, machine), a few words, and two
        lights that blink as frames come in (RX) and go out (TX)."""
        t, ctx = self.theme, self.ctx
        u.fill(r, "panel2", r.h // 2)
        links = ctx.chain()
        rad = max(3, r.h // 7)
        x = r.x + r.h // 2
        for _name, level, _words in links:
            u.dot((x, r.centery), rad, level, halo=False)
            x += rad * 3
        connected = ctx.connection is not None
        lights = round(t.touch * .55) if connected else 0
        words = (port + ": " if port else "") + chain_words(ctx)
        u.text(words, (x + rad, r.centery), "small", "text", max_w=r.right - x - rad * 2 - lights)
        if connected:
            now = time.time()
            s = ctx.session
            for i, (lit, color) in enumerate(((now - s.last_tx_t < .15, "accent"), (now - s.last_rx_t < .15, "ok"))):
                c = (r.right - r.h // 2 - i * rad * 3, r.centery)
                if lit:
                    pygame.draw.circle(u.surface, u.color(color), c, rad)
                else:
                    pygame.draw.circle(u.surface, u.color("faint"), c, rad, 1)

    def _hairline(self, u: UI, rect):
        """A thin line where a bar meets the page, so the chrome reads as its own layer."""
        y = rect.bottom - 1 if rect.y == 0 else rect.y
        pygame.draw.line(u.surface, u.color("line"), (rect.x, y), (rect.right, y), 1)

    def pack_notice(self) -> tuple[str, int] | None:
        """(headline, the battery's volts) while the low-battery notice is up, else None: dismissed, or Live is
        showing the value itself."""
        ctx = self.ctx
        setting = ctx.settings.get(pack_voltage.SETTING)
        head, _why = ctx.pack.notice(setting)
        return (head, ctx.pack.nominal(setting)) if head and not ctx.pack_on_screen else None

    def _pack_keys(self, slots: list) -> list:
        """The notice's buttons on the soft keys above it, for a unit without touch. Not at once: a press on its way
        was meant for the key that was there. A dialog keeps its own keys (its question comes first)."""
        if self.pack_notice() is None:
            self._pack_up = None
            return slots
        self._pack_up = self._pack_up or time.monotonic()
        if self.top.modal or time.monotonic() - self._pack_up < PACK_KEYS_AFTER:
            return slots
        return [*slots[:2], SoftKey("View", self.pack_view), SoftKey(PACK_OK, self.ctx.pack.dismiss), *slots[4:]]

    def pack_view(self):
        from .screens.live import LivePage
        keys = self.ctx.pack.keys()
        self.ctx.pack.dismiss()
        self.open_mode("can")
        self.top.show_page(LivePage)
        self.top.page.show_values(keys)

    def _draw_pack_alarm(self, u: UI, content):
        """The truck's battery is too low: in the corner of any page, until it's read or over."""
        got, t = self.pack_notice(), self.theme
        if got is None:
            return
        head, n = got
        limit = pack_voltage.LIMITS[n]
        lines = [(head, "big"), (f"{n} V truck: under {limit:.0f} V is too low, even working hard", "small")]
        w = max(t.font(f).size(x)[0] for x, f in lines) + t.pad * 3
        heights = [t.font(f).get_linesize() for _x, f in lines]
        r = pygame.Rect(0, 0, min(content.w - 2 * t.pad, w), sum(heights) + t.touch + t.pad * 3)
        r.topright = (content.right - t.pad, content.y + t.pad)
        u.card(r, "bad", t.radius)
        u.hit(r, lambda: None)                      # a tap beside the buttons does nothing to the page under it
        y = r.y + t.pad
        for (x, f), h in zip(lines, heights):
            u.text(x, (r.x + t.pad * 3 // 2, y + h // 2), f, "on_bad", max_w=r.w - 3 * t.pad)
            y += h
        half = (r.w - 3 * t.pad) // 2
        for i, (label, fn) in enumerate((("View", self.pack_view), (PACK_OK, self.ctx.pack.dismiss))):
            u.button(pygame.Rect(r.x + t.pad + i * (half + t.pad), y + t.pad, half, t.touch), label, fn)

    def _draw_toast(self, u: UI, content):
        msg = self.ctx.current_toast()
        if not msg:
            return
        t = self.theme
        lines = u.wrap(msg, "body", content.w * .8)[:3]
        lh = t.font("body").get_linesize()
        w = max(t.font("body").size(line)[0] for line in lines) + t.pad * 5
        r = pygame.Rect(0, 0, min(content.w * .86, w), lh * len(lines) + t.pad * 2)
        r.midbottom = (content.centerx, content.bottom - t.pad)
        u.card(r, "panel2", t.radius)
        u.fill(pygame.Rect(r.x, r.y, max(4, t.pad // 2), r.h), "accent", t.radius)   # accent stripe
        u.hit(r, lambda: show_messages(self))       # a tap: read it (and the ones before) again
        for i, line in enumerate(lines):
            u.text(line, (r.centerx, r.y + t.pad + lh * i + lh // 2), "body", "text", align="center")

    # ------------------------------------------------------------------
    def step(self, events=None):
        """One frame: input, state, drawing. ``events`` for tests (default: Pygame's queue)."""
        self._chirped = False
        for ev in (pygame.event.get() if events is None else events):
            self.handle_event(ev)
        self.poll_hardware()
        self.check_hold()
        self.ctx.tick()
        self.tell_suggestion()
        self.draw()
        pygame.display.flip()

    def tell_suggestion(self):
        """What Auto-Connect found to offer (``ctx.suggestion``) waits on CAN > Connect, no pop-up;
        from anywhere else, a toast says where it is (once)."""
        sug = self.ctx.suggestion
        if sug is None:
            self._told = None
            return
        if getattr(self, "_told", None) is sug:
            return
        self._told = sug
        page = getattr(self.top, "page", None)
        if type(page).__name__ != "ConnectPage":
            self.ctx.toast(f"Connected: {sug.summary()}. CAN > Connect to use it")

    def run(self):
        fps = int(self.ctx.settings.get("device.fps") or 30)
        while self.running:
            self.step()
            self.clock.tick(fps)

    def screenshot(self, path: str):
        pygame.image.save(self.screen, path)


MACHINE = {"j1939": "J1939", "canopen": "CANopen", "j1939+canopen": "J1939 + CANopen", "obd2": "OBD-II"}


def chain_words(ctx) -> str:
    """The status strip's few words about the connection."""
    if ctx.finding:
        return "Listening…"
    if ctx.connection is None:
        if ctx.busy and ("Connect" in ctx.busy or "Asking" in ctx.busy):
            return "Connecting…"
        if ctx.adapter.level == "bad":
            return ctx.adapter.text if ctx.settings.get("can.source") != "socketcan" else "No adapter"
        return "Not connected"
    b = ctx.bus.level
    if b == "bad":
        return "Bus errors"
    if b == "wait":
        return "No answer" if ctx.protocol == "obd2" else "No traffic"
    if ctx.identifying:
        return "Identifying…"
    what = MACHINE.get(ctx.identity.protocol or ctx.protocol, "Connected")
    return what + (f" · {ctx.bitrate // 1000}k" if ctx.bitrate else "")


def _worst(levels: list[str]) -> str:
    for lvl in ("bad", "wait", "idle", "ok", "sim"):
        if lvl in levels:
            return lvl
    return "off"


def _size(text: str) -> tuple[int, int]:
    w, _, h = text.lower().partition("x")
    return int(w), int(h)


def _team_check(ctx):
    """Team access (core.team), in the background at every start: a computer whose access was
    withdrawn loses the team plugin without being asked (updates: canopener-cli team check)."""
    from ..core import team
    if not team.enrolled():
        return

    def work():
        try:
            st = team.check()          # installs only a first copy; updates wait for a yes
        except Exception:           # noqa: BLE001 - never stop the app over it
            return
        if st.changed:
            ctx.toast(st.message)
    threading.Thread(target=work, name="team-check", daemon=True).start()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="canopener-device", description="CANopener handheld UI (Pygame)")
    ap.add_argument("--sim", action="store_true", help="connect to the simulated machine and switch on the "
                    "simulated meter (try it without hardware)")
    ap.add_argument("--obd-sim", action="store_true", help="connect to the simulated OBD-II car")
    ap.add_argument("--size", type=_size, help="window size, e.g. 1280x720 (default: the saved one, 800x480)")
    ap.add_argument("--fullscreen", action="store_true", help="fill the display, no mouse pointer (on the Pi)")
    ap.add_argument("--rotate", type=int, choices=(0, 90, 180, 270), help="rotate the picture and touch "
                    "(default: the saved setting)")
    ap.add_argument("--diagonal", type=float, help="screen diagonal in inches (sizes the touch targets)")
    ap.add_argument("--screenshot", metavar="PNG", help="draw a few frames, save a screenshot and exit")
    ap.add_argument("--version", action="version", version=f"canopener-device {__version__}")
    a = ap.parse_args(argv)

    settings = Settings()
    if a.diagonal:
        settings.set("device.diagonal_in", a.diagonal)
    if a.sim:
        settings.set("meters.sim", True)
    if a.screenshot:
        os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
    try:
        size = a.size or _size(settings.get("device.window") or "800x480")
    except ValueError:
        size = (800, 480)
    pygame.display.init()           # not pygame.init(): the mixer opens on the first sound (MixerSpeaker)
    pygame.font.init()
    pygame.display.set_caption(f"CANopener {__version__}")
    ctx = DeviceContext(settings)
    if not a.screenshot:
        ctx.speaker = MixerSpeaker()
    try:
        app = DeviceApp(ctx, size, rotate=a.rotate, fullscreen=a.fullscreen, encoder=not a.screenshot)
    except Exception:                       # no usable display (video driver, permissions, ...)
        traceback.print_exc()
        ctx.shutdown()
        pygame.quit()
        return _fall_back(settings)
    if a.sim or a.obd_sim:
        ctx.connect("obd-sim" if a.obd_sim else "sim")
    elif settings.get("can.connect_on_start"):
        ctx.connect()
    if ctx.pending_captures():
        ctx.toast("An unsaved log was found: open Data log to save it")
    if not a.screenshot:
        ctx.start_uploads()
        _team_check(ctx)
    try:
        if a.screenshot:
            for _ in range(10):
                app.step()
                time.sleep(0.05)
            app.screenshot(a.screenshot)
        else:
            app.run()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            if ctx.unsaved:
                app.show_saving()
            if not app.fullscreen and not a.screenshot:
                settings.set("device.window", app.window_size())    # opens this size next time
        except pygame.error:
            pass
        ctx.shutdown()
        pygame.quit()
    if app.restart:                         # System > Software > Check for updates: the new version
        from .. import frontends
        from ..core import updates
        if updates.under_systemd():         # the Pi's service starts us again on this exit code
            return updates.RESTART_EXIT_CODE
        return frontends.switch(frontends.DEVICE, fullscreen=app.fullscreen)
    if app.switch_to:                       # System > Software > Desktop app instead
        from .. import frontends
        return frontends.switch(app.switch_to, fullscreen=app.fullscreen)
    return 0


def _fall_back(settings) -> int:
    """The handheld UI couldn't open. If it was only running because it's the chosen UI, go back
    to the desktop app, so the menu entry can't get stuck on a UI that doesn't start."""
    from .. import frontends
    if settings.get("ui") != frontends.DEVICE:
        return 1
    settings.set("ui", frontends.DESKTOP)
    print("The handheld UI couldn't start (above); switched back to the desktop app.", file=sys.stderr)
    if frontends.available(frontends.DESKTOP)[0]:
        return frontends.switch(frontends.DESKTOP)
    return 1


if __name__ == "__main__":
    sys.exit(main())
