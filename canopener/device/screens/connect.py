"""CAN > Connect: one button to connect, and what the tool found, at a glance.

The page shows one of five states, whichever applies:

* **Ready**: the connection chain (adapter, bus, machine), how the unit is connected (CAN cable,
  Bluetooth OBD, a simulator) and one big **Connect**. It listens first (listen-only), finds the
  speed, works out what kind of machine it is and reads the codes; nothing is changed.
* **Listening**: the speeds being tried, one lit, each ticked off with what was heard there.
* **Working** (connecting, asking the vehicle): a spinner, the step and a bar.
* **Why not**: when listening gave up, a plain reason (``ctx.verdict``) and what to do next: try again,
  or start over (Back does too, and so does leaving the page). A silent port offers the standard OBD-II
  question, after a yes, since it transmits: first on the Car tile, last on the CAN tile.
* **Connected**: what it is, the dashboard lamps, the profile that fits better (offered in place,
  no pop-up), and big tiles for Codes (read by themselves), Live data and the data log.

The settings Auto-Connect doesn't need (interface, bitrate, listen-only, the second port, the
Bluetooth adapter's vehicle) are on **Connection settings**, a page of their own.
"""

import time

import pygame

from ...can import pythoncan
from ...core import adapter_buses, autoconnect, interfaces, link, machine_profiles, profiles
from ...core.connection import ELM, ELM_SIM, SOCKETCAN
from .. import input as inp
from ..context import (
    AUTO_GIVE_UP,
    BITRATES,
    BLUETOOTH_WARNING,
    SIMULATORS,
    VERDICT_NO_ANSWER,
    bitrate_label,
    source_label,
)
from .base import InfoDialog, Row, RowList, Screen, SoftKey, Targets, choose, confirm, log_key, progress_card

# ctx.verdict -> (title, lamp level)
VERDICTS = {
    link.NO_ADAPTER: ("No adapter found", "bad"),
    link.SILENT: ("Nothing heard on this port", "wait"),
    link.ERRORS_ONLY: ("Only errors on the wires", "bad"),
    link.PATCHY: ("The signal comes and goes", "wait"),
    VERDICT_NO_ANSWER: ("No answer from the vehicle", "bad"),
}
LAMPS = (("mil", "Check engine", "warn"), ("stop", "Stop", "bad"), ("warn", "Warning", "warn"),
         ("protect", "Protect", "warn"))


def short_status(name: str, level: str, ctx) -> str:
    """One or two words under each link of the chain."""
    if name == "Adapter":
        return {"ok": "Ready", "bad": "Not found", "wait": "Check it", "sim": "Simulator"}.get(level, "-")
    if name == "Bus":
        if ctx.finding:
            return "Listening"
        return {"ok": "Traffic", "low": "Little traffic", "idle": "Answers when asked", "wait": "Nothing yet",
                "bad": "Errors"}.get(level, "-")
    if level == "ok":
        return ctx.machine_text()
    return "Working it out" if level == "wait" else "-"


def lamp_status(ctx) -> dict:
    """The dashboard lamps any module has on: name -> lit (J1939 / CANopen machines)."""
    lit = {key: False for key, _, _ in LAMPS}
    s = ctx.session
    if s is None or ctx.protocol == profiles.OBD2:
        return lit
    for lp in s.current_lamps().values():
        for key, _, _ in LAMPS:
            lit[key] = lit[key] or getattr(lp, key).on
    return lit



FD_RATES = (0, 1000000, 2000000, 4000000, 5000000, 8000000)      # CAN FD data-phase bitrates


def fd_label(b: int) -> str:
    return f"{b / 1e6:g}M" if b else "Off (classic CAN)"


# choices in the profile list that aren't profiles
AUTO_PICK, AUTO_ONES, TIDY, EDIT = "\0pick", "\0auto", "\0tidy", "\0edit"


def pick_profile(app):
    """Which profile to use: the one in use, the ones that fit this bus, your own and the built-in ones. The ones
    Auto made are behind one line, with a way to clear out the older copies."""
    ctx = app.ctx
    found = profiles.arrange(profiles.available_profiles()[0])
    if ctx.live and ctx.protocol != profiles.OBD2:
        ctx.check_profiles()
    top, autos = machine_profiles.picker(found, profiles.active(), ctx.profile_matches if ctx.live else (),
                                         simulator=ctx.settings.get("can.source") in SIMULATORS)
    current = AUTO_PICK if ctx.profile_auto else ctx.settings.get("profile")

    def picked(pid):
        if pid == AUTO_PICK:
            ctx.set_profile_auto(True)
            ctx.toast("Profile: Auto. The protocol and the profile are picked for each machine")
        elif pid == EDIT:
            from .profiles import ProfilesScreen
            app.push(ProfilesScreen(app))
        elif pid == AUTO_ONES:
            old = machine_profiles.older_copies()
            opts = [(p.name.removeprefix("Auto: "), p.id) for p in autos]
            if old:
                opts.insert(0, (f"Tidy up: put {len(old)} older copies away", TIDY))
            choose(app, "Machines Auto worked out", opts, current, picked)
        elif pid == TIDY:
            n = machine_profiles.tidy()
            ctx.toast(f"{n} older copies put away (in the profile folder's 'older')")
        else:
            ctx.set_profile_auto(False)
            ctx.apply_profile(pid)
            ctx.toast(f"Profile: {ctx.profile_name()}, for every machine until you pick Auto again")
    opts = [("Auto: pick the protocol and profile for each machine", AUTO_PICK)] + [(p.name, p.id) for p in top]
    if autos:
        opts.append((f"Machines Auto worked out ({len(autos)})...", AUTO_ONES))
    opts.append(("Edit this list: rename, reorder, delete...", EDIT))
    choose(app, "Machine profile", opts, current, picked)


class ConnectPage(Screen):
    title = "Connect"

    def __init__(self, app):
        super().__init__(app)
        self.targets = Targets()
        self.parent = None              # the CAN screen (set by it)

    # --- doing things ---------------------------------------------------------
    def connect(self):
        ctx = self.ctx
        if ctx.settings.get("can.source") == ELM and not ctx.bt_choices():
            self.bluetooth()
            return
        if ctx.manual_settings():
            ctx.connect_by_hand()
        else:
            ctx.auto_connect()

    def connect_label(self) -> tuple[str, str]:
        """(the big button, the line under it)."""
        ctx, s = self.ctx, self.ctx.settings
        kind = s.get("can.source")
        if kind == ELM:
            if not ctx.bt_choices():
                return "Pair a Bluetooth adapter", "Plug the adapter into the car's OBD port, key on, then pair it"
            return f"Connect to {ctx.bt_label()}", "Opens the Bluetooth link, then reads the car's codes"
        if kind in SIMULATORS:
            label = source_label(kind)
            return "Connect", f"To the {label[:1].lower() + label[1:]}: practice without a machine"
        manual = ctx.manual_settings()
        label = f"Connect ({', '.join(manual)})" if manual else "Auto"
        if ctx.adapter.level == "bad" and kind == SOCKETCAN:
            return label, "No adapter found yet: check its USB plug. It's picked up as soon as it's in."
        if manual:
            return label, "With the settings picked by hand"
        return label, "Finds the speed, the protocol and every module, reads their maps and codes. Changes nothing."

    def set_source(self, kind):
        ctx = self.ctx
        if ctx.connection is not None or ctx.finding or ctx.busy:
            ctx.toast("Disconnect first")
            return
        ctx.settings.set("can.source", kind)
        ctx.verdict = None

    def sources(self) -> list:
        kind = self.ctx.settings.get("can.source")
        out = [("CAN cable", SOCKETCAN), ("Bluetooth OBD", ELM)]
        if kind in SIMULATORS:
            out.append(("Simulator", kind))
        return out

    def manual(self):
        self.app.push(ConnectionSettings(self.app))

    def bluetooth(self):
        from .bluetooth import BluetoothScreen
        self.app.push(BluetoothScreen(self.app))

    def ask_vehicle(self):
        confirm(self.app, "Ask the vehicle?", autoconnect.ASK_WARNING, "Ask", self.ctx.ask_vehicle, danger=False)

    def start_over(self):
        self.ctx.start_over()

    def on_leave(self):
        """A 'couldn't connect' doesn't wait here for the next visit."""
        if self.ctx.verdict is not None:
            self.ctx.start_over()

    @property
    def for_cars(self) -> bool:
        return getattr(self.parent, "HAS_TESTS", False)     # the Car tile's page

    def try_again(self):
        self.ctx.verdict = None
        self.connect()

    def profile(self):
        pick_profile(self.app)

    def use_suggestion(self, borrow: bool = True):
        ctx = self.ctx
        sug, ctx.suggestion = ctx.suggestion, None
        if sug is None:
            return
        if sug.profile is not None:
            ctx.apply_profile(sug.profile.profile.id)
            ctx.toast(f"Using {ctx.profile_name()}")
        if borrow and sug.borrowed:
            ctx.add_borrowed(sug.entries(), sug.sources())

    def dismiss_suggestion(self):
        self.ctx.suggestion = None

    def details(self):
        """Everything about the connection, for when something looks wrong."""
        ctx = self.ctx
        lines = []
        for name, _level, words in ctx.chain():
            lines += [f"{name}: {words}"]
        if ctx.connection is not None:
            sess = ctx.session
            lines += ["", ctx.describe_connection(),
                      f"{ctx.frames_per_second():.0f} frames a second, {sess.rx_count:,} received, "
                      f"{sess.tx_count:,} sent"]
            if ctx.traffic_hint:
                lines.append(ctx.traffic_hint)
        if ctx.second is not None:
            lines += ["", ctx.bus2.text.replace("Bus:", f"{ctx.second_port.label}:"), ctx.bus2.detail]
        if ctx.finder_log:
            lines += ["", "Listening:"] + list(ctx.finder_log)
        self.app.push(InfoDialog(self.app, "Connection details", lines))

    def _open(self, page: str):
        if self.parent is not None:
            self.parent.show_page_titled(page)

    # --- keys -----------------------------------------------------------------
    def softkeys(self):
        ctx = self.ctx
        if ctx.connection is not None:
            # Codes, Live data and the log are the cards below and the rail: the keys do what isn't
            return [SoftKey("Disconnect", ctx.disconnect, enabled=not ctx.busy),
                    SoftKey("Details", self.details),
                    self._other_key(),
                    log_key(ctx)]
        if ctx.finding:
            return [SoftKey("Stop", ctx.stop_finder, active=True)]
        if ctx.busy:
            return [SoftKey("Working…", None, enabled=False)]
        if ctx.verdict is not None:
            keys = [SoftKey("Try again", self.try_again), SoftKey("Start over", self.start_over),
                    SoftKey("Settings", self.manual)]
            if ctx.verdict[0] == link.SILENT:       # on the CAN tile a car is the unlikely answer: last, by name
                ask = SoftKey("Ask vehicle" if self.for_cars else "Is it a car?", self.ask_vehicle)
                keys.insert(0 if self.for_cars else 3, ask)
            return keys
        label = self.connect_label()[0]
        return [SoftKey(label if len(label) <= 18 else "Connect", self.connect), SoftKey("Settings", self.manual)]

    # --- Auto -----------------------------------------------------------------
    def auto_steps(self):
        """Every step Auto took, live while it runs (the dialog shows the same list as it grows)."""
        ctx = self.ctx
        keys = [SoftKey("Stop Auto", ctx.stop_auto)] if ctx.auto_running else []
        self.app.push(InfoDialog(self.app, "Auto: every step", ctx.auto_lines, keys))

    def auto_details(self):
        """What Auto found, module by module, then every step (the saved report)."""
        ctx = self.ctx
        m = ctx.auto_result
        if m is None:
            self.auto_steps()
            return
        self.app.push(InfoDialog(self.app, "What Auto found", m.report_lines() + ([f"Saved: {ctx.auto_report}"]
                                                                                  if ctx.auto_report else []),
                                 [SoftKey("Run again", self.auto_again)]))

    def auto_ask_anyway(self):
        from ...core import auto
        confirm(self.app, "Ask them anyway?", auto.ASK_ANYWAY_WARNING, "Ask",
                lambda: self.ctx.start_auto(ask_anyway=True), danger=False)

    def auto_again(self):
        if not self.ctx.start_auto():
            self.ctx.toast("Auto can't run now (busy, or not on a CAN bus)")

    def softkeys5(self):
        keys = self.softkeys()
        if self.ctx.connection is not None:      # the log moves to button 5 with the other pages'
            return keys[:3] + [None, keys[3]]
        return keys

    def _other_key(self):
        """The page the cards don't have: a car's scan, or a machine's bus."""
        titles = [p.title for p in getattr(getattr(self, "parent", None), "pages", [])]
        page = "Scan" if "Scan" in titles else "Bus"
        return SoftKey(page, lambda: self._open(page))

    def on_action(self, action, n=1):
        if action == inp.BACK and self.ctx.connection is None:
            if self.ctx.verdict is not None:
                self.start_over()                   # one step back: the Connect page as it was
                return True
            if self.ctx.finding:
                self.ctx.stop_finder()
                return True
        return self.targets.on_action(action, n)

    # --- drawing --------------------------------------------------------------
    def draw(self, ui, rect):
        ctx = self.ctx
        self.targets.begin()
        if ctx.connection is not None:
            ctx.maybe_auto_read()
            self._connected(ui, rect)
        elif ctx.finding:
            self._listening(ui, rect)
        elif ctx.busy:
            self._working(ui, rect)
        elif ctx.verdict is not None:
            self._verdict(ui, rect)
        else:
            self._ready(ui, rect)
        self.targets.end(ui)

    def _chain(self, ui, rect, compact=False):
        links = [(name, level, short_status(name, level, self.ctx)) for name, level, _ in self.ctx.chain()]
        ui.chain(rect, links, compact)
        ui.hit(rect, self.details)

    def _ready(self, ui, rect):
        t, ctx = ui.theme, self.ctx
        y = rect.y + t.pad
        self._chain(ui, pygame.Rect(rect.x, y, rect.w, t.touch * 1.6))
        y += t.touch * 1.8
        seg = pygame.Rect(rect.x + t.pad, y, rect.w - 2 * t.pad, round(t.touch * .95))
        kind = ctx.settings.get("can.source")
        ui.segmented(seg, self.sources(), kind, self.set_source)
        y = seg.bottom + t.pad * 2
        # the area under the source picker: Auto on the left, the quieter buttons stacked on the right
        area = pygame.Rect(rect.x + t.pad, y, rect.w - 2 * t.pad, min(round(t.touch * 2.9), rect.bottom - y - t.pad))
        links = [("Connection settings", self.manual)]
        if ctx.manual_settings():
            links.insert(0, ("Back to automatic", ctx.auto_reset))
        if kind == ELM and ctx.bt_choices():
            links.append(("Bluetooth adapters", self.bluetooth))
        side_w = round(area.w * .36)
        label, sub = self.connect_label()
        hero = pygame.Rect(area.x, area.y, area.w - side_w - t.pad, area.h)
        ui.card(hero, "accent")
        ui.text(label, (hero.centerx, hero.y + hero.h * .36), "huge" if len(label) <= 8 else "title", "on_accent",
                align="center", max_w=hero.w - 2 * t.pad)
        ui.paragraph(sub, pygame.Rect(hero.x + t.pad * 2, round(hero.y + hero.h * .6), hero.w - t.pad * 4,
                                      round(hero.h * .36)), "small", "on_accent")
        ui.hit(hero, self.connect)
        self.targets.add(hero, self.connect)            # first for the encoder: the one thing to do
        self.targets.add(seg, lambda: self.set_source(self._next_source()))
        side = pygame.Rect(hero.right + t.pad, area.y, side_w, area.h)
        n = len(links)
        bh = (side.h - t.pad * (n - 1)) / n
        for i, (text, fn) in enumerate(links):
            r = pygame.Rect(side.x, round(side.y + i * (bh + t.pad)), side.w, round(bh))
            ui.button(r, text, fn)
            self.targets.add(r, fn)

    def _next_source(self):
        opts = [v for _, v in self.sources()]
        kind = self.ctx.settings.get("can.source")
        return opts[(opts.index(kind) + 1) % len(opts)] if kind in opts else opts[0]

    def _links(self, ui, rect, links):
        """Secondary actions: quiet buttons in a row."""
        t = ui.theme
        n = len(links)
        w = (rect.w - t.pad * (n - 1)) / n
        for i, (label, fn) in enumerate(links):
            r = pygame.Rect(round(rect.x + i * (w + t.pad)), rect.y, round(w), rect.h)
            ui.button(r, label, fn)
            self.targets.add(r, fn)

    def _listening(self, ui, rect):
        t, ctx = ui.theme, self.ctx
        y = rect.y + t.pad
        self._chain(ui, pygame.Rect(rect.x, y, rect.w, t.touch * 1.6), compact=True)
        y += t.touch * 1.3
        waiting = ctx.adapter.level == "bad"
        ui.text("Waiting for the adapter" if waiting else "Listening for the machine", (rect.centerx, y + t.touch * .4),
                "title", "text", align="center", max_w=rect.w - 2 * t.pad)
        y += t.touch * .9
        ui.text("Plug the adapter in: it carries on by itself" if waiting else
                "Listen-only: nothing is sent while it finds the speed", (rect.centerx, y + t.touch * .3),
                "body", "dim", align="center", max_w=rect.w - 2 * t.pad)
        y += t.touch * .9
        rates = sorted(b for b in BITRATES if b)
        gap = t.pad
        w = min(t.touch * 2.6, (rect.w - 2 * t.pad - gap * (len(rates) - 1)) / len(rates))
        x0 = rect.centerx - (w * len(rates) + gap * (len(rates) - 1)) / 2
        for i, br in enumerate(rates):
            r = pygame.Rect(round(x0 + i * (w + gap)), round(y), round(w), round(t.touch * 1.5))
            now = br == ctx.finder_now
            state = ctx.finder_tried.get(br)
            ui.card(r, "panel_hi" if now else "panel")
            ui.text(bitrate_label(br), (r.centerx, r.y + r.h * .36), "big", "accent" if now else "text",
                    align="center")
            if now and not waiting:
                ui.spinner((r.centerx, r.y + r.h * .72), t.touch * .2)
            else:
                words, color = {"nothing": ("nothing", "faint"), "errors": ("errors", "bad"),
                                "some": ("a few", "warn")}.get(state, ("", "faint"))
                ui.text(words, (r.centerx, r.y + r.h * .74), "small", color, align="center")
        y += t.touch * 1.5 + t.pad * 2
        if not ctx.finder_endless:
            elapsed = time.time() - ctx.finder_started
            bar = pygame.Rect(rect.x + t.touch, y, rect.w - 2 * t.touch, max(4, t.pad // 2))
            ui.bar(bar, elapsed / AUTO_GIVE_UP)
            y += t.pad * 2
        if ctx.finder_log and not waiting:
            ui.text(ctx.finder_log[-1], (rect.centerx, y + t.touch * .3), "small", "dim", align="center",
                    max_w=rect.w - 2 * t.pad)

    def _working(self, ui, rect):
        t = ui.theme
        self._chain(ui, pygame.Rect(rect.x, rect.y + t.pad, rect.w, t.touch * 1.6), compact=True)
        card = pygame.Rect(rect.x + t.pad, rect.y + t.touch * 1.8, rect.w - 2 * t.pad, round(t.touch * 2))
        progress_card(ui, card, self.ctx)

    def _verdict(self, ui, rect):
        t, ctx = ui.theme, self.ctx
        kind, text = ctx.verdict
        title, level = VERDICTS.get(kind, ("Couldn't connect", "bad"))
        self._chain(ui, pygame.Rect(rect.x, rect.y + t.pad, rect.w, t.touch * 1.6), compact=True)
        card = pygame.Rect(rect.x + t.pad, rect.y + t.touch * 1.5, rect.w - 2 * t.pad,
                           rect.h - t.touch * 1.5 - t.pad)
        ui.card(card, "panel")
        pygame.draw.rect(ui.surface, ui.color(level), (card.x, card.y, max(4, t.pad // 2), card.h))
        x = card.x + t.pad * 3
        ui.dot((x + t.pad, card.y + t.touch * .55), t.pad, level)
        ui.text(title, (x + t.pad * 4, card.y + t.touch * .55), "title", "text", max_w=card.right - x - t.pad * 5)
        body = pygame.Rect(x, card.y + t.touch * 1.1, card.w - t.pad * 6, card.h - t.touch * 2.6)
        ui.paragraph(_advice(kind, text, self.for_cars), body, "body", "dim")
        actions = [("Try again", self.try_again), ("Start over", self.start_over), ("Settings", self.manual)]
        if kind == link.SILENT:
            if self.for_cars:
                actions.insert(0, ("Ask the vehicle (OBD-II)", self.ask_vehicle))
            else:
                actions.append(("Is it a car? Ask (OBD-II)", self.ask_vehicle))
        row = pygame.Rect(x, card.bottom - t.touch * 1.25, card.w - t.pad * 6, round(t.touch * 1.0))
        n = len(actions)
        w = (row.w - t.pad * (n - 1)) / n
        for i, (label, fn) in enumerate(actions):
            r = pygame.Rect(round(row.x + i * (w + t.pad)), row.y, round(w), row.h)
            ui.button(r, label, fn, active=i == 0)
            self.targets.add(r, fn)

    def _connected(self, ui, rect):
        t, ctx = ui.theme, self.ctx
        top = pygame.Rect(rect.x + t.pad, rect.y + t.pad // 2, rect.w - 2 * t.pad, round(t.touch * 1.55))
        ui.card(top, "panel")
        ui.hit(top, self.details)
        what = ctx.machine_text()
        bits = []
        if ctx.bitrate:
            bits.append(bitrate_label(ctx.bitrate))
        n = ctx.module_count()
        if n:
            bits.append(f"{n} module{'s' * (n != 1)}")
        if ctx.session is not None and ctx.session.listen_only:
            bits.append("listen-only")
        x = top.x + t.pad * 2
        chain_w = min(t.touch * 4.2, top.w * .38)
        ui.text(what, (x, top.y + top.h * .36), "title", "text", max_w=top.w - chain_w - t.pad * 4)
        ui.text(" · ".join(bits) or ctx.describe_connection(), (x, top.y + top.h * .74), "body", "dim",
                max_w=top.w - chain_w - t.pad * 4)
        links = [(name, level, "") for name, level, _ in ctx.chain()]
        ui.chain(pygame.Rect(top.right - chain_w - t.pad, top.y + t.pad // 2, chain_w, top.h), links, compact=True)
        y = top.bottom + t.pad
        if ctx.protocol != profiles.OBD2:
            y = self._auto_card(ui, pygame.Rect(rect.x + t.pad, y, rect.w - 2 * t.pad, round(t.touch * 1.1))) + t.pad
        # the profile, and the one that fits better (in place of a pop-up)
        sug = ctx.suggestion
        if sug is not None and not ctx.busy:
            card = pygame.Rect(rect.x + t.pad, y, rect.w - 2 * t.pad, round(t.touch * 1.1))
            ui.card(card, "panel_hi")
            pygame.draw.rect(ui.surface, ui.color("accent"), (card.x, card.y, max(4, t.pad // 2), card.h))
            bw = t.touch * 2.2
            ui.text(_offer(sug), (card.x + t.pad * 2, card.centery), "body", "text", max_w=card.w - bw * 2 - t.pad * 5)
            use = pygame.Rect(card.right - bw * 2 - t.pad * 2, card.y + t.pad, bw, card.h - 2 * t.pad)
            no = pygame.Rect(card.right - bw - t.pad, card.y + t.pad, bw, card.h - 2 * t.pad)
            ui.button(use, "Use it", self.use_suggestion, active=True)
            ui.button(no, "Not now", self.dismiss_suggestion)
            self.targets.add(use, self.use_suggestion)
            self.targets.add(no, self.dismiss_suggestion)
            y = card.bottom + t.pad
        else:
            pr = pygame.Rect(rect.x + t.pad, y, rect.w - 2 * t.pad, round(t.touch * .8))
            lamps = lamp_status(ctx)
            show_lamps = ctx.protocol != profiles.OBD2 and profiles.speaks_j1939()
            lw = 0
            if show_lamps:
                cw = min(t.touch * 2.3, pr.w * .16)
                for i, (key, label, color) in enumerate(LAMPS):
                    ui.chip(pygame.Rect(pr.x + i * (cw + t.pad // 2), pr.y + t.pad // 3, cw, pr.h - t.pad * .66),
                            label, lamps[key], color)
                lw = 4 * (cw + t.pad // 2) + t.pad
            prof = pygame.Rect(pr.x + lw, pr.y, pr.w - lw, pr.h)
            ui.button(prof, f"Profile: {ctx.profile_label()}", self.profile)
            self.targets.add(prof, self.profile)
            y = pr.bottom + t.pad
        # the big three
        tiles = pygame.Rect(rect.x + t.pad, y, rect.w - 2 * t.pad, rect.bottom - y - t.pad // 2)
        gap = t.pad
        w = (tiles.w - 2 * gap) / 3
        boxes = [pygame.Rect(round(tiles.x + i * (w + gap)), tiles.y, round(w), tiles.h) for i in range(3)]
        self._codes_tile(ui, boxes[0])
        self._live_tile(ui, boxes[1])
        self._log_tile(ui, boxes[2])

    def _auto_card(self, ui, card) -> int:
        """Auto, in one line: the step it's on (with a spinner) or what it found. Tap for every step."""
        t, ctx = ui.theme, self.ctx
        m, st = ctx.auto_result, ctx.auto_step
        ui.card(card, "panel_hi")
        level = "accent" if ctx.auto_running else ("ok" if m is not None and m.complete and not m.cautions else
                                                    "warn" if m is not None else "faint")
        pygame.draw.rect(ui.surface, ui.color(level), (card.x, card.y, max(4, t.pad // 2), card.h))
        bw = t.touch * 2.2
        x = card.x + t.pad * 2
        if ctx.auto_running:
            ui.spinner((x + t.pad, card.centery), t.touch * .22)
            x += t.pad * 3
            line = f"Auto: {st.text}" if st is not None else "Auto: starting"
            buttons = [("Steps", self.auto_steps), ("Stop", ctx.stop_auto)]
        elif m is not None:
            line = "Auto: " + m.short()
            buttons = [("Details", self.auto_details), ("Again", self.auto_again)]
            if m.not_asked and ctx.can_transmit:
                buttons[1] = ("Ask anyway", self.auto_ask_anyway)
        else:
            line = "Auto hasn't run on this connection"
            buttons = [("Run Auto", self.auto_again)]
        ui.text(line, (x, card.centery), "body", "text", max_w=card.right - x - (bw + t.pad) * len(buttons) - t.pad)
        for i, (label, fn) in enumerate(buttons):
            r = pygame.Rect(card.right - (bw + t.pad) * (len(buttons) - i), card.y + t.pad, bw, card.h - 2 * t.pad)
            ui.button(r, label, fn, active=i == 0)
            self.targets.add(r, fn)
        ui.hit(pygame.Rect(card.x, card.y, card.w - (bw + t.pad) * len(buttons), card.h),
               self.auto_details if m is not None else self.auto_steps)
        return card.bottom

    def _tile(self, ui, r, title: str, big: str, sub: str, color: str, fn, spinning=False, detail: str = ""):
        """A card: its title, one big figure, a footer; ``detail`` (the code to look at first) in
        the room under the figure."""
        t = ui.theme
        ui.card(r, "panel")
        ui.text(title, (r.x + t.pad * 2, r.y + t.touch * .45), "big", "text", max_w=r.w - 3 * t.pad)
        cy = r.y + r.h * .58
        if spinning:
            ui.spinner((r.centerx, cy), min(r.h * .14, t.touch * .4))
        else:
            px = round(min(t.font_px["huge"], r.h * .34))
            if detail:
                cy = r.y + r.h * .42
            ui.text(big, (r.centerx, cy), "huge", color, align="center", max_w=r.w - 2 * t.pad, px=px)
            if detail:
                top = cy + px * .6
                ui.paragraph(detail, pygame.Rect(r.x + t.pad * 2, top, r.w - t.pad * 4,
                                                 r.bottom - t.touch * .7 - top), "body", "text")
        ui.text(sub, (r.centerx, r.bottom - t.touch * .4), "small", "dim", align="center", max_w=r.w - 2 * t.pad)
        ui.hit(r, fn)
        self.targets.add(r, fn)

    def _codes_tile(self, ui, r):
        ctx = self.ctx
        n = ctx.code_count()
        reading = bool(ctx.busy) and ("code" in ctx.busy.lower() or "OBD" in ctx.busy or "Checking" in ctx.busy)
        if reading or (n is None and (ctx.identifying or ctx.auto_running)):
            why = ctx.busy or ("After Auto" if ctx.auto_running else "Working out the machine")
            self._tile(ui, r, "Codes", "", why, "text", lambda: self._open("Codes"), spinning=True)
        elif n is None:
            self._tile(ui, r, "Codes", "-", "Tap to read", "dim", lambda: self._open("Codes"))
        elif ctx.codes_unsure:
            self._tile(ui, r, "Codes", "?", "Not known: tap for why", "warn", lambda: self._open("Codes"))
        else:
            when = time.strftime("%H:%M", time.localtime(ctx.codes_read_at)) if ctx.codes_read_at else ""
            worst = worst_code(ctx) if n else ""
            self._tile(ui, r, "Codes", str(n), (f"read {when}" if n else f"none · read {when}"),
                       "bad" if n else "ok", lambda: self._open("Codes"), detail=worst)

    def _live_tile(self, ui, r):
        ctx = self.ctx
        model = ctx.obd_live if ctx.protocol == profiles.OBD2 else ctx.j1939_live
        n = len(model.rows)
        st = ctx.obd_streamer
        sub = "values on the bus" if ctx.protocol != profiles.OBD2 else \
            "values, coming in" if st is not None and st.running else "starts when opened"
        self._tile(ui, r, "Live data", str(n) if n else "-", sub, "accent", lambda: self._open("Live"))

    def _log_tile(self, ui, r):
        ctx = self.ctx
        if ctx.recording:
            e = int(ctx.capture.elapsed())
            self._tile(ui, r, "Data log", f"{e // 60:02d}:{e % 60:02d}", "recording · tap to stop", "rec",
                       ctx.toggle_log)
        else:
            self._tile(ui, r, "Data log", "REC", "tap to record", "dim", ctx.toggle_log)


def worst_code(ctx) -> str:
    """The code to name on the Codes card: an active one before a stored or pending one, in the
    Codes list's own words."""
    from ...core.obd import fold_codes
    from ...obd import describe_dtc
    if ctx.protocol == profiles.OBD2:
        codes = sorted(fold_codes(ctx.obd_codes), key=lambda e: e[2] == ("pending",))
        return (describe_dtc(codes[0][1]) or codes[0][1]) if codes else ""
    res = ctx.result
    if res is None:
        return ""
    items = [(not row.status.lower().startswith("active"), row.spn_text) for row in res.rows]
    items += [(c.status != "Active", c.text) for c in res.canopen]
    return min(items, key=lambda x: x[0])[1] if items else ""


def _offer(sug) -> str:
    """What Auto-Connect found, short enough for one line."""
    bits = []
    if sug.profile is not None:
        bits.append(f"Looks like {sug.profile.profile.name}")
    if sug.borrowed:
        bits.append(f"{sug.values} more value{'s' * (sug.values != 1)} known from other profiles")
    return " · ".join(bits)


def _advice(kind: str, text: str, car: bool = True) -> str:
    """The verdict, with what to try next, in plain words."""
    if kind == link.NO_ADAPTER:
        for lead in ("not found. ", "No CAN adapter found. "):     # the title already says so
            text = text.split(lead, 1)[-1]
        return text
    if kind == link.SILENT and not car:
        return ("Listened at every speed and heard nothing. Is the key on, and is this the machine's CAN connector? "
                "Try again listens once more: turn the key on first.")
    if kind == link.SILENT:
        return ("Listened at every speed and heard nothing. The key may be off, or this is a port that only "
                "answers when a tool asks, like most newer cars. Ask the vehicle sends the standard OBD-II "
                "question (a read: nothing is changed).")
    if kind == link.ERRORS_ONLY:
        return text + ". Check the connector and the CAN-H / CAN-L wires, then try again."
    if kind == link.PATCHY:
        return text + " Wiggle-test the connection, then try again."
    return text


# ----------------------------------------------------------------------------
class ConnectionSettings(Screen):
    """Everything Auto-Connect works out by itself, to set by hand when it can't: source, interface,
    bitrate, listen-only, the ports, the Bluetooth adapter and vehicle, the profile."""

    title = "Connection settings"

    def __init__(self, app):
        super().__init__(app)
        self.rows = RowList(self._rows)

    def _busy(self) -> bool:
        ctx = self.ctx
        if ctx.connection is not None or ctx.finding:
            ctx.toast("Disconnect first")
            return True
        return False

    def _pick(self, title, key, options):
        if self._busy():
            return
        s = self.ctx.settings
        choose(self.app, title, options, s.get(key), lambda v: s.set(key, v))

    def _toggle(self, key):
        s = self.ctx.settings
        if key == "can.listen_only" and self.ctx.connection is not None:
            self.ctx.toast("Disconnect first")
            return
        s.set(key, not s.get(key))

    def _rows(self):
        ctx, s = self.ctx, self.ctx.settings
        kind = s.get("can.source")
        rows = []
        if ctx.manual_settings():
            rows.append(Row("Back to automatic", kind="menu", select=ctx.auto_reset,
                            hint="the speed found by listening, normal mode, the busier port"))
        rows.append(Row("Connection", kind="header"))
        rows.append(Row("Source", lambda: source_label(s.get("can.source")),
                        select=lambda: self._pick("Source", "can.source", [(lb, k) for k, lb in ctx.sources()])))
        if kind == SOCKETCAN:
            names = [i.name for i in interfaces.list_interfaces(details=False)]
            cur = s.get("can.iface")
            ports = ctx.can_ports()
            mine = {p.iface for p in ports if p.iface}
            guesses = [cur] if mine else [cur, "can0", "vcan0"]   # on-board ports fitted: "can0" may be one that's off
            opts = ctx.can_iface_choices(names + ctx.python_can_found + guesses)
            hint = "python-can adapter" if pythoncan.is_spec(cur) else "" if cur in names else "not present"
            rows.append(Row("Interface", lambda: next((lb for lb, n in opts if n == s.get("can.iface")),
                                                      s.get("can.iface")),
                            select=lambda: self._pick_iface(opts), hint=hint))
            if len(ports) > 1:
                for p in ports:
                    rows.append(Row(f"    {p.label} port in use", check=lambda p=p: ctx.can_port_on(p.id),
                                    select=lambda p=p: self._port(p),
                                    hint=(p.iface or "not found") + ": off = left out of the list above"))
            rows.append(Row("Find other adapters (python-can)", select=ctx.find_python_can,
                            hint="PEAK, Kvaser, gs_usb ... when python-can is installed"))
            rows.append(Row("Bitrate", lambda: bitrate_label(int(s.get("can.bitrate") or 0)),
                            select=lambda: self._pick("Bitrate", "can.bitrate",
                                                      [(bitrate_label(b), b) for b in BITRATES])))
            rows.append(Row("CAN FD data rate", lambda: fd_label(int(s.get("can.data_bitrate") or 0)),
                            select=lambda: self._pick("CAN FD data rate", "can.data_bitrate",
                                                      [(fd_label(b), b) for b in FD_RATES]),
                            hint="off for classic CAN (most machines); with a bitrate picked above"))
            rows.append(Row("Listen-only (never transmit)", select=lambda: self._toggle("can.listen_only"),
                            check=lambda: s.get("can.listen_only")))
            other = ctx.other_port()
            if other is not None:
                rows.append(Row("Main bus: the busier port (Auto)", check=lambda: s.get("can.main_auto"),
                                select=lambda: self._toggle("can.main_auto"),
                                hint="listens to both ports first; picking a port above sets it by hand"))
                rows.append(Row(f"Second bus ({other.label})", kind="header"))
                rows.append(Row(f"Watch {other.label} too", check=lambda: s.get("can.second") == "watch",
                                select=self._second,
                                hint="listen-only, at its own bitrate; recorded with the data log"))
                rows.append(Row(f"    {other.label} bitrate",
                                lambda: bitrate_label(int(s.get("can.second.bitrate") or 0)),
                                select=lambda: self._pick(f"{other.label} bitrate", "can.second.bitrate",
                                                          [(bitrate_label(b), b) for b in BITRATES])))
                rows.append(Row(f"Make {other.label} the main bus", kind="menu", select=self._swap,
                                hint="the two ports swap places (and bitrates); codes and live data "
                                     "come from the main bus"))
        if kind == ELM:
            choices = ctx.bt_choices()
            rows.append(Row("Adapter", ctx.bt_label, hint="" if choices else "none paired yet: Bluetooth adapters",
                            select=lambda: self._pick("Adapter", "elm.adapter", [(lb, a) for a, lb in choices])
                            if choices else self._bluetooth()))
            rows.append(Row("Bluetooth adapters", kind="menu", select=self._bluetooth,
                            hint="Pair, rename, test or forget an adapter"))
        if kind in (ELM, ELM_SIM):
            proto = (s.get("elm.protocol") or "0").upper()
            rows.append(Row("Vehicle", lambda: adapter_buses.label(s), select=self._vehicle))
            if proto == "A":
                rows.append(Row("Listen-only (never transmit)", select=lambda: self._toggle("can.listen_only"),
                                check=lambda: s.get("can.listen_only")))
            rows.append(Row("Slower than a wired CAN adapter", level=lambda: "wait",
                            hint="Live data a few times a second; no bus monitor", select=lambda: self.app.push(
                                InfoDialog(self.app, "Bluetooth OBD", [BLUETOOTH_WARNING]))))
        rows.append(Row("Profile", ctx.profile_label, select=lambda: pick_profile(self.app)))
        rows.append(Row("Connect at power-on", select=lambda: self._toggle("can.connect_on_start"),
                        check=lambda: s.get("can.connect_on_start")))
        rows.append(Row("Status", kind="header"))
        rows.append(Row(ctx.adapter.text, kind="info", level=lambda: ctx.adapter.level, hint=ctx.adapter.detail))
        rows.append(Row(ctx.bus.text, kind="info", level=lambda: ctx.bus.level, hint=ctx.bus.detail))
        for line in list(ctx.finder_log)[-4:]:
            rows.append(Row(line, kind="info"))
        return rows

    def _port(self, port):
        ctx = self.ctx
        if self._busy():
            return
        on = not ctx.can_port_on(port.id)
        if not on and sum(ctx.can_port_on(p.id) for p in ctx.can_ports()) <= 1:
            ctx.toast("One port has to stay on")
            return
        ctx.set_can_port(port.id, on)

    def _second(self):
        if self._busy():
            return
        s = self.ctx.settings
        s.set("can.second", "off" if s.get("can.second") == "watch" else "watch")

    def _pick_iface(self, opts):
        """Picking the interface by hand also takes the main bus off Auto: it's been specified."""
        if self._busy():
            return
        s = self.ctx.settings

        def picked(v):
            s.set("can.iface", v)
            if s.get("can.main_auto") and self.ctx.other_port(v) is not None:
                s.set("can.main_auto", False)
                self.ctx.toast("Main bus set by hand (Auto off)")
        choose(self.app, "Interface", opts, s.get("can.iface"), picked)

    def _swap(self):
        if self.ctx.finding or self.ctx.busy:
            self.ctx.toast("Busy: try again in a moment")
            return
        self.ctx.swap_ports()

    def _vehicle(self):
        if self._busy():
            return
        ctx = self.ctx
        choose(self.app, "Vehicle", [(lb, v) for lb, v, _ in adapter_buses.choices()],
               adapter_buses.current(ctx.settings), lambda v: adapter_buses.choose(ctx.settings, v))

    def _bluetooth(self):
        from .bluetooth import BluetoothScreen
        self.app.push(BluetoothScreen(self.app))

    def _connect(self):
        ctx = self.ctx
        if ctx.manual_settings():
            ctx.connect_by_hand()
        else:
            ctx.auto_connect()
        self.app.pop()                  # back to the Connect page, which shows how it's going

    def softkeys(self):
        ctx = self.ctx
        connected = ctx.connection is not None
        keys = [SoftKey("Disconnect" if connected else "Connect", ctx.disconnect if connected else self._connect,
                        enabled=not ctx.busy and not ctx.finding)]
        if ctx.settings.get("can.source") == SOCKETCAN:
            keys.append(SoftKey("Stop finding" if ctx.finding else "Find signal",
                                ctx.stop_finder if ctx.finding else lambda: ctx.start_finder(endless=True),
                                active=ctx.finding, enabled=not ctx.busy))
        return keys

    def on_action(self, action, n=1):
        return self.rows.on_action(action, n)

    def draw(self, ui, rect):
        self.rows.draw(ui, rect)

