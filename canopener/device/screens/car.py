"""The Car tile: a scan tool for cars and light trucks. Pages on a left rail, like CAN's: Connect,
Scan (every module on the car, what each is and its codes), Codes (the emissions codes, OBD-II),
Live (OBD-II values) and Log.

The scan reads only (``core.carscan``). Clearing a module's codes, or every module's, says what it
changes and asks first with No as the default; nothing transmits in listen-only. Each step the
scan took stays on the Steps list, and the report can be saved as text.
"""

import pygame

from ...core import carscan, profiles
from .. import input as inp
from .. import ui as icons
from ..ui import ListView
from .base import InfoDialog, Screen, SoftKey, Targets, confirm, empty_state, progress_card
from .can import CanScreen, CodesPage, book_lines, log_key
from .connect import ConnectPage
from .live import LivePage
from .log import LogScreen


def status(ctx) -> str:
    """Under the Car tile on Home."""
    r = ctx.car_report
    if ctx.connection is None:
        return "Not connected"
    if ctx.protocol != profiles.OBD2:
        return "In use on a machine"
    if r is None:
        return "Scanning…" if ctx.car is not None and ctx.busy else "Ready to scan"
    v = r.vin_info               # the tile is narrow: modules first, then just the year and make
    short = " ".join(str(b) for b in (v.year, v.make or v.manufacturer) if b) if v is not None else ""
    return f"{len(r.modules)} modules · {short or r.vehicle()}"


def badge(ctx):
    r = ctx.car_report
    if ctx.connection is None or r is None:
        return None
    n = r.code_count()
    return (str(n), "bad") if n else ("", "ok")


def code_lines(code: carscan.Code, module: carscan.Module) -> list[str]:
    """A code in words for the handheld: state, module, snapshot, then what the code book says."""
    words = [w for w in code.words if w.lower() != code.state.lower()]
    lines = [f"Status: {code.state}" + (f" ({', '.join(words)})" if words else ""),
             f"Module: {module.title()} ({module.where()})"]
    snap = module.snapshots.get(code.code)
    if snap:
        lines += [""] + [s.strip() for s in snap]
    lines += book_lines(code.base)
    lines += ["", f"Code: {code.code} (read with {code.how})"]
    return lines


def info_lines(rows: list) -> list:
    """A module's Mode 09 (name, value) rows as dialog lines: a group's name ("In-use performance
    (spark)") once, as a heading over its counters, not in front of every one."""
    heads = [n.partition(": ")[0] for n, _ in rows if ": " in n]
    out, last = [], None
    for n, v in rows:
        head, sep, tail = n.partition(": ")
        if sep and heads.count(head) > 1:
            if head != last:
                out.append((head + ":", "accent"))
                last = head
            out.append(f"{tail}: {v}")
        else:
            last = None
            out.append(f"{n}: {v}")
    return out


class ModulePage(Screen):
    """One module: what it is (and why we think so), what it says about itself, its codes."""

    def __init__(self, app, module: carscan.Module):
        super().__init__(app)
        self.m = module
        self.view = ListView()

    @property
    def title(self) -> str:
        return self.m.title()

    def _codes(self):
        return list(self.m.codes or [])

    def softkeys(self):
        ctx = self.ctx
        can = ctx.can_transmit and not ctx.busy
        return [SoftKey("Back", lambda: self.app.pop(self)),
                SoftKey("Snapshot", self.snapshot, enabled=can and self._snap_ok()),
                SoftKey("Clear...", self.clear, enabled=can and self.m.protocol in ("uds", "kwp", "obd")),
                SoftKey("About", self.about)]

    def _focused(self):
        codes = self._codes()
        return codes[self.view.focus] if 0 <= self.view.focus < len(codes) else None

    def _snap_ok(self) -> bool:
        c = self._focused()
        return c is not None and self._snap_for(c)

    def _snap_for(self, c) -> bool:
        return self.m.protocol == "obd" or self.m.protocol == "uds" and "-" in c.code

    def snapshot(self):
        c = self._focused()
        if c is None:
            return

        def done(_snap):
            self.details(self.view.focus)
        self.ctx.car_snapshot(self.m, c.code, done)

    def clear(self):
        what = f"{self.m.title()} ({self.m.where()})"
        text = carscan.CLEAR_WARNING.format(what=what)
        if self.m.protocol == "obd":
            text += "\n\nThis module speaks only OBD-II: the clear is Mode 04, which clears every emissions module."

        def done(res):
            ok, msg = res
            left = self.m.active_codes()
            lines = [f"{what}: " + ("cleared" if ok else f"not cleared ({msg})"),
                     f"{len(left)} code(s) still there: the fault may still be present." if left else
                     "No codes now."]
            self.ctx.car_steps.append(carscan.Step(0, carscan.DONE if ok else carscan.WARN, lines[0]))
            self.app.push(InfoDialog(self.app, "Codes cleared" if ok else "Clear codes", lines, keep=True))
        confirm(self.app, "Clear trouble codes?", text, "Clear", lambda: self.ctx.car_clear(self.m, done))

    def about(self):
        m = self.m
        lines = [f"Address: {m.where()}", f"Speaks: {(m.protocol or '?').upper()}",
                 "What it is: " + ("it says so" if m.kind_sure else
                                   f"a best guess ({m.kind_why or 'nothing names it'})")]
        if m.name:
            lines.append(f"Calls itself: {m.name}")
        lines += [f"{label}: {text}" for label, text in m.identity]
        lines.append(f"Found by: {m.found_by or 'OBD-II'}")
        self.app.push(InfoDialog(self.app, m.title(), lines))

    def details(self, i):
        codes = self._codes()
        if not 0 <= i < len(codes):
            return
        c = codes[i]
        keys = [None, SoftKey("Snapshot", lambda: (self.app.pop(), self.snapshot()))] \
            if self._snap_for(c) and c.code not in self.m.snapshots else []
        self.app.push(InfoDialog(self.app, c.text or c.code, code_lines(c, self.m), keys))

    def on_action(self, action, n=1):
        codes = self._codes()
        if action in (inp.UP, inp.DOWN, inp.ROTATE):
            self.view.move(n if action == inp.ROTATE else (-1 if action == inp.UP else 1), len(codes))
        elif action == inp.SELECT and codes:
            self.details(self.view.focus)
        elif action == inp.BACK:
            self.app.pop(self)
        else:
            return False
        return True

    def draw(self, ui, rect):
        t = ui.theme
        m = self.m
        y = rect.y + t.touch * .4
        head = f"{m.where_both()} · {(m.protocol or '?').upper()}" + (f" · calls itself {m.name}" if m.name else "")
        ui.text(head, (rect.x + t.pad, y), "body", "dim", max_w=rect.w - 2 * t.pad)
        if not m.kind_sure:
            y += t.touch * .55
            ui.text(f"Best guess: {m.kind_why or 'nothing it said names it'}", (rect.x + t.pad, y), "small", "warn",
                    max_w=rect.w - 2 * t.pad)
        top = round(y + t.touch * .45)
        area = pygame.Rect(rect.x, top, rect.w, rect.bottom - top)
        codes = self._codes()
        if not codes:
            text = "No codes." if m.codes is not None else "Codes not read" + (f": {m.codes_error}" if m.codes_error
                                                                               else ".")
            empty_state(ui, area, text, "", level="ok" if m.codes is not None else "dim")
            return

        def draw_row(ui, i, r, focused):
            c = codes[i]
            inner = r.inflate(-t.pad // 2, -t.pad // 3)
            ui.panel(inner, "panel", t.radius)
            if focused:
                ui.fill(inner, "focus", t.radius, max(2, t.pad // 3))
            color = "bad" if c.state == "Active" else "warn" if c.state in ("Pending", "Intermittent") else "dim"
            pygame.draw.rect(ui.surface, ui.color(color), (inner.x, inner.y, t.pad // 2, inner.h))
            tw = t.font("small").size(c.code)[0] + t.pad * 2
            tr = pygame.Rect(inner.right - tw - t.pad, inner.y + inner.h * .34 - t.touch * .2, tw, t.touch * .4)
            ui.fill(tr, "panel2", tr.h // 2)
            ui.text(c.code, tr.center, "small", "dim", align="center")
            ui.text(c.text or c.code, (inner.x + t.pad * 1.5, inner.y + inner.h * .34), "body", "text",
                    max_w=tr.x - inner.x - t.pad * 3)
            sub = c.state + (" · snapshot read" if c.code in m.snapshots else "")
            ui.text(sub, (inner.x + t.pad * 1.5, inner.y + inner.h * .74), "small", "dim", max_w=inner.w - 2 * t.pad)

        self.view.draw(ui, area, len(codes), round(t.row * 1.2), draw_row, self.details)


class ScanPage(Screen):
    """Scan the car; then one row per module, worst first. Select opens the module."""
    title = "Scan"

    def __init__(self, app):
        super().__init__(app)
        self.view = ListView()
        self.targets = Targets()
        self.parent = None

    def _modules(self):
        r = self.ctx.car_report
        return list(r.modules) if r is not None else []

    def softkeys(self):
        ctx = self.ctx
        can = ctx.can_transmit and not ctx.busy
        scanning = ctx.car is not None and bool(ctx.busy) and ctx.car_report is None
        has = bool(self._modules())
        old = ctx.car is not None and bool(ctx.car.old_line)    # before CAN: nothing more to find
        return [SoftKey("Stop", ctx.car_stop) if scanning else SoftKey("Scan", lambda: ctx.car_scan(False),
                                                                        enabled=can),
                SoftKey("Full scan", lambda: ctx.car_scan(True), enabled=can and not old),
                SoftKey("Clear all...", self.clear_all, enabled=can and has),
                SoftKey("More...", self.more)]

    def softkeys5(self):
        return (list(self.softkeys()) + [None] * 4)[:4] + [log_key(self.ctx)]

    def more(self):
        from .base import choose

        def pick(what):
            if what == "steps":
                self.steps()
            elif what == "save":
                self.ctx.car_save()
            elif what == "vehicle":
                self.vehicle()
            elif what == "extended":
                self.extended()
            elif what == "unconfirmed":
                self.unconfirmed()
            elif what == "listen":
                self.listen()
            elif what == "forget":
                self.ctx.car_forget()
        opts = [("Every step the scan took", "steps"), ("About the vehicle", "vehicle"),
                ("Extended live data...", "extended"), ("OBDb values still being checked...", "unconfirmed")]
        from ...core import car_bus
        if self.ctx.car is not None and car_bus.pick(self.ctx.car.report.vin_info) is not None:
            opts.append(("What this car broadcasts by itself...", "listen"))
        if self.ctx.car_report is not None:
            opts.append(("Save the report", "save"))
        if self.ctx.obd_streamer is not None and self.ctx.obd_streamer.not_asked():
            opts.append(("Forget what this car refused (ask everything again)", "forget"))
        choose(self.app, "Scan", opts, None, pick)

    def extended(self):
        """Which OBDb signalset gives the maker's own values in Live (by the car's make, one picked,
        or off)."""
        from .base import choose
        cur = self.ctx.settings.get("car.extended") or ""
        choose(self.app, "Extended live data", self.ctx.car_extended_options(), cur, self.ctx.car_set_extended)

    def unconfirmed(self):
        """Whether Live also shows the OBDb values still being checked for this car's year (marked ?)."""
        from .base import choose
        cur = bool(self.ctx.settings.get("car.extended_unconfirmed"))
        choose(self.app, "OBDb values still being checked", [("Leave them out", False), ("Show them, marked ?", True)],
               cur, self.ctx.car_set_unconfirmed)

    def listen(self):
        """Whether Live also shows what a known model broadcasts (``core.car_bus``)."""
        from .base import choose
        choose(self.app, "Values the car broadcasts",
               [("Show them (heard between questions)", True), ("Leave them out", False)],
               bool(self.ctx.settings.get("car.listen")), self.ctx.car_set_listen)

    def steps(self):
        lines = [s.line() for s in self.ctx.car_steps] or ["Nothing yet."]
        st = self.ctx.obd_streamer
        if st is not None:                  # extended values the car refused or doesn't answer, in Live
            lines += [f"   {line}" for line in st.not_asked_lines()]
        self.app.push(InfoDialog(self.app, "What the scan did", lines, keep=True))

    def vehicle(self):
        r = self.ctx.car_report
        if r is None:
            return
        lines = [f"Vehicle: {r.vehicle()}"]
        if r.vin:
            lines.append(f"VIN: {r.vin}")
        if r.vin_info is not None and r.vin_info.manufacturer:
            lines.append(f"Made by: {r.vin_info.manufacturer}")
        if r.vin_info is not None:
            lines += r.vin_info.notes()
        lines += [f"OBD-II: {r.obd or 'no answer'}", f"Vehicle library: {r.maker or 'none for this make'}",
                  f"Addresses asked: {r.asked}" + (" (full scan)" if r.full else "")]
        if r.extended or r.extended_why:
            lines.append(f"Extended live data: {r.extended or 'none'}"
                         + (f" ({r.extended_why})" if r.extended_why else ""))
        lines += [f"Not done: {g}" for g in r.gaps]
        ctx = self.ctx
        client = ctx.obd_client
        if client is None or not client.available or not r.obd:
            self.app.push(InfoDialog(self.app, "The vehicle", lines))
            return

        def show(by_ecu):
            # Mode 09 from each module: calibration IDs, CVNs, ECU name, in-use counters (a read).
            out = list(lines)
            for ecu, rows in by_ecu.items():
                rows = [(n, v) for n, v in rows if not n.startswith("VIN")]
                if rows:
                    out += ["", ctx.obd_label(ecu)] + info_lines(rows)
            self.app.push(InfoDialog(self.app, "The vehicle", out))
        ctx.run_job("Reading the vehicle info", client.read_info_by_ecu, show, expect=2.0)

    def clear_all(self):
        def done(results):
            lines = [f"{where}: " + ("cleared" if ok else f"not cleared ({msg})")
                     for where, (ok, msg) in results.items()]
            left = self.ctx.car_report.code_count() if self.ctx.car_report else 0
            lines += ["", f"{left} code(s) still there: those faults may still be present." if left else
                      "No codes now."]
            for line in lines[:-2]:
                self.ctx.car_steps.append(carscan.Step(0, carscan.DONE, f"Clear {line}"))
            self.app.push(InfoDialog(self.app, "Clear all codes", lines))
        confirm(self.app, "Clear all trouble codes?", carscan.CLEAR_ALL_WARNING, "Clear",
                lambda: self.ctx.car_clear_all(done))

    def open(self, i):
        mods = self._modules()
        if 0 <= i < len(mods):
            self.app.push(ModulePage(self.app, mods[i]))

    def on_action(self, action, n=1):
        mods = self._modules()
        if not mods:
            return self.targets.on_action(action, n)
        if action in (inp.UP, inp.DOWN, inp.ROTATE):
            self.view.move(n if action == inp.ROTATE else (-1 if action == inp.UP else 1), len(mods))
        elif action == inp.SELECT:
            self.open(self.view.focus)
        else:
            return False
        return True

    def _connect(self):
        self.ctx.auto_connect()
        if self.parent is not None:
            self.parent.show_page(ConnectPage)

    def draw(self, ui, rect):
        t = ui.theme
        ctx = self.ctx
        self.targets.begin()
        if not ctx.live:
            empty_state(ui, rect, "Not connected", "Plug into the car's diagnostic socket and connect.", "Connect",
                        self._connect, icon=icons.icon_car, targets=self.targets)
            self.targets.end(ui)
            return
        if ctx.protocol != profiles.OBD2:
            empty_state(ui, rect, "Connected to a machine", "The Car tile scans cars and light trucks: "
                        "disconnect, then connect to the car here.", icon=icons.icon_car)
            return
        r = ctx.car_report
        if r is None:
            if ctx.busy and ctx.car is not None:
                card = progress_card(ui, pygame.Rect(rect.x + t.pad, rect.y + t.pad, rect.w - 2 * t.pad,
                                                     round(t.touch * 2)), ctx)
                done, total = ctx.car.progress
                y = card.bottom + t.pad
                if total:
                    ui.text(f"{done} of {total} addresses asked", (rect.x + t.pad * 2, y + t.touch * .3), "small",
                            "dim")
                    y += round(t.touch * .6)
                lh = t.font("small").get_linesize() + 2
                shown = max(1, int((rect.bottom - y) // lh))
                for s in ctx.car_steps[-shown:]:
                    ui.text(s.line(), (rect.x + t.pad * 2, y + lh / 2), "small",
                            "warn" if s.kind == carscan.WARN else "text", max_w=rect.w - 4 * t.pad)
                    y += lh
                return
            empty_state(ui, rect, "Scan the car", "Finds every module it can reach (engine, ABS, airbags, body "
                        "...), says what each is and reads its codes. Reads only: nothing is changed.", "Scan",
                        lambda: ctx.car_scan(False), icon=icons.icon_car, targets=self.targets)
            self.targets.end(ui)
            return
        y = rect.y + t.touch * .4
        ui.text(r.vehicle() + (f" · {r.vin}" if r.vin else ""), (rect.x + t.pad, y), "body", "text",
                max_w=rect.w - 2 * t.pad)
        y += t.touch * .55
        n = r.code_count()
        line = f"{len(r.modules)} module(s), {n} code(s)" + (" · stopped early" if r.stopped else "") + \
            (f" · {ctx.car.old_line}" if ctx.car is not None and ctx.car.old_line else
             "" if r.full else " · quick scan (Full scan asks every address)")
        ui.text(line, (rect.x + t.pad, y), "small", "bad" if n else "dim", max_w=rect.w - 2 * t.pad)
        top = round(y + t.touch * .45)
        area = pygame.Rect(rect.x, top, rect.w, rect.bottom - top)
        mods = self._modules()
        if not mods:
            empty_state(ui, area, "No module answered", "Is the key on? Is the adapter pushed fully into the "
                        "socket? More... > Every step says what was tried.")
            return

        def draw_row(ui, i, r_, focused):
            m = mods[i]
            inner = r_.inflate(-t.pad // 2, -t.pad // 3)
            ui.panel(inner, "panel", t.radius)
            if focused:
                ui.fill(inner, "focus", t.radius, max(2, t.pad // 3))
            active = m.active_codes()
            color = "bad" if any(c.state == "Active" for c in active) else "warn" if active else \
                "dim" if m.codes is None else "ok"
            pygame.draw.rect(ui.surface, ui.color(color), (inner.x, inner.y, t.pad // 2, inner.h))
            tag = "?" if m.codes is None else str(len(active)) if active else "OK"
            tw = t.font("small").size(tag)[0] + t.pad * 2
            tr = pygame.Rect(inner.right - tw - t.pad, inner.y + inner.h * .34 - t.touch * .2, tw, t.touch * .4)
            ui.fill(tr, "panel2", tr.h // 2)
            ui.text(tag, tr.center, "small", "bad" if active else "dim", align="center")
            ui.text(m.title(), (inner.x + t.pad * 1.5, inner.y + inner.h * .34), "body", "text",
                    max_w=tr.x - inner.x - t.pad * 3)
            sub = f"{m.where_both()} · {(m.protocol or '?').upper()}" + (f" · {m.name}" if m.name else "")
            if active:
                sub += " · " + ", ".join(c.code for c in active[:3]) + (" …" if len(active) > 3 else "")
            ui.text(sub, (inner.x + t.pad * 1.5, inner.y + inner.h * .74), "small", "dim", max_w=inner.w - 2 * t.pad)

        self.view.draw(ui, area, len(mods), round(t.row * 1.2), draw_row, self.open)


class TestsPage(CodesPage):
    """The car's special functions in one place: readiness, Mode 06 test results and the K-line deep
    probes (each says what it does, and the probes confirm first). Reads only."""
    title = "Tests"
    ITEMS = [("Ready for an emissions test?", "Whether every self-test has finished and the light is off",
              "readiness"),
             ("Test results", "Each self-test's last value against its limits (Mode 06), failures first",
              "test_results"),
             ("Deep probe", "Older K-line vehicles: what else answers. About 2 min", "kline_probe"),
             ("Deep probe + full scan", "ENGINE OFF only: asks every address. Up to 8 min", "kline_full"),
             ("Read the values the last full scan found", "About 1 min", "kline_values")]

    def kline_full(self):
        self.kline_probe(full=True)

    def softkeys(self):
        return [SoftKey("Run", lambda: self.run(self.view.focus), enabled=self._ready())]

    def softkeys5(self):
        return (list(self.softkeys()) + [None] * 4)[:4] + [log_key(self.ctx)]

    def _ready(self) -> bool:
        ctx = self.ctx
        return bool(ctx.live) and ctx.protocol == profiles.OBD2 and not ctx.busy

    def refusal(self, i) -> str:
        """Why row ``i`` can't run on this vehicle ('' : it can). The deep probes are for K-line cars."""
        if self.ITEMS[i][2].startswith("kline") and self.ctx.live:
            return self.ctx.kline_probe_refusal() or ""
        return ""

    def run(self, i):
        if not (0 <= i < len(self.ITEMS) and self._ready()):
            return
        why = self.refusal(i)
        if why:
            self.ctx.toast(why)
            return
        getattr(self, self.ITEMS[i][2])()

    def on_action(self, action, n=1):
        if not self.ctx.live:
            return self.targets.on_action(action, n)
        if action in (inp.UP, inp.DOWN, inp.ROTATE):
            self.view.move(n if action == inp.ROTATE else (-1 if action == inp.UP else 1), len(self.ITEMS))
        elif action == inp.SELECT:
            self.run(self.view.focus)
        else:
            return False
        return True

    def draw(self, ui, rect):
        t = ui.theme
        ctx = self.ctx
        self.targets.begin()
        if not ctx.live:
            empty_state(ui, rect, "Not connected", "Connect to the car first (Connect page).",
                        icon=icons.icon_tests, targets=self.targets)
            self.targets.end(ui)
            return

        def draw_row(ui, i, r, focused):
            name, what, _fn = self.ITEMS[i]
            why = self.refusal(i)               # greyed out, saying why, rather than looking runnable
            inner = r.inflate(-t.pad // 2, -t.pad // 3)
            ui.panel(inner, "panel", t.radius)
            if focused:
                ui.fill(inner, "focus", t.radius, max(2, t.pad // 3))
            ui.text(name, (inner.x + t.pad * 1.5, inner.y + inner.h * .34), "body", "dim" if why else "text",
                    max_w=inner.w - 3 * t.pad)
            ui.text(why or what, (inner.x + t.pad * 1.5, inner.y + inner.h * .74), "small", "dim",
                    max_w=inner.w - 3 * t.pad)
        self.view.draw(ui, rect, len(self.ITEMS), round(t.row * 1.2), draw_row, self.run)


class CarScreen(CanScreen):
    HAS_TESTS = True            # Codes > More leaves the special functions to the Tests page
    PAGES = [(ConnectPage, "Connect", icons.icon_connect), (ScanPage, "Scan", icons.icon_modules),
             (CodesPage, "Codes", icons.icon_codes), (LivePage, "Live", icons.icon_live),
             (TestsPage, "Tests", icons.icon_tests), (LogScreen, "Log", icons.icon_log)]

    def __init__(self, app):
        super().__init__(app)
        self.index = 1 if self.ctx.live else 0

    @property
    def title(self) -> str:
        return f"Car · {self.page.title}"

    def on_enter(self):
        ctx = self.ctx
        if ctx.connection is None and ctx.protocol != profiles.OBD2:
            # the Car tile talks to cars: the OBD-II profile, said out loud (System > Profile changes it)
            ctx.apply_profile(profiles.GENERIC[profiles.OBD2])
            ctx.toast("Car: the OBD-II profile is picked")
        super().on_enter()
