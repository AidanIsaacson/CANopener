"""The data log: record the bus *and* every meter at once, tag timestamps, save, trim, copy to USB,
pick the machine (from the bus or a recent one) and upload it (``core/upload.py``).

Device-wide on purpose: it records whatever the instrument can read (CAN frames and every
meter channel), so it's a top-level mode and also a page in CAN. Start/stop and Timestamp also
work from any screen (the LOG / TAG actions, bindable to a hardware button). The capture logic
is ``core.capture``, shared with the desktop Log tool.
"""

import os

import pygame

from ...core import capture as cap
from ...core import capture_triggers as trig
from ...core import config, storage, upload
from ...core.capture import Capture, fmt_elapsed
from .. import input as inp
from ..ui import ListView
from .base import Screen, SoftKey, choose, confirm


def status(ctx) -> str:
    c = ctx.capture
    if c.state == cap.RECORDING:
        return f"Recording {fmt_elapsed(c.elapsed())[1:]}"
    if c.state == cap.STOPPED:
        return "Stopped: not saved yet"
    if ctx.pending_captures():
        return "Unsaved log found"
    return "Ready"


STATE_TEXT = {cap.IDLE: ("READY", "dim"), cap.RECORDING: ("RECORDING", "rec"),
              cap.STOPPED: ("STOPPED, NOT SAVED", "warn"), cap.SAVED: ("SAVED", "ok")}


GUIDED = "\0guided"          # the plan menu's entry that opens the guided profile builder
AUTO = "\0auto"              # ...and the one for timestamps the bus sets


class LogScreen(Screen):
    title = "Data log"

    def __init__(self, app):
        super().__init__(app)
        self.view = ListView()

    @property
    def c(self) -> Capture:
        return self.ctx.capture

    # --- actions ---
    def key5(self):
        """Recording: freeze the screen to read something off it (the log carries on)."""
        if self.c.state == cap.RECORDING:
            return SoftKey("Hold", self.ctx.toggle_hold, active=self.ctx.held)
        return None

    def softkeys(self):
        ctx, c = self.ctx, self.c
        busy = bool(ctx.busy)
        if c.state == cap.RECORDING:
            return [SoftKey("Stop", ctx.stop_log, active=True), SoftKey("Timestamp", ctx.tag),
                    SoftKey("Undo tag", ctx.undo_tag, enabled=bool(c.tagged()))]
        if c.state == cap.STOPPED:
            return [SoftKey("Save", ctx.save_log, enabled=not busy), SoftKey("Trim", self.trim, enabled=not busy),
                    SoftKey("Discard", self.discard, enabled=not busy), SoftKey("New log", ctx.start_log)]
        if c.state == cap.SAVED:
            up = ctx.upload_status()
            return [SoftKey("New log", ctx.start_log, enabled=not busy),
                    SoftKey("Upload again" if up.state == "done" else "Upload", self.upload,
                            enabled=not busy and up.state not in ("queued", "uploading")),
                    SoftKey("Machine", self.machine), SoftKey("More", self.more, enabled=not busy)]
        keys = [SoftKey("Start", ctx.start_log, enabled=not busy), SoftKey("Plan", self.plan),
                SoftKey("Machine", self.machine)]
        if ctx.pending_captures():
            keys.append(SoftKey("Recover", self.recover))
        elif cap.saved_captures():
            keys.append(SoftKey("Open", self.recover))
        keys.append(SoftKey("+ Timestamp", ctx.tag))
        return keys

    def machine(self):
        """What the log is about: picked from what the bus says and recent machines (first: the quick
        way), or typed on the keyboard (the job, the concern, a question, each machine detail)."""
        c = self.c
        short = lambda text: (text[:24] + "...") if len(text) > 27 else text or "none"   # noqa: E731
        opts = self.ctx.machine_options()
        opts += [(f"Job name: {short(c.name)}", ("type", "name")),
                (f"Customer concern: {short(c.notes)}", ("type", "notes")),
                (f"Question for whoever reads it: {short(c.question)}", ("type", "question"))]
        opts += [(f"{label}: {short(c.machine.get(key, ''))}", ("type", key)) for key, label in cap.MACHINE_FIELDS]

        def picked(choice):
            if choice[0] == "type":
                self.type_detail(choice[1])
            else:
                self.ctx.set_machine(choice)
        choose(self.app, "What is this log about?", opts, None, picked)

    def type_detail(self, key: str):
        """The on-screen keyboard for one of the log's details."""
        from .keyboard import KeyboardScreen
        c = self.c
        fields = dict(cap.MACHINE_FIELDS)
        label = {"name": "Job name", "notes": "Customer concern", "question": "Question for whoever reads it"}.get(
            key) or fields[key]
        now = getattr(c, key) if key in ("name", "notes", "question") else c.machine.get(key, "")

        def done(text):
            text = " ".join(text.split())
            if key in ("name", "notes", "question"):
                c.set_machine(**{key: text})
            else:
                c.set_machine({**c.machine, key: text})
                if c.machine:
                    cap.remember_machine(c.machine)
            self.ctx.toast(f"{label}: {text or 'cleared'}")
        self.app.push(KeyboardScreen(self.app, label, done, initial=now or "",
                                     hint="saved with the log (its README and summary)"))

    def upload(self):
        if upload.target(self.ctx.settings) is None and self.pick_destination():
            return
        self.ctx.upload_log()

    def pick_destination(self) -> bool:
        """Choose a private GitHub repository to upload to (signed in to GitHub). False if not signed in."""
        def show(names):
            if not names:
                self.ctx.toast("Your GitHub sign-in can't see any repositories: install the CANopener GitHub "
                               "App on a private one")
                return
            choose(self.app, "Upload to which private repository?", [(n, n) for n in names],
                   self.ctx.settings.get("upload.github_repo") or None, self.ctx.upload_to_github)
        return self.ctx.github_repos(show)

    def more(self):
        where = upload.target(self.ctx.settings)
        opts = [("Trim to the stretch around the timestamps", self.trim), ("Copy to USB", self.export),
                (f"Upload to... (now: {where.describe(self.ctx.settings) if where else 'nowhere'})", self._destination),
                ("What changed between the timestamps? (name values, build a profile)", self.what_changed)]
        choose(self.app, "Saved log", opts, None, lambda fn: fn())

    def what_changed(self):
        from .discover import DiscoverScreen
        c = self.c

        def show(report):
            if not report.frames:
                self.ctx.toast("No CAN frames in this log to compare")
                return
            self.app.push(DiscoverScreen(self.app, report, os.path.basename(c.folder or ""), dict(c.machine)))
        self.ctx.find_changes(show)

    def _destination(self):
        if not self.pick_destination():
            self.ctx.toast("Sign in to GitHub first: System > Software > Plugins > Sign in to GitHub")

    def plan(self):
        templates = cap.load_templates()
        opts = [("Empty: just press Timestamp as things happen", None)]
        opts += [(f"{name}: {', '.join(labels[:4])}{'...' if len(labels) > 4 else ''}", name)
                 for name, labels in templates.items()]
        opts.append(("Guided profile builder: it tells you what to do and names what follows", GUIDED))
        auto = trig.load(self.ctx.settings)
        opts.append((f"Automatic timestamps: set by the bus ({len(auto) or 'none'})", AUTO))

        def picked(name):
            if name == AUTO:
                self.auto_timestamps()
            elif name == GUIDED:
                from . import guide as guide_screen
                guide_screen.start(self.app)
            else:
                self.ctx.set_plan(list(templates.get(name, [])) if name else [])
        choose(self.app, "Timestamps to expect", opts, None, picked)

    def auto_timestamps(self):
        """Timestamps the bus sets while recording: a fault code appearing, or a button you pick
        being pressed (core.capture_triggers). Each is named after what set it."""
        s = self.ctx.settings
        triggers = trig.load(s)
        fault = any(t.kind == trig.FAULT for t in triggers)
        opts = [(f"When a fault code appears: {'ON' if fault else 'off'}", ("fault", None))]
        opts += [(f"Remove: {t.label}", ("remove", t)) for t in triggers if t.kind == trig.SIGNAL]
        opts.append(("Add: when a button or switch turns on...", ("add", None)))

        def picked(choice):
            what, t = choice
            if what == "fault":
                others = [x for x in triggers if x.kind != trig.FAULT]
                trig.save(s, others + ([] if fault else [trig.Trigger(trig.FAULT)]))
                self.ctx.toast("A fault code appearing sets a timestamp" if not fault else "Fault codes: no timestamps")
            elif what == "remove":
                trig.save(s, [x for x in triggers if x != t])
                self.ctx.toast(f"Removed: {t.label}")
            else:
                self.add_button_trigger()
                return
            self.auto_timestamps()
        choose(self.app, "Automatic timestamps", opts, None, picked)

    def add_button_trigger(self):
        names = [sg.name for sg in trig.candidates()][:60]
        if not names:
            self.ctx.toast("The profile in use names no buttons or switches yet: name one first "
                           "(Profile builder, or Explore the bus)")
            return
        s = self.ctx.settings

        def picked(name):
            triggers = trig.load(s)
            new = trig.Trigger(trig.SIGNAL, name)
            if new not in triggers:
                trig.save(s, triggers + [new])
            self.ctx.toast(f"Pressing {name} sets a timestamp while recording")
            self.auto_timestamps()
        choose(self.app, "Which button or switch?", [(n, n) for n in names], None, picked)

    def trim(self):
        tw = self.c.trim_window()
        if tw is None:
            self.ctx.toast("Tag at least one timestamp first: trimming keeps the time around them")
            return
        keep = fmt_elapsed(tw[1] - tw[0])[1:]
        c, ctx = self.c, self.ctx

        def go():
            def work():
                kept, dropped = c.trim(keep_full=True)
                c.save(system=ctx.units)
                return kept, dropped
            ctx.run_job("Trimming", work, lambda r: ctx.toast(f"Trimmed: kept {r[0]:,} frames, cut {r[1]:,}"))
        confirm(self.app, "Trim this log?",
                f"Keep 5 min before the first timestamp to 2 min after the last ({keep}), and cut the rest. "
                "The full recording is kept beside it as capture_full.log.", "Trim", go, danger=False)

    def discard(self):
        confirm(self.app, "Discard this log?", "The recording and its timestamps are deleted.", "Discard",
                self.ctx.discard_log)

    def recover(self):
        """Unsaved logs to recover, then recent saved ones (to upload, trim or copy again)."""
        pending = self.ctx.pending_captures()
        opts = [(os.path.basename(p).replace(cap.PENDING_PREFIX, "Unsaved "), p) for p in pending]
        opts += [(os.path.basename(p), p) for p in cap.saved_captures()[:20]]

        def load(folder):
            try:
                self.ctx.capture = Capture.load(folder)
            except (OSError, ValueError) as e:
                self.ctx.toast(f"Can't read it: {e}")
                return
            self.ctx.toast("Recovered: Save keeps it" if self.ctx.capture.state == cap.STOPPED
                           else "Opened: Upload, Machine and More work on it")
        choose(self.app, "Open a log" if not pending else "Recover an unsaved log (or open a saved one)",
               opts, None, load)

    def export(self):
        drives = storage.removable_drives()
        folder = self.c.folder
        if not drives:
            self.ctx.toast("No USB stick found. Plug one in and try again.")
            return
        if not folder:
            return
        ctx = self.ctx

        def copy(path):
            ctx.run_job("Copying to USB", lambda: storage.export_items([folder], path),
                        lambda r: ctx.toast(f"Copied {r[1]} file(s) to {r[0]}"))
        choose(self.app, "Copy to", [(d.describe(), d.path) for d in drives], None, copy)

    def on_action(self, action, n=1):
        if action in (inp.UP, inp.DOWN, inp.ROTATE):
            self.view.move(n if action == inp.ROTATE else (-1 if action == inp.UP else 1), len(self.c.markers))
            return True
        if action == inp.SELECT:
            self.tap(self.view.focus)
            return True
        return False

    def tap(self, i):
        """Recording: tag that timestamp. Otherwise: rename it on the keyboard."""
        c = self.c
        if not 0 <= i < len(c.markers):
            return
        if c.state == cap.RECORDING:
            j = c.tag(i)
            if j is not None:
                self.ctx.toast(f"Tagged {c.title(j)} at {fmt_elapsed(c.markers[j].t - c.started)}")
            return
        from .keyboard import KeyboardScreen

        def done(text):
            c.rename(i, text)
            self.ctx.toast(f"Timestamp {i + 1}: {c.markers[i].label}")
        self.app.push(KeyboardScreen(self.app, f"Name timestamp {i + 1}", done, initial=c.markers[i].label,
                                     hint="what happened then: 'shuts down', 'key on'"))

    # --- drawing ---
    def draw(self, ui, rect):
        t, ctx, c = ui.theme, self.ctx, self.c
        left = pygame.Rect(rect.x, rect.y, round(rect.w * .42), rect.h)
        right = pygame.Rect(left.right + t.pad, rect.y, rect.right - left.right - t.pad, rect.h)
        ui.panel(left, "panel", t.radius * 2)
        x, y = left.x + t.pad * 2, left.y + t.pad * 2
        text, color = STATE_TEXT.get(c.state, ("", "dim"))
        ui.text(text, (x, y), "big", color, valign="top", max_w=left.w - 4 * t.pad)
        y += round(t.touch * .8)
        if c.started:
            ui.text(fmt_elapsed(c.elapsed())[1:], (x, y), "huge", "text", valign="top")
            y += round(t.font_px["huge"] * 1.0)
        lines = []
        if c.state in (cap.RECORDING, cap.STOPPED, cap.SAVED):
            lines.append(f"{c.recorded_frames:,} CAN frames")
            if c.recorded_samples or ctx.hub.sources():
                lines.append(f"{c.recorded_samples:,} meter readings")
        if c.state == cap.RECORDING:
            lines.append(f"Next: {c.next_title()}")
        elif c.state == cap.IDLE:
            src = ctx.describe_connection() if ctx.live else "No bus connected"
            meters = len(ctx.hub.channels())
            lines += [src, f"{meters} meter channel(s)" if meters else "No meters on",
                      "Records everything on the bus and every meter channel, on one timeline."]
        if c.machine:
            lines.append(f"Machine: {c.machine_summary()}")
        if c.state == cap.SAVED and c.folder:
            lines.append(f"In {os.path.relpath(c.folder, config.data_dir())}")
            up = ctx.upload_status()
            if up.text:
                lines.append(up.text)
        for line in lines:
            used = ui.paragraph(line, pygame.Rect(x, y, left.w - 4 * t.pad, left.bottom - y), "body", "dim")
            y += used + t.pad // 2
        # timestamps
        if not c.markers:
            ui.paragraph("No timestamps planned. Plan picks a list (key on, start, ...); Timestamp tags the next "
                         "one while recording, or adds one now.", right.inflate(-t.pad * 2, -t.pad * 2), "body", "dim")
            return

        def draw_row(ui, i, r, focused):
            m = c.markers[i]
            inner = r.inflate(-t.pad // 2, -t.pad // 3)
            ui.panel(inner, "panel2" if m.tagged else "panel", t.radius)
            if focused:
                ui.fill(inner, "focus", t.radius, max(2, t.pad // 3))
            when = fmt_elapsed(m.t - c.started) if m.tagged and c.started else "not tagged"
            wr = ui.text(when, (inner.right - t.pad, inner.centery), "body", "ok" if m.tagged else "faint",
                         align="right")
            ui.text(c.title(i), (inner.x + t.pad, inner.centery), "body", "text", max_w=wr.left - inner.x - 2 * t.pad)

        self.view.draw(ui, right, len(c.markers), t.row, draw_row, self.tap)
