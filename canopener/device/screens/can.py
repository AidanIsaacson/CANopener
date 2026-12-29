"""The CAN mode: connection, fault codes, live data, the bus, and the data log, as pages on a
left rail. Left / right on the d-pad changes page; the encoder moves within it.

Everything works for J1939 machines and OBD-II cars (the active profile decides). It reads,
except for clearing codes (J1939 DM11 / DM3, OBD-II Mode 04), which says what it changes and
asks first with No as the default, and never runs in listen-only.
"""

import time

import pygame

from ...core import canopen, j1939_clear, profiles, roster
from ...core.obd import fold_codes
from ...j1939.addresses import sa_name
from ...obd import codebook, describe_dtc, pids_for_dtc, readiness
from .. import input as inp
from .. import ui as icons
from ..context import bitrate_label
from ..ui import ListView
from .base import InfoDialog, Screen, SoftKey, Targets, choose, confirm, empty_state, log_key, progress_card
from .connect import LAMPS, ConnectPage, lamp_status
from .live import LivePage
from .log import LogScreen


def status(ctx) -> str:
    """Under the CAN tile on Home: what it's connected to, in a few words."""
    if ctx.finding:
        return "Listening..."
    if ctx.connection is None:
        return "Ready to connect" if ctx.adapter.level in ("ok", "sim") else "Not connected"
    bits = [ctx.machine_text()]
    if ctx.bitrate:
        bits.append(bitrate_label(ctx.bitrate))
    if ctx.bus.level not in ("ok", "idle"):
        bits.append(ctx.bus.text.replace("Bus: ", ""))
    return " · ".join(bits)


def badge(ctx):
    """The CAN tile's corner: how many codes the last read found (None: nothing to say)."""
    n = ctx.code_count() if ctx.connection is not None else None
    if n is None or ctx.codes_unsure:
        return None
    return (str(n), "bad") if n else ("", "ok")        # "": a tick


def book_lines(code: str, title: str = "") -> list[str]:
    """What the code book says about an OBD-II code: what it means, the causes, what you may notice.
    ``title``: shown above already, so not said twice."""
    h = codebook.help_for(code)
    if h is None:
        return ["", "No description in the code book: a maker's own code, or not a standard one. The "
                "maker's service information has it."]
    lines = []
    if h.description and h.description != title:
        lines += ["", h.description]
    if h.causes:
        lines += ["", "Common causes:"] + [f"- {c}" + (f" ({how})" if how else "") for c, how in h.causes]
    if h.symptoms:
        lines += ["", "What you may notice:"] + [f"- {s}" for s in h.symptoms]
    if h.related:
        lines += ["", "Related codes: " + ", ".join(h.related)]
    return lines + ["", "From the obdex code book (CC0): a general guide; the maker's service information has "
                    "the last word."]


def kinds_text(kinds: tuple) -> str:
    """'Stored', 'Pending (not confirmed yet)', or 'Stored, pending' for a code listed as both."""
    if len(kinds) == 1:
        return KINDS.get(kinds[0], kinds[0])
    return ", ".join(kinds).capitalize()




# ----------------------------------------------------------------------------
CLEAR_KINDS = [(j1939_clear.ACTIVE, "Active codes (DM11)"), (j1939_clear.STORED, "Stored codes (DM3)"),
               (j1939_clear.BOTH, "Active and stored")]


class CodesPage(Screen):
    title = "Codes"

    def __init__(self, app):
        super().__init__(app)
        self.view = ListView()
        self.items: list = []
        self.targets = Targets()        # the empty states' buttons
        self.parent = None

    @property
    def obd(self) -> bool:
        return self.ctx.protocol == profiles.OBD2

    def _items(self):
        ctx = self.ctx
        if self.obd:
            return [("obd", ecu, kinds, code) for ecu, code, kinds in fold_codes(ctx.obd_codes)]
        r = ctx.result
        out = [] if r is None else [("j1939", row) for row in r.rows] + [("canopen", c) for c in r.canopen]
        if ctx.second is not None:          # heard on the watched port (its own DM1 / EMCY): marked with it
            port = ctx.second_port.label if ctx.second_port is not None else "CAN 2"
            rows, cos = ctx.second_codes()
            out += [("j1939", row, port) for row in rows] + [("canopen", c, port) for c in cos]
        return out

    def focused(self):
        return self.items[self.view.focus] if 0 <= self.view.focus < len(self.items) else None

    def _has_live(self, item) -> bool:
        if item is None or _heard(item):     # (a code heard on the watched port: its values aren't linked)
            return False
        if item[0] == "obd":
            return bool(pids_for_dtc(item[3]))
        from ...core import code_live, profiles
        return code_live.can_show(self._code(item), profiles.active())

    @staticmethod
    def _code(item):
        """A J1939 or CANopen row as a ``core.code_live.Code``."""
        from ...core.code_live import Code
        if item[0] == "canopen":
            return Code(node=item[1].node, emcy=item[1].code)
        r = item[1]
        return Code(spn=r.spn, fmi=r.fmi, sa=r.sa)

    def _more_key(self, can: bool):
        """More...: the Car tile's checks are on its Tests page, so there it's only there for the
        note about a machine that answers almost nothing (``obd_thin``)."""
        if self.obd and getattr(self.parent, "HAS_TESTS", False) and not self.ctx.obd_thin:
            return None
        return SoftKey("More...", self.more_obd if self.obd else self.more, enabled=can)

    def _clear_key(self, can: bool):
        if self.obd:
            return SoftKey("Clear...", self.clear_obd, enabled=can and self.ctx.can_transmit)
        return SoftKey("Clear...", self.clear_j1939, enabled=can)       # says why in listen-only

    def softkeys(self):
        ctx = self.ctx
        can = ctx.live and not ctx.busy
        live = SoftKey("Live data", self.show_live, enabled=self._has_live(self.focused()))
        read = SoftKey("Read again", (lambda: ctx.read_codes()) if self.obd else (lambda: ctx.read_codes("full")),
                       enabled=can)
        return [read, self._more_key(can), self._clear_key(can), live]

    def softkeys5(self):
        """Five buttons: More... on 3 and Clear... on 4 on both tiles, the log on 5 (only the codes
        on now, or only the history, are in More...)."""
        ctx = self.ctx
        can = ctx.live and not ctx.busy
        read, _more, _clear, live = self.softkeys()
        return [read, live, self._more_key(can), self._clear_key(can), log_key(ctx)]

    def more(self):
        def pick(what):
            if what == "full":
                self.ctx.read_codes("full")
            elif what == "clear":
                self.clear_j1939()
            elif what == "dpf":
                self.app.push(DpfPage(self.app))
        def pick2(what):
            if what in ("active", "stored"):
                self.ctx.read_codes(what)
            else:
                pick(what)
        choose(self.app, "Codes", [("Read everything again (codes, emissions, readiness)", "full"),
                                   ("Only the codes on now (active)", "active"),
                                   ("Only the history (stored)", "stored"),
                                   ("Clear codes...", "clear")]
               + ([("DPF and regeneration", "dpf")] if profiles.speaks_j1939() else []), None, pick2)

    def more_obd(self):
        def pick(what):
            if what == "ready":
                self.readiness()
            elif what == "tests":
                self.test_results()
            elif what in ("kline", "kline-full"):
                self.kline_probe(full=what == "kline-full")
            elif what == "kline-values":
                self.kline_values()
            elif what == "thin":
                from ...core.obd import THIN_NOTE
                self.app.push(InfoDialog(self.app, "No codes, but is that right?", [THIN_NOTE]))
        thin = [("Why 'no codes' may be wrong on this machine", "thin")] if self.ctx.obd_thin else []
        if getattr(self.parent, "HAS_TESTS", False):     # the Car tile: the rest is on its Tests page
            choose(self.app, "Codes", thin, None, pick)
            return
        opts = thin + [
            ("Ready for an emissions test?", "ready"),
            ("Test results: each self-test against its limits", "tests"),
            ("Deep probe (older K-line vehicles): what else answers? 2 min", "kline"),
            ("Deep probe + full scan (ENGINE OFF only): up to 8 min", "kline-full"),
            ("Read the values the last full scan found: 1 min", "kline-values")]
        choose(self.app, "Codes", opts, None, pick)

    def kline_values(self):
        from ...can.kline_probe import WARNING_VALUES
        ctx = self.ctx
        why = ctx.kline_probe_refusal() or ("" if ctx.kline_plan() else
                                            "No saved deep probe with a full scan on this unit yet.")
        if why:
            self.app.push(InfoDialog(self.app, "Read values", [why]))
            return
        confirm(self.app, "Read the known values?", WARNING_VALUES, "Read",
                lambda: ctx.kline_values(then=lambda title, lines: self.app.push(InfoDialog(self.app, title, lines))),
                danger=False)

    def readiness(self):
        """Whether the car's self-tests have finished (Mode 01 PID 01), in words. A read."""
        ctx = self.ctx
        if ctx.obd_client is None or not ctx.obd_client.available:
            ctx.toast("Reading readiness needs a connection that can transmit (not listen-only)")
            return

        def show(by_ecu):
            """The vehicle's answer first (a transmission alone isn't 'ready' with the engine's light
            on), then each module's light and self-tests, what isn't finished in red."""
            if not by_ecu:
                lines = ["No module answered. Is the key on?"]
            else:
                words, ready = readiness.verdict(list(by_ecu.values()))
                lines = [(words, "ok" if ready else "bad")]
                for ecu, s in by_ecu.items():
                    lines += [""] + ([ctx.obd_label(ecu)] if len(by_ecu) > 1 else [])
                    lines += [text if fine else (text, "bad") for text, fine in readiness.module_lines(s)]
            self.app.push(InfoDialog(self.app, "Ready for an emissions test?", lines, keep=True))
        ctx.run_job("Reading readiness", ctx.obd_client.read_readiness, show, expect=1.0)

    def test_results(self):
        """Mode 06: each monitor's last test value against its limits, failures first. A read."""
        ctx = self.ctx
        if ctx.obd_client is None or not ctx.obd_client.available:
            ctx.toast("Reading test results needs a connection that can transmit (not listen-only)")
            return

        def show(results):
            fails = [(e, t) for e, t in results if not t.passed]
            lines = [f"{len(results)} test(s), {len(fails)} outside their limits" if results else
                     "No test results reported (they fill in as the self-tests run while driving)."]
            for ecu, t in fails + [(e, t) for e, t in results if t.passed]:
                v = f"{t.value:g} {t.unit}".strip()
                line = (f"{'FAIL' if not t.passed else 'ok'}  {ctx.obd_label(ecu)} {t.monitor}: {t.test}: "
                        f"{v} (limits {t.minimum:g} to {t.maximum:g})")
                lines.append(line if t.passed else (line, "bad"))          # failures in red
            self.app.push(InfoDialog(self.app, "Test results", lines, keep=True))
        ctx.run_job("Reading test results", ctx.obd_client.read_test_results, show, expect=3.0)

    def kline_probe(self, full: bool = False):
        """The read-only K-line deep probe: says what it does first, since it takes a while."""
        from ...can.kline_probe import WARNING, WARNING_FULL
        ctx = self.ctx
        why = ctx.kline_probe_refusal()
        if why:
            self.app.push(InfoDialog(self.app, "Deep probe", [why]))
            return
        confirm(self.app, "Run the full scan? ENGINE OFF" if full else "Run the deep probe?",
                WARNING_FULL if full else WARNING, "Run",
                lambda: ctx.kline_probe(then=lambda title, lines: self.app.push(InfoDialog(self.app, title, lines)),
                                        full=full),
                danger=full)

    def _show_cleared(self, lines, ok):
        self.app.push(InfoDialog(self.app, "Codes cleared" if ok else "Clear codes: check the answers", lines,
                                 keep=True))

    def clear_j1939(self):
        """Pick what to clear (and where), confirm (default No), clear, read back."""
        ctx = self.ctx
        if not ctx.can_transmit:
            ctx.toast("Clearing codes has to transmit: connect without listen-only")
            return
        if profiles.speaks_canopen() and not profiles.speaks_j1939():
            self.clear_canopen()
            return
        opts = [(f"{label}, every module", (which, j1939_clear.GLOBAL_SA)) for which, label in CLEAR_KINDS]
        item = self.focused()
        if item is not None and item[0] == "j1939" and not _heard(item):     # (not one heard on the watched port)
            sa = item[1].sa
            opts += [(f"{label}, {sa_name(sa)} only", (which, sa)) for which, label in CLEAR_KINDS]

        def go(choice):
            which, da = choice
            confirm(self.app, "Clear codes?", j1939_clear.warning(which, da), "Clear",
                    lambda: ctx.clear_j1939(which, da, then=self._show_cleared))
        choose(self.app, "Clear which codes?", opts, None, go)

    def clear_canopen(self):
        """CANopen: clear a node's stored error history (its documented clear, else 0x1003 sub 0 = 0),
        confirmed first."""
        ctx = self.ctx
        r = ctx.result
        stored = sorted({c.node for c in (r.canopen if r else []) if c.status == "Stored"})
        if not stored:
            ctx.toast("No error history read yet: press Stored first")
            return
        item = self.focused()
        opts = [(f"Error history, every node with codes ({len(stored)})", stored)]
        if item is not None and item[0] == "canopen" and not _heard(item) and item[1].node in stored:
            opts.append((f"Error history, {canopen.source_name(item[1].src)} only", [item[1].node]))

        def go(nodes):
            text = canopen.warning_clear_nodes(nodes)
            confirm(self.app, "Clear the error history?", text, "Clear",
                    lambda: ctx.clear_canopen(nodes, then=self._show_cleared))
        choose(self.app, "Clear which codes?", opts, None, go)

    def clear_obd(self):
        from ...core.obd import CLEAR_WARNING
        confirm(self.app, "Clear trouble codes?", CLEAR_WARNING, "Clear",
                lambda: self.ctx.clear_obd(then=self._show_cleared))

    def show_live(self):
        item = self.focused()
        if not self._has_live(item):
            return
        ctx = self.ctx
        if item[0] == "obd":
            ctx.focus_pids = list(pids_for_dtc(item[3]))    # Live streams everything, these first
        else:
            ctx.focus_code = self._code(item)       # the code's own value and the ones that go with it
        self.parent.show_page(LivePage)

    def details(self, i):
        """One code, plain words first: what, how, where, how often, then the code itself."""
        item = self.items[i]
        where = f"{item[2]}, the watched port (heard, not asked): " if _heard(item) else ""
        if item[0] == "obd":
            _, ecu, kinds, code = item
            title = describe_dtc(code) or code
            lines = [f"Status: {kinds_text(kinds)}", f"Module: {self.ctx.obd_label(ecu)}",
                     *book_lines(code, title), "", f"Code: {code}"]
        elif item[0] == "canopen":
            c = item[1]
            title = c.text
            lines = [f"Status: {c.status}", f"Node: {where}{canopen.source_name(c.src)}"]
            if c.register_text:
                lines.append(f"Error register: {c.register_text}")
            if c.machine_log:
                lines.append("From the machine's own log, kept by this display, in the machine maker's numbers")
            if c.detail:
                lines += [x[0].upper() + x[1:] for x in c.detail.split("; ")]
            if c.how_often:
                lines.append(f"Happened: {c.how_often}")
            if c.own_log:
                lines.append(f"Latest in this controller's own log: {c.own_log}")
            if c.maker_bytes:
                lines.append(f"Maker's extra bytes: {c.extra_text}")
            if c.status != "Stored":
                lines.append(f"Seen {c.seen}x, last {time.strftime('%H:%M:%S', time.localtime(c.last))}")
            lines += ["", f"Code: {c.label}" + ("" if c.label.startswith("EMCY") else f" (EMCY {c.code:04X})")]
        else:
            r = item[1]
            title = r.spn_text
            lines = [f"What's wrong: {r.fmi_text}", f"Status: {r.status}",
                     f"Module: {where}{sa_name(r.sa, with_hex=False)}", f"Happened: {_times(r.oc_text)}"]
            lit = [label for key, label, _ in LAMPS if getattr(r.lamps, key).on]
            lines.append("Lamps on: " + (", ".join(lit) if lit else "none"))
            lines += [f"Last seen {time.strftime('%H:%M:%S', time.localtime(r.last))}", "",
                      f"Code: SPN {r.spn_label} FMI {r.fmi} (module {r.sa:02X})"]
        keys = [None, None, SoftKey("Live data", lambda: (self.app.pop(), self.show_live()))] \
            if self._has_live(item) else []
        if item[0] == "obd":                    # what was happening when it set (the freeze frame)
            def show(got):
                self.app.push(InfoDialog(self.app, f"{code}: snapshot", got))
            snap = SoftKey("Snapshot", lambda: self.ctx.obd_snapshot(ecu, code, show))
            keys = [None, snap] + keys[2:]
        self.app.push(InfoDialog(self.app, title, lines, keys))

    def on_action(self, action, n=1):
        if not self.items:
            return self.targets.on_action(action, n)
        if action in (inp.UP, inp.DOWN, inp.ROTATE):
            self.view.move(n if action == inp.ROTATE else (-1 if action == inp.UP else 1), len(self.items))
        elif action == inp.SELECT and self.items:
            self.details(self.view.focus)
        else:
            return False
        return True

    def _header(self, ui, rect) -> int:
        """Above the list: the lamps on the dashboard, and what the last read found (beside them
        when there's room, under them when not). Returns its height."""
        t, ctx = ui.theme, self.ctx
        y = rect.y
        h = round(t.touch * .75)
        x = rect.x + t.pad
        if not self.obd and profiles.speaks_j1939() and ctx.session is not None:
            lamps = lamp_status(ctx)
            f = t.font("small")
            for key, label, color in LAMPS:
                cw = f.size(label)[0] + t.pad * 3
                ui.chip(pygame.Rect(x, y + t.pad // 3, cw, h - t.pad * .66), label, lamps[key], color)
                x += cw + t.pad // 2
            x += t.pad
        n = ctx.code_count()
        text, color = "", "dim"
        if ctx.busy:
            text, color = f"{ctx.busy}…", "accent"
        elif n is not None and ctx.codes_read_at:
            text = f"Read {time.strftime('%H:%M', time.localtime(ctx.codes_read_at))} · {self._summary()}"
        if text:
            need = t.font("body").size(text)[0] + t.pad * 4
            if x > rect.x + t.pad and rect.right - x < need:       # no room beside the lamps: a line of its own
                y += h
                x = rect.x + t.pad
            if ctx.busy:
                ui.spinner((x + t.pad, y + h / 2), t.touch * .16)
                x += t.pad * 3
            ui.text(text, (x, y + h / 2), "body", color, max_w=rect.right - x - t.pad)
        y += h
        r = ctx.roster
        if not self.obd and r is not None and r.problems:   # a bare 'communication error' rarely names the module
            ui.text(r.summary() + " (Bus page)", (rect.x + t.pad, y + t.touch * .3), "body", "bad",
                    max_w=rect.w - 2 * t.pad)
            y += round(t.touch * .6)
        more = self._scan_only() if self.obd else None
        if more:
            ui.text(more, (rect.x + t.pad, y + t.touch * .3), "body", "warn", max_w=rect.w - 2 * t.pad)
            y += round(t.touch * .6)
        return y - rect.y

    def _scan_only(self) -> str:
        """The codes a car scan found that this list (the OBD-II modes) doesn't have: ABS, airbags,
        body ... only answer the scan's own questions, so say where they are."""
        r = self.ctx.car_report
        if r is None:
            return ""
        here = {code for _, code, _ in fold_codes(self.ctx.obd_codes)}
        where, n = [], 0
        for m in r.modules:
            new = {c.base for c in m.active_codes()} - here
            if new:
                n += len(new)
                where.append(m.title())
        if not n:
            return ""
        return f"The scan also found {n} code{'s' * (n != 1)} in {', '.join(where)}: Scan page"

    def _summary(self) -> str:
        ctx = self.ctx
        if self.obd:
            kinds = {}
            for _, _, ks in fold_codes(ctx.obd_codes):
                text = " and ".join(ks)
                kinds[text] = kinds.get(text, 0) + 1
            mods = len(ctx.obd_codes or {})
            bits = [f"{v} {k}" for k, v in kinds.items() if v]
            return (", ".join(bits) or "no codes") + f" · {mods} module{'s' * (mods != 1)} answered"
        res = ctx.result
        watched = ""
        if ctx.second is not None:              # the watched port's own broadcasts
            heard = sum(len(x) for x in ctx.second_codes())
            port = ctx.second_port.label if ctx.second_port is not None else "CAN 2"
            watched = f"{port}: {heard} heard" if heard else f"{port}: none heard"
        if res is None:
            return watched
        active = res.active_count
        other = res.code_count - active
        bits = ([f"{active} active"] if active else []) + ([f"{other} stored"] if other else [])
        extra = " · listen-only: only what the machine sends by itself" if res.listen_only else ""
        found = ", ".join(bits) or ("none seen" if res.unsure else "no codes")
        return found + extra + (f" · {watched}" if watched else "")

    def draw(self, ui, rect):
        t = ui.theme
        ctx = self.ctx
        self.targets.begin()
        ctx.maybe_auto_read()
        self.items = self._items()
        if not ctx.live:
            empty_state(ui, rect, "Not connected", "Connect to read the machine's codes.", "Connect",
                        self._connect, icon=icons.icon_codes, targets=self.targets)
            self.targets.end(ui)
            return
        top = rect.y + self._header(ui, rect)
        area = pygame.Rect(rect.x, top, rect.w, rect.bottom - top)
        if not self.items:
            if ctx.busy:
                progress_card(ui, pygame.Rect(area.x + t.pad, area.y + t.pad, area.w - 2 * t.pad,
                                              round(t.touch * 2)), ctx)
            elif ctx.code_count() is None:
                empty_state(ui, area, "Codes not read yet", "", "Read codes",
                            lambda: ctx.read_codes() if self.obd else ctx.read_codes("full"),
                            icon=icons.icon_codes, targets=self.targets)
            elif ctx.codes_unsure:          # silence isn't "no codes": say what happened and what to try
                auto = not self.obd and ctx.auto_result is not None and ctx.can_transmit
                empty_state(ui, area, "Codes not known", ctx.codes_unsure + (
                    " Auto (Connect page) finds the modules and asks them." if auto or not self.obd else
                    " Is the key on?"), "Read again",
                            lambda: ctx.read_codes() if self.obd else ctx.read_codes("full"),
                            icon=icons.icon_codes, targets=self.targets)
            else:
                note = ""
                if self.obd and ctx.obd_thin:
                    note = "Some modules here say very little: More... says why 'no codes' may not be the whole story."
                empty_state(ui, area, "No codes", note, icon=_tick, level="ok")
            self.targets.end(ui)
            return

        def draw_row(ui, i, r, focused):
            item = self.items[i]
            inner = r.inflate(-t.pad // 2, -t.pad // 3)
            ui.panel(inner, "panel", t.radius)
            if focused:
                ui.fill(inner, "focus", t.radius, max(2, t.pad // 3))
            where = f"{item[2]} (heard) · " if _heard(item) else ""
            if item[0] == "obd":
                _, ecu, kinds, code = item
                head, sub, tag = describe_dtc(code) or code, f"{kinds_text(kinds)} · {ctx.obd_label(ecu)}", code
                color = "warn" if kinds == ("pending",) else "bad"
            elif item[0] == "canopen":
                c = item[1]
                extra = f" · extra {c.extra_text}" if c.maker_bytes else ""
                extra += f" · {c.how_often}" if c.how_often else ""
                extra += f" · own log: {c.own_log}" if c.own_log else ""
                extra += " · read earlier, it doesn't answer now" if c.earlier else ""
                head, sub, tag = c.text, f"{c.status} · {where}{canopen.source_name(c.src)}{extra}", c.label
                color = "bad" if c.status == "Active" else "warn"
            else:
                row = item[1]
                head = row.spn_text
                sub = (f"{row.fmi_text} · {row.status} · {where}{sa_name(row.sa, with_hex=False)} · "
                       f"{_times(row.oc_text)}")
                tag = f"SPN {row.spn} FMI {row.fmi}"
                color = "bad" if row.status.lower().startswith("active") else "warn"
            pygame.draw.rect(ui.surface, ui.color(color), (inner.x, inner.y, t.pad // 2, inner.h))
            tw = ui.theme.font("small").size(tag)[0] + t.pad * 2
            tr = pygame.Rect(inner.right - tw - t.pad, inner.y + inner.h * .34 - t.touch * .2, tw, t.touch * .4)
            ui.fill(tr, "panel2", tr.h // 2)
            ui.text(tag, tr.center, "small", "dim", align="center")
            ui.text(head, (inner.x + t.pad * 1.5, inner.y + inner.h * .34), "body", "text",
                    max_w=tr.x - inner.x - t.pad * 3)
            ui.text(sub, (inner.x + t.pad * 1.5, inner.y + inner.h * .74), "small", "dim", max_w=inner.w - 2 * t.pad)

        self.view.draw(ui, area, len(self.items), round(t.row * 1.2), draw_row, self.details)

    def _connect(self):
        self.ctx.auto_connect()
        if getattr(self, "parent", None) is not None:
            self.parent.show_page(ConnectPage)


KINDS = {"stored": "Stored", "pending": "Pending (not confirmed yet)",
         "permanent": "Permanent (clears itself once fixed)"}


def _heard(item) -> bool:
    """A Codes item heard on the watched second port: ("j1939" | "canopen", code, port)."""
    return item[0] in ("j1939", "canopen") and len(item) == 3


def _times(oc_text: str) -> str:
    """'3' -> 'happened 3 times' (occurrence counts, in words)."""
    try:
        n = int(oc_text)
    except (TypeError, ValueError):
        return f"count {oc_text}" if oc_text and oc_text not in ("-", "n/a") else "count not given"
    return "once" if n == 1 else f"{n} times"


def _tick(ui, r, c):
    """A tick in a circle: all clear."""
    w = max(2, r.w // 10)
    pygame.draw.circle(ui.surface, c, r.center, r.w // 2, w)
    pts = [(r.x + r.w * .28, r.y + r.h * .52), (r.x + r.w * .44, r.y + r.h * .68), (r.x + r.w * .74, r.y + r.h * .34)]
    pygame.draw.lines(ui.surface, c, False, pts, w)


# ----------------------------------------------------------------------------
class BusPage(Screen):
    """Who's on the bus (modules, frames, rate) against the modules the profile expects
    (``core.roster``: missing and gone-quiet ones first), or every CAN ID with its latest bytes."""

    title = "Bus"

    def __init__(self, app):
        super().__init__(app)
        self.view = ListView()
        self.monitor = False
        self.ids: dict = {}           # (id, extended) -> [count, data, previous data, last t]
        self._seq = 0
        self._session = None
        self.lines: list = []

    def softkeys(self):
        if self.monitor:
            third = SoftKey("Clear", self.ids.clear)
        else:
            third = SoftKey("Remember", self.remember, enabled=self.ctx.live and self.ctx.protocol != profiles.OBD2)
        return [SoftKey("Modules", lambda: setattr(self, "monitor", False), active=not self.monitor),
                SoftKey("CAN IDs", lambda: setattr(self, "monitor", True), active=self.monitor), third]

    def remember(self):
        """Save the modules heard as this machine's, so next time a missing one is named."""
        ctx = self.ctx
        addrs, nodes = roster.heard_modules(ctx.session)
        n = len(addrs) + len(nodes)
        if not n:
            ctx.toast("Nothing heard on the bus yet")
            return
        active = profiles.active()
        where = "your profile" if active is not None and active.path and profiles.origin(active) == "user" else \
            "a new profile of your own built on " + (active.name if active else "no profile")
        confirm(self.app, "Remember these modules?",
                f"Save the {n} module(s) on the bus now as this machine's, in {where}. Do it on a machine that "
                "works, key on. Next time any of them is missing, the Bus page names it. Nothing is sent to "
                "the machine.", "Save", lambda: ctx.toast(ctx.remember_modules()), danger=False)

    def key5(self):
        return log_key(self.ctx)

    def _connect(self):
        self.ctx.auto_connect()
        if getattr(self, "parent", None) is not None:
            self.parent.show_page(ConnectPage)

    def on_action(self, action, n=1):
        if action in (inp.UP, inp.DOWN, inp.ROTATE):
            self.view.move(n if action == inp.ROTATE else (-1 if action == inp.UP else 1), len(self.lines))
            return True
        if action == inp.SELECT:
            if not self.ctx.live:
                self._connect()
                return True
            if self.monitor:                    # a CAN ID: name some of its bytes
                self.label(self.view.focus)
                return True
            self.monitor = not self.monitor
            return True
        return False

    def _monitor_ids(self) -> list:
        return sorted(self.ids.items())

    def label(self, i: int):
        """Name bytes of the CAN ID in row ``i``: which byte it starts at, how long, then a name."""
        from .keyboard import KeyboardScreen
        rows = self._monitor_ids()
        if not 0 <= i < len(rows):
            return
        (cid, ext), (_count, data, _prev, _last) = rows[i]
        ident = f"{cid:08X}" if ext else f"{cid:03X}"
        if not data:
            self.ctx.toast(f"{ident} carries no data bytes to name")
            return

        def size(start):
            opts = [(f"1 byte (now {data[start]})", (1, False))]
            if start + 2 <= len(data):
                lo, hi = int.from_bytes(data[start:start + 2], "little"), int.from_bytes(data[start:start + 2], "big")
                opts += [(f"2 bytes, low byte first (now {lo})", (2, False)),
                         (f"2 bytes, high byte first (now {hi})", (2, True))]
            if start + 4 <= len(data):
                opts.append((f"4 bytes, low byte first (now {int.from_bytes(data[start:start + 4], 'little')})",
                             (4, False)))
            opts.append((f"One bit of it, a switch (now {data[start]:08b})", (0, False)))

            def bit_named(bit):
                self.app.push(KeyboardScreen(
                    self.app, f"Name for {ident} byte {start} bit {bit}",
                    lambda text: self.ctx.label_bytes(cid, ext, start, 1, False, text, bit=bit),
                    hint="Saved in the profile as Off / On: Live shows it"))

            def named(choice):
                n, big = choice
                if n == 0:                      # a bit: which one (0 = the lowest), with what each reads now
                    choose(self.app, "Which bit?", [(f"Bit {b} (now {'On' if data[start] >> b & 1 else 'Off'})", b)
                                                    for b in range(8)], None, bit_named)
                    return
                self.app.push(KeyboardScreen(
                    self.app, f"Name for {ident} byte {start}" + (f"-{start + n - 1}" if n > 1 else ""),
                    lambda text: self.ctx.label_bytes(cid, ext, start, n, big, text),
                    hint="Saved in the profile: Live shows it, and Group > Unit and scale sets its unit"))
            choose(self.app, "How long is it?", opts, None, named)
        choose(self.app, f"{ident}: which byte does it start at?",
               [(f"Byte {b} (now {data[b]:02X})", b) for b in range(len(data))], None, size)

    def _feed(self, s):
        if s is not self._session:
            self._session, self._seq = s, s.frame_count if s is not None else 0
            self.ids.clear()
        if s is None:
            return
        self._seq, frames = s.frames_since(self._seq)
        for fr in frames[-5000:]:
            if fr.error:
                continue
            e = self.ids.get((fr.can_id, fr.extended))
            if e is None:
                self.ids[(fr.can_id, fr.extended)] = [1, bytes(fr.data), b"", fr.timestamp]
            else:
                e[0] += 1
                if e[1] != fr.data:
                    e[2], e[1] = e[1], bytes(fr.data)
                e[3] = fr.timestamp

    def _lines(self):
        ctx, s = self.ctx, self.ctx.session
        now = time.time()
        if self.monitor:
            out = []
            for (cid, ext), (count, data, prev, last) in self._monitor_ids():
                ident = f"{cid:08X}" if ext else f"{cid:03X}"
                changed = "".join("^ " if i < len(prev) and prev[i] != b else "  " for i, b in enumerate(data))
                out.append((f"{ident}  {data.hex(' ').upper()}", f"x{count}   {now - last:.1f} s ago   {changed}"))
            return out
        if s is None:
            return []
        if ctx.protocol == profiles.OBD2:
            sn = ctx.obd_live.sniffer
            return [(sn.label(ecu), f"answers on {ecu:X}") for ecu in sorted(sn.modules())]
        r = ctx.roster if ctx.roster is not None and not s.offline else roster.check(s)
        claims = {e.sa: e.name for e in s.ecu_list() if e.name}
        with s.lock:
            nodes = {n: info.copy() for n, info in s.canopen.nodes.items()}
        out = []
        for m in r.modules:
            sub = m.text
            if m.frames and m.problem:          # its text already says when it was last heard
                sub += f" - {m.frames:,} frames"
            elif m.frames:
                rate = f", {1 / m.period:.0f}/s" if m.period else ""
                sub += f" - {m.frames:,} frames{rate}, last {m.age:.1f} s ago"
            if m.src in claims:
                sub += f"   NAME: {claims[m.src].summary()}"
            info = nodes.get(m.node) if m.node is not None else None
            concern = canopen.node_concern(info) if info is not None else ""
            if info is not None and m.frames:   # its state, heartbeat, restarts, errors (after what's wrong)
                if m.problem:
                    sub = f"{sub} - {canopen.node_summary(info)}"
                else:                           # ("On the bus" goes without saying once its state is there)
                    sub = canopen.node_summary(info) + " - " + sub.removeprefix("On the bus - ")
            out.append((m.name, sub, "bad" if m.problem else "warn" if concern else None))
        return out + self._second_lines(now)

    def _second_lines(self, now: float) -> list:
        """The watched port's modules, after the main bus's: what's heard there, by port (the
        profile's list of modules is the main bus's, so nothing there counts as missing)."""
        ctx = self.ctx
        sec = ctx.second
        if sec is None:
            return []
        port = ctx.second_port.label if ctx.second_port is not None else "CAN 2"
        out = []
        for m in roster.check(sec.session).modules:
            if not m.frames:
                continue
            rate = f", {1 / m.period:.0f}/s" if m.period else ""
            quiet = m.status == roster.QUIET
            sub = (f"heard on {port} (watched, listen-only) - {m.frames:,} frames{rate}, "
                   f"last {m.age:.1f} s ago" + (": gone quiet" if quiet else ""))
            out.append((f"{port} · {m.name}", sub, "bad" if quiet else None))
        return out

    def draw(self, ui, rect):
        t = ui.theme
        ctx = self.ctx
        self._feed(ctx.session)
        self.lines = self._lines()
        r = ctx.roster if not self.monitor and ctx.protocol != profiles.OBD2 and ctx.live else None
        if r is not None and (r.modules or r.bus_quiet):
            color = "bad" if r.problems else "warn" if r.bus_quiet else "dim"
            ui.text(r.summary(), (rect.x + t.pad, rect.y + t.touch * .3), "body", color, max_w=rect.w - 2 * t.pad)
            rect = pygame.Rect(rect.x, rect.y + round(t.touch * .6), rect.w, rect.h - round(t.touch * .6))
        if not self.lines:
            if ctx.live:
                ui.paragraph("Nothing heard yet.", rect.inflate(-t.pad * 4, -t.pad * 4), "body", "dim")
            else:
                empty_state(ui, rect, "Not connected", "Connect to see the modules on the bus.", "Connect",
                            self._connect, icon=icons.icon_bus)
            return

        def draw_row(ui, i, r, focused):
            head, sub, *mark = self.lines[i]
            inner = r.inflate(-t.pad // 2, -t.pad // 3)
            ui.panel(inner, "panel", t.radius)
            if focused:
                ui.fill(inner, "focus", t.radius, max(2, t.pad // 3))
            if mark and mark[0]:
                pygame.draw.rect(ui.surface, ui.color(mark[0]), (inner.x, inner.y, t.pad // 2, inner.h))
            ui.text(head, (inner.x + t.pad, inner.y + inner.h * .34), "body", "text", max_w=inner.w - 2 * t.pad)
            ui.text(sub, (inner.x + t.pad, inner.y + inner.h * .74), "small", mark[0] if mark and mark[0] else "dim",
                    max_w=inner.w - 2 * t.pad)

        self.view.draw(ui, rect, len(self.lines), round(t.row * 1.15), draw_row,
                       self.label if self.monitor else None)


# ----------------------------------------------------------------------------
PAGES = [(ConnectPage, "Connect", icons.icon_connect), (CodesPage, "Codes", icons.icon_codes),
         (LivePage, "Live", icons.icon_live), (BusPage, "Bus", icons.icon_bus), (LogScreen, "Log", icons.icon_log)]


class CanScreen(Screen):
    PAGES = PAGES           # (page class, rail label, icon); the Car tile has its own

    def __init__(self, app):
        super().__init__(app)
        self.pages = [cls(app) for cls, _, _ in self.PAGES]
        for p in self.pages:
            p.parent = self
        self.index = 0                  # Connect: how to connect, or (connected) what it found

    @property
    def title(self) -> str:
        return f"CAN · {self.page.title}"

    @property
    def page(self) -> Screen:
        return self.pages[self.index]

    def show_page(self, cls):
        for i, p in enumerate(self.pages):
            if isinstance(p, cls):
                self._go(i)

    def show_page_titled(self, title: str):
        for i, p in enumerate(self.pages):
            if p.title == title:
                self._go(i)

    def _go(self, i):
        if i != self.index:
            self.page.on_leave()
            self.index = i % len(self.pages)
            self.page.on_enter()

    def on_enter(self):
        self.ctx.for_machines()
        self.page.on_enter()

    def on_leave(self):
        self.page.on_leave()

    def softkeys(self):
        return self.page.softkeys()

    def softkeys5(self):
        """The page's keys; button 5 is the log on every page of the tile that leaves it free, so
        it's always the same button (the Data log page has its own Start there)."""
        keys = (list(self.page.softkeys5() or []) + [None] * 5)[:5]
        if keys[4] is None and type(self.page).__name__ != "LogScreen":
            keys[4] = log_key(self.ctx)
        return keys

    def back_key(self):
        return self.page.back_key()

    def on_action(self, action, n=1):
        if action in (inp.LEFT, inp.RIGHT):
            self._go((self.index + (-1 if action == inp.LEFT else 1)) % len(self.pages))
            return True
        return self.page.on_action(action, n)

    def draw(self, ui, rect):
        t = ui.theme
        rail_w = round(t.touch * 1.6)
        n = len(self.pages)
        h = min(round(t.touch * 1.3), rect.h // n)
        for i, (_cls, label, icon) in enumerate(self.PAGES):
            r = pygame.Rect(rect.x, rect.y + i * h, rail_w, h - t.pad // 2)
            on = i == self.index
            ui.panel(r, "accent" if on else "panel", t.radius)
            size = round(min(r.h * .5, r.w * .4))
            ir = pygame.Rect(0, 0, size, size)
            ir.midtop = (r.centerx, r.y + r.h * .1)
            icon(ui, ir, ui.color("on_accent" if on else "dim"))
            ui.text(label, (r.centerx, r.bottom - r.h * .2), "small", "on_accent" if on else "dim", align="center")
            ui.hit(r, lambda i=i: self._go(i))
        page = pygame.Rect(rect.x + rail_w + t.pad, rect.y, rect.w - rail_w - t.pad, rect.h)
        self.page.draw(ui, page)


class DpfPage(InfoDialog):
    """Codes > More... > DPF and regeneration: the filter's state in plain words (``core.dpf``),
    kept up to date, the history of requests, and Start / Stop behind a confirmation."""

    def __init__(self, app):
        super().__init__(app, "DPF and regeneration", [])

    def softkeys(self):
        from ...core import dpf
        ok = self.ctx.can_transmit and not self.ctx.busy
        return [SoftKey("Close", lambda: self.app.pop(self)),
                SoftKey("Start regen...", lambda: self.ask(dpf.FORCE), enabled=ok),
                SoftKey("Stop regen...", lambda: self.ask(dpf.STOP), enabled=ok)]

    def status(self):
        from ...core import dpf, units
        ctx = self.ctx
        if not ctx.live:
            return dpf.Status(), ["Not connected."]
        st = dpf.status(ctx.session)
        return st, st.lines(lambda v, u: units.fmt(v, u, 0, system=ctx.units))

    def ask(self, action):
        from ...core import dpf
        ctx = self.ctx
        if not ctx.can_transmit:
            ctx.toast("Asking for a regeneration has to transmit: connect without listen-only")
            return
        st, _lines = self.status()
        title = "Start a regeneration?" if action == dpf.FORCE else "Stop the regeneration?"
        confirm(self.app, title, dpf.warning(action, st.cm1_senders), "Start" if action == dpf.FORCE else "Stop",
                lambda: ctx.dpf_request(action, then=lambda r: ctx.toast(" ".join(r.lines()[1:2]) or r.lines()[0])))

    def draw(self, ui, rect):
        _st, lines = self.status()
        if self.ctx.live and self.ctx.session.listen_only:
            lines.append("Listen-only: Start / Stop need a connection that can transmit.")
        history = self.ctx.dpf_history
        self.lines = lines + (["", "History:"] + history[-30:] if history else [])
        super().draw(ui, rect)
