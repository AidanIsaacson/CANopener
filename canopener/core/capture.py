"""Captures: a recording of the bus plus labelled timestamp markers.

The workflow (shared by the desktop GUI and, later, the handheld's hardware keys):

1. Plan: name the job, write down the customer concern, and list the timestamps you expect
   to tag ("key on", "start", "drive", "shutdown", ...). Plans can be saved as templates.
2. ``start()``: frames are written to ``capture.log`` in a hidden pending folder.
3. While recording, ``tag_next()`` tags the next untagged planned timestamp (or adds a
   generic one when the plan runs out) and ``tag(n)`` tags timestamp *n* directly.
4. ``stop()``, then edit labels / delete markers, then ``save()`` (or ``discard()``).
   Saving moves the folder to its final name and writes markers, a live-data spreadsheet
   and a summary (see ``capture_report``).
5. Optionally ``trim(before, after)`` first: keep only the stretch around the tagged
   timestamps (an hour of driving around until the fault shows, cut down to the fault).

Measurements (meter probes, see ``core/measure.py``) record alongside: pass the
``MeasurementHub`` to ``start()`` and every reading goes to ``measurements.csv`` on the same
clock as the frames in ``capture.log``. The channels are listed in ``capture.json`` (``meta``
"channels"), and the report puts them in ``live_data.csv`` and the summary next to the CAN data.
A capture can also record measurements with no bus connected (``session=None``).

Serial lines (a controller's console port, ``serialline/``) record the same way: pass a
``serialline.port.Sniffer`` to ``start()`` and every chunk of bytes goes to ``serial.log`` on the
same clock; ``capture.json`` (``meta`` "serial") says which port each line was and its framing.
``core/serial_analysis.py`` works out what the bytes mean.

Machine details (``machine``: make, model, serial, ... see ``MACHINE_FIELDS``) say what was
logged, and ``question`` says what to look at. Both can be edited at any time; ``README.md`` (see
``capture_readme``) is rewritten with ``capture.json``, so a capture folder explains itself to
whoever opens it next, including an upload's reader (``core/upload.py``).

Markers and metadata are written to disk on every change, so a crash mid-recording leaves a
pending folder that ``pending_captures()`` finds and ``Capture.load()`` can recover.
"""

import csv
import datetime
import json
import os
import re
import shutil
import time
from dataclasses import asdict, dataclass

from .. import __version__
from . import config
from .measure import MEASUREMENTS_CSV, MeasurementLog, shift_measurements, trim_measurements

CAPTURE_LOG = "capture.log"
SECOND_LOG = "capture-can2.log"     # a second bus watched at the same time (listen-only), same clock
MARKERS_CSV = "markers.csv"
META_JSON = "capture.json"
LIVE_CSV = "live_data.csv"
FULL_LOG = "capture_full.log"       # the untrimmed log, when trimming keeps it
FULL_MEASUREMENTS = "measurements_full.csv"
FULL_SERIAL = "serial_full.log"
SUMMARY_TXT = "summary.txt"
ADAPTER_TRACE = "adapter_trace.txt"     # a Bluetooth OBD adapter's own text, while recording through one
README_MD = "README.md"
TRAFFIC_CSV = "traffic.csv"
SERIAL_LOG = "serial.log"           # serial lines heard while recording (serialline/log.py), same clock
PENDING_PREFIX = ".recording_"

IDLE, RECORDING, STOPPED, SAVED = "idle", "recording", "stopped", "saved"
CLOCK_JUMP = 30.0      # seconds the wall clock may move against the monotonic clock before it counts as set
TRIM_BEFORE, TRIM_AFTER = 300.0, 120.0      # default seconds kept before the first / after the last tag

# Machine details: (key, label). Free text; the bus can suggest most of them (core.identity).
MACHINE_FIELDS = (
    ("make", "Make"),
    ("model", "Model"),
    ("serial", "Serial / VIN"),
    ("unit", "Unit / fleet no."),
    ("hours", "Hours"),
    ("customer", "Customer / site"),
)
MACHINE_KEYS = tuple(k for k, _ in MACHINE_FIELDS)
RECENT_MACHINES = "recent_machines.json"
MAX_RECENT = 25


@dataclass
class Marker:
    label: str
    t: float | None = None      # wall-clock time it was tagged; None = planned, not tagged yet
    planned: bool = True        # False for generic / repeat markers added while recording
    note: str = ""

    @property
    def tagged(self) -> bool:
        return self.t is not None


def safe_name(text: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._ -]+", "", text or "").strip().replace(" ", "_")
    return s[:60]


def fmt_elapsed(seconds: float) -> str:
    sign = "-" if seconds < 0 else "+"
    seconds = abs(seconds)
    m, s = divmod(seconds, 60)
    h, m = divmod(int(m), 60)
    return f"{sign}{h}:{m:02d}:{s:04.1f}" if h else f"{sign}{m:02d}:{s:04.1f}"


class Capture:
    def __init__(self, name: str = "", notes: str = "", plan: list[str] | None = None,
                 machine: dict | None = None, question: str = ""):
        self.name = name
        self.notes = notes
        self.machine: dict[str, str] = clean_machine(machine)
        self.question = question            # what to look at in the data (for whoever analyses it)
        self.markers: list[Marker] = [Marker(label) for label in (plan or [])]
        self.state = IDLE
        self.started: float | None = None
        self.stopped: float | None = None
        self.folder: str | None = None      # working folder (pending) or saved folder
        self.root: str | None = None        # where it will be saved by default
        self.meta: dict = {}
        self.frames = 0
        self.samples = 0                    # measurement readings recorded
        self._session = None
        self._second = None
        self._mlog: MeasurementLog | None = None
        self._slog = None                   # serialline.log.SerialLog while recording serial lines
        self.serial_bytes = 0
        self._clock: float | None = None    # wall minus monotonic time while recording (watch_clock)

    # ------------------------------------------------------------------
    # markers
    # ------------------------------------------------------------------
    def title(self, index: int) -> str:
        return f"{index + 1} - {self.markers[index].label}"

    def next_index(self) -> int | None:
        return next((i for i, m in enumerate(self.markers) if not m.tagged), None)

    def next_title(self) -> str:
        i = self.next_index()
        return self.title(i) if i is not None else f"{len(self.markers) + 1} - Timestamp {len(self.markers) + 1}"

    # ------------------------------------------------------------------
    # machine details
    # ------------------------------------------------------------------
    def set_meta(self, key: str, value):
        """Keep something about the recording in its ``capture.json`` (written straight away while
        recording, like the timestamps): the guided builder's record, for one."""
        self.meta[key] = value
        self._changed()

    def set_machine(self, machine: dict | None = None, *, name: str | None = None, notes: str | None = None,
                    question: str | None = None):
        """Replace the machine details (and optionally the name, concern and question) and write
        them out. Works in any state, a saved capture included."""
        if machine is not None:
            self.machine = clean_machine(machine)
        if name is not None:
            self.name = name
        if notes is not None:
            self.notes = notes
        if question is not None:
            self.question = question
        self._changed()

    def machine_summary(self) -> str:
        return machine_summary(self.machine)

    def add_planned(self, label: str | None = None) -> int:
        self.markers.append(Marker(label or f"Timestamp {len(self.markers) + 1}"))
        self._changed()
        return len(self.markers) - 1

    def add_marker(self, label: str, t: float | None = None) -> int:
        """Add a tagged timestamp with its own label (the Profile builder's steps) and write it out."""
        self.markers.append(Marker(label, time.time() if t is None else t, planned=False))
        self._changed()
        return len(self.markers) - 1

    def tag_next(self, t: float | None = None) -> int:
        """Tag the next untagged timestamp, or add a generic one after the last."""
        t = time.time() if t is None else t
        i = self.next_index()
        if i is None:
            self.markers.append(Marker(f"Timestamp {len(self.markers) + 1}", t, planned=False))
            i = len(self.markers) - 1
        else:
            self.markers[i].t = t
        self._changed()
        return i

    def tag(self, index: int, t: float | None = None) -> int | None:
        """Tag timestamp ``index`` (0-based). Never overwrites: a repeat press adds "(2)" after it.

        Returns the index tagged, or None when there is no such timestamp.
        """
        t = time.time() if t is None else t
        if not 0 <= index < len(self.markers):
            return None
        m = self.markers[index]
        if not m.tagged:
            m.t = t
            self._changed()
            return index
        base = re.sub(r" \(\d+\)$", "", m.label)
        n = 1 + sum(1 for x in self.markers if re.sub(r" \(\d+\)$", "", x.label) == base)
        pos = index + 1
        while pos < len(self.markers) and not self.markers[pos].planned \
                and re.sub(r" \(\d+\)$", "", self.markers[pos].label) == base:
            pos += 1
        self.markers.insert(pos, Marker(f"{base} ({n})", t, planned=False))
        self._changed()
        return pos

    def undo_last(self) -> int | None:
        """Take back the most recent tag. Planned timestamps go back to untagged."""
        tagged = [(m.t, i) for i, m in enumerate(self.markers) if m.tagged]
        if not tagged:
            return None
        _, i = max(tagged)
        if self.markers[i].planned:
            self.markers[i].t = None
        else:
            del self.markers[i]
        self._changed()
        return i

    def rename(self, index: int, label: str):
        self.markers[index].label = label.strip() or self.markers[index].label
        self._changed()

    def set_note(self, index: int, note: str):
        self.markers[index].note = note
        self._changed()

    def delete(self, index: int):
        del self.markers[index]
        self._changed()

    def move(self, index: int, to: int):
        to = max(0, min(to, len(self.markers) - 1))
        self.markers.insert(to, self.markers.pop(index))
        self._changed()

    def clear_tag(self, index: int):
        self.markers[index].t = None
        self._changed()

    def tagged(self) -> list[tuple[int, Marker]]:
        """Tagged markers in time order, with their list index."""
        return sorted(((i, m) for i, m in enumerate(self.markers) if m.tagged), key=lambda x: x[1].t)

    def phase_at(self, t: float) -> str:
        """Title of the most recent marker at or before ``t`` ("" before the first one)."""
        cur = ""
        for i, m in self.tagged():
            if m.t <= t:
                cur = self.title(i)
            else:
                break
        return cur

    def elapsed(self, now: float | None = None) -> float:
        if self.started is None:
            return 0.0
        end = self.stopped if self.stopped is not None else (time.time() if now is None else now)
        return end - self.started

    # ------------------------------------------------------------------
    # trimming
    # ------------------------------------------------------------------
    def trim_window(self, before: float = TRIM_BEFORE, after: float = TRIM_AFTER) -> tuple[float, float] | None:
        """The span ``trim`` keeps: ``before`` seconds ahead of the first tagged timestamp to
        ``after`` past the last, within the recording. None without a tagged timestamp."""
        tagged = self.tagged()
        if not tagged or self.started is None:
            return None
        end = self.stopped if self.stopped is not None else time.time()
        return max(self.started, tagged[0][1].t - before), min(end, tagged[-1][1].t + after)

    def trim(self, before: float = TRIM_BEFORE, after: float = TRIM_AFTER, keep_full: bool = False
             ) -> tuple[int, int]:
        """Cut the log down to ``trim_window``; the capture then starts and stops there (timestamps
        keep their times, untagged ones stay untagged). Streams the file, so an hours-long log
        never sits in memory. ``keep_full`` keeps the original as capture_full.log. Returns
        (frames kept, frames dropped). Save (again) afterwards to rewrite the summary."""
        if self.state not in (STOPPED, SAVED):
            raise RuntimeError(f"can't trim a capture that is {self.state}")
        window = self.trim_window(before, after)
        if window is None:
            raise ValueError("tag at least one timestamp first: the trim keeps the time around them")
        lo, hi = window
        src, tmp = self.log_path, self.log_path + ".trim"
        kept = dropped = 0
        with open(src, errors="replace") as fin, open(tmp, "w") as fout:
            for line in fin:
                t = _line_time(line)
                if t is None or lo <= t <= hi:      # comments / unparsable lines stay
                    fout.write(line)
                    kept += t is not None
                else:
                    dropped += 1
        mpath = self.measurements_path
        if mpath and os.path.exists(mpath):
            if keep_full:
                shutil.copyfile(mpath, os.path.join(self.folder, FULL_MEASUREMENTS))
            self.samples = trim_measurements(mpath, lo, hi)[0]
        spath = self.serial_path
        if spath and os.path.exists(spath):
            if keep_full:
                shutil.copyfile(spath, os.path.join(self.folder, FULL_SERIAL))
            from ..serialline.log import trim_serial_log
            self.serial_bytes = trim_serial_log(spath, lo, hi)[0]
            self.meta.setdefault("serial", {})["bytes"] = self.serial_bytes
        if keep_full:
            os.replace(src, os.path.join(self.folder, FULL_LOG))
        os.replace(tmp, src)
        prev = self.meta.get("trimmed", {})
        self.meta["trimmed"] = {
            "original_start": prev.get("original_start", self.started),
            "original_stop": prev.get("original_stop", self.stopped),
            "before_s": before, "after_s": after,
            "dropped_frames": prev.get("dropped_frames", 0) + dropped,
            "full_log": FULL_LOG if keep_full else prev.get("full_log"),
        }
        self.started, self.stopped, self.frames = lo, hi, kept
        self._write_state()
        return kept, dropped

    def plan_labels(self) -> list[str]:
        return [m.label for m in self.markers if m.planned]

    def fresh_copy(self) -> "Capture":
        """A new, idle capture with the same plan, notes and machine, e.g. to repeat the test.
        (The question is about one recording, so it starts empty.)"""
        c = Capture(self.name, self.notes, self.plan_labels(), self.machine)
        c.root = self.root
        return c

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------
    @property
    def log_path(self) -> str | None:
        return os.path.join(self.folder, CAPTURE_LOG) if self.folder else None

    @property
    def measurements_path(self) -> str | None:
        return os.path.join(self.folder, MEASUREMENTS_CSV) if self.folder else None

    @property
    def serial_path(self) -> str | None:
        return os.path.join(self.folder, SERIAL_LOG) if self.folder else None

    def start(self, session, root: str | None = None, meta: dict | None = None, measurements=None,
              second=None, serial=None):
        """Start recording ``session`` (None: measurements only) and, when given, every reading
        from the ``measurements`` hub (a ``core.measure.MeasurementHub``). ``second`` is another
        session watched at the same time (a second bus): its frames go to ``capture-can2.log``.
        ``serial`` is a ``serialline.port.Sniffer``: its lines go to ``serial.log``."""
        if self.state != IDLE:
            raise RuntimeError(f"capture is {self.state}")
        if session is None and measurements is None and serial is None:
            raise ValueError("nothing to record: no bus, no meters and no serial lines")
        self.root = root or self.root or config.logs_dir()
        self.started = time.time()
        self._clock = self.started - time.monotonic()
        stamp = datetime.datetime.fromtimestamp(self.started).strftime("%Y%m%d_%H%M%S")
        self.folder = config.ensure_dir(os.path.join(self.root, f"{PENDING_PREFIX}{stamp}"))
        self.meta = dict(meta or {})
        self.meta.setdefault("app_version", __version__)
        if session is not None:             # what the machine said about itself before the recording
            from .identity import seen_lines
            heard = seen_lines(session)
            if heard:
                self.meta["identity_before"] = heard
        if session is not None:
            # a car from before CAN: the log's CAN IDs are stand-ins, so keep what they stand for
            places = getattr(session.backend, "module_places", dict)()
            if places:
                self.meta["obd_modules"] = {f"{rid:X}": name for rid, name in places.items()}
            session.start_recording(self.log_path)
            self._start_trace(session)
        else:
            open(self.log_path, "w").close()     # no bus: an empty log keeps every tool working
        if measurements is not None:
            self._mlog = MeasurementLog(self.measurements_path, measurements)
            self.meta["channels"] = [c.to_dict() for c in self._mlog.channels.values()]
        if serial is not None:
            from ..serialline.log import SerialLog
            self._slog = SerialLog(self.serial_path, serial)
            self.meta["serial"] = {"lines": serial.lines()}
        self._session = session
        self._second = second
        if second is not None:
            second.start_recording(os.path.join(self.folder, SECOND_LOG))
        self.state = RECORDING
        self._write_state()

    def attach(self, session, meta: dict | None = None) -> bool:
        """Take a bus in while recording: the log was started before connecting (meters only so far).
        False when it isn't recording, or has a bus already."""
        if self.state != RECORDING or self._session is not None or session is None:
            return False
        session.start_recording(self.log_path)
        self._start_trace(session)
        self._session = session
        self.meta.update(meta or {})
        self.meta["bus_joined"] = round(time.time() - (self.started or time.time()), 1)
        self._write_state()
        return True

    def watch_clock(self, wall: float | None = None, mono: float | None = None) -> float:
        """While recording, notice the wall clock being set: a unit without a battery-backed clock
        boots at the last time it knew, and the network corrects it minutes later, mid-log. Returns
        the jump in seconds (0.0: none). A forward jump moves the start and earlier timestamps with
        it, so the length stays right, and ``save`` moves what was recorded before it onto the
        corrected clock. A backward jump is only noted: old and new times would overlap."""
        if self.state != RECORDING or self.started is None:
            return 0.0
        wall = time.time() if wall is None else wall
        offset = wall - (time.monotonic() if mono is None else mono)
        if self._clock is None:
            self._clock = offset
            return 0.0
        jump = offset - self._clock
        if abs(jump) < CLOCK_JUMP:
            return 0.0
        self._clock = offset
        before = wall - jump                # "now" on the old clock: everything earlier is old time
        if jump > 0:
            self.started += jump
            for m in self.markers:
                if m.t is not None and m.t <= before:
                    m.t += jump
        self.meta.setdefault("clock_jumps", []).append(
            {"before": round(before, 6), "shift": round(jump, 6), "applied": jump <= 0})
        self._write_state()
        return jump

    def _apply_clock_jumps(self):
        """Move the frames and readings stamped before a forward clock jump onto the corrected
        clock (``watch_clock``), once."""
        for j in self.meta.get("clock_jumps", []):
            if j.get("applied"):
                continue
            for name in (CAPTURE_LOG, SECOND_LOG):
                path = os.path.join(self.folder, name)
                if os.path.exists(path):
                    _shift_log(path, j["before"], j["shift"])
            if self.measurements_path and os.path.exists(self.measurements_path):
                shift_measurements(self.measurements_path, j["before"], j["shift"])
            j["applied"] = True

    def stop(self):
        if self.state != RECORDING:
            return
        self.watch_clock()
        self._stop_trace()
        done = self._session.stop_recording() if self._session else None
        self.frames = done[1] if done else self.frames
        self._session = None
        second, self._second = self._second, None
        if second is not None:
            done2 = second.stop_recording()
            self.meta.setdefault("second", {})["frames"] = done2[1] if done2 else 0
        if self._mlog is not None:
            self.samples = self._mlog.close()
            self.meta["channels"] = [c.to_dict() for c in self._mlog.channels.values()]
            self._mlog = None
        if self._slog is not None:
            self.serial_bytes = self._slog.close()
            self.meta.setdefault("serial", {})["bytes"] = self.serial_bytes
            self._slog = None
        self.stopped = time.time()
        self.state = STOPPED
        self._write_state()

    def _start_trace(self, session):
        """Through a Bluetooth OBD adapter, keep its raw conversation beside the log: the frames in
        capture.log are rebuilt from it (non-CAN cars), so this is what shows a reply that didn't parse."""
        backend = getattr(session, "backend", None)
        if backend is None or not hasattr(backend, "trace_path"):
            return
        path = os.path.join(self.folder, ADAPTER_TRACE)
        with open(path, "w") as f:
            proto = getattr(backend, "protocol_name", "") or "not found yet"
            f.write(f"# Bluetooth OBD adapter: {getattr(backend, 'version', '') or '?'}, vehicle protocol "
                    f"{proto}. '>' = sent, '<' = the adapter's reply lines, as it printed them.\n")
        backend.trace_path = path
        self._traced = backend

    def _stop_trace(self):
        backend = getattr(self, "_traced", None)
        if backend is not None:
            backend.trace_path = None
            self._traced = None

    @property
    def recorded_frames(self) -> int:
        rec = self._session.recording if self._session else None
        return rec.count if rec else self.frames

    @property
    def recorded_samples(self) -> int:
        return self._mlog.count if self._mlog is not None else self.samples

    @property
    def recorded_serial_bytes(self) -> int:
        return self._slog.bytes if self._slog is not None else self.serial_bytes

    def default_folder_name(self) -> str:
        stamp = datetime.datetime.fromtimestamp(self.started or time.time()).strftime("%Y%m%d_%H%M%S")
        return f"{stamp}_{safe_name(self.name) or safe_name(self.machine_summary()) or 'capture'}"

    def save(self, parent_dir: str | None = None, *, extra_files: dict[str, str] | None = None,
             system: str = "metric", progress=None) -> str:
        """Finish a stopped capture: move it to its final folder and write every output file.

        Calling it again on a saved capture rewrites the outputs in place (after relabelling).
        Returns the capture folder.
        """
        if self.state not in (STOPPED, SAVED):
            raise RuntimeError(f"can't save a capture that is {self.state}")
        if self.state == STOPPED or parent_dir is not None:
            parent = config.ensure_dir(parent_dir or self.root or config.logs_dir())
            dest = os.path.join(parent, self.default_folder_name())
            n = 2
            while os.path.exists(dest) and os.path.abspath(dest) != os.path.abspath(self.folder):
                dest = os.path.join(parent, f"{self.default_folder_name()}_{n}")
                n += 1
            if os.path.abspath(dest) != os.path.abspath(self.folder):
                shutil.move(self.folder, dest)
                self.folder = dest
        self.state = SAVED
        self._apply_clock_jumps()
        for name, text in (extra_files or {}).items():
            with open(os.path.join(self.folder, name), "w") as f:
                f.write(text)
        from .capture_report import write_outputs  # imported here: it pulls in the decoders
        write_outputs(self, system=system, progress=progress)
        self._write_state()
        return self.folder

    def discard(self):
        if self.state == RECORDING:
            self.stop()
        if self.folder and os.path.isdir(self.folder):
            shutil.rmtree(self.folder)
        self.folder = None
        self.state = IDLE

    # ------------------------------------------------------------------
    # files
    # ------------------------------------------------------------------
    def _changed(self):
        if self.folder and self.state in (RECORDING, STOPPED, SAVED):
            self._write_state()

    def to_dict(self) -> dict:
        return {
            "name": self.name, "notes": self.notes, "machine": dict(self.machine), "question": self.question,
            "state": self.state,
            "started": self.started, "stopped": self.stopped, "frames": self.recorded_frames,
            "samples": self.recorded_samples, "serial_bytes": self.recorded_serial_bytes,
            "markers": [asdict(m) for m in self.markers], "meta": self.meta,
        }

    def _write_state(self):
        if not self.folder:
            return
        tmp = os.path.join(self.folder, META_JSON + ".tmp")
        with open(tmp, "w") as f:
            json.dump(self.to_dict(), f, indent=2)
        os.replace(tmp, os.path.join(self.folder, META_JSON))
        from .capture_readme import write_readme  # imported here: capture_readme imports this module
        write_readme(self)
        with open(os.path.join(self.folder, MARKERS_CSV), "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["number", "label", "title", "time", "elapsed_s", "elapsed", "note"])
            for i, m in enumerate(self.markers):
                if m.tagged and self.started is not None:
                    wall = datetime.datetime.fromtimestamp(m.t).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
                    w.writerow([i + 1, m.label, self.title(i), wall, f"{m.t - self.started:.3f}",
                                fmt_elapsed(m.t - self.started), m.note])
                else:
                    w.writerow([i + 1, m.label, self.title(i), "", "", "not tagged", m.note])

    @classmethod
    def load(cls, folder: str) -> "Capture":
        with open(os.path.join(folder, META_JSON)) as f:
            d = json.load(f)
        c = cls(d.get("name", ""), d.get("notes", ""), machine=d.get("machine"), question=d.get("question", ""))
        c.markers = [Marker(**m) for m in d.get("markers", [])]
        c.started, c.stopped = d.get("started"), d.get("stopped")
        c.frames = d.get("frames", 0)
        c.samples = d.get("samples", 0)
        c.serial_bytes = d.get("serial_bytes", 0)
        c.meta = d.get("meta", {})
        c.folder = folder
        c.root = os.path.dirname(os.path.abspath(folder))
        state = d.get("state", SAVED)
        if state == RECORDING:              # the app died mid-recording: recover as stopped
            c.stopped = c.stopped or _last_frame_time(os.path.join(folder, CAPTURE_LOG)) or c.started
            state = STOPPED
        c.state = state
        return c

    @property
    def pending(self) -> bool:
        return bool(self.folder) and os.path.basename(self.folder).startswith(PENDING_PREFIX)


def _line_time(line: str) -> float | None:
    """The timestamp of a candump log line "(1700000000.123456) can0 ...", else None."""
    if not line.startswith("("):
        return None
    try:
        return float(line[1:line.index(")")])
    except ValueError:
        return None


def _shift_log(path: str, before: float, shift: float):
    """Add ``shift`` seconds to every candump line stamped at or before ``before``."""
    tmp = path + ".clock"
    with open(path, errors="replace") as fin, open(tmp, "w") as fout:
        for line in fin:
            t = _line_time(line)
            if t is not None and t <= before + 1e-6:
                line = f"({t + shift:.6f})" + line[line.index(")") + 1:]
            fout.write(line)
    os.replace(tmp, path)


def _last_frame_time(path: str) -> float | None:
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 4096))
            tail = f.read().decode(errors="replace").strip().splitlines()
        return float(tail[-1].split(")")[0].lstrip("(")) if tail else None
    except (OSError, ValueError, IndexError):
        return None


def pending_captures(root: str | None = None) -> list[str]:
    """Unsaved capture folders left behind (stopped but not saved, or the app crashed)."""
    root = root or config.logs_dir()
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []
    return [os.path.join(root, n) for n in names
            if n.startswith(PENDING_PREFIX) and os.path.exists(os.path.join(root, n, META_JSON))]


def saved_captures(root: str | None = None) -> list[str]:
    root = root or config.logs_dir()
    try:
        names = sorted(os.listdir(root), reverse=True)
    except OSError:
        return []
    return [os.path.join(root, n) for n in names
            if not n.startswith(".") and os.path.exists(os.path.join(root, n, META_JSON))]


# ----------------------------------------------------------------------------
# Machine details
# ----------------------------------------------------------------------------
def clean_machine(machine: dict | None) -> dict[str, str]:
    """Only the known keys, as stripped strings, empty ones left out."""
    out = {}
    for k in MACHINE_KEYS:
        v = (machine or {}).get(k)
        v = "" if v is None else str(v).strip()
        if v:
            out[k] = v
    return out


def machine_summary(machine: dict | None) -> str:
    """ "Make Model, SN 123, unit 14" (whatever is filled in), "" for none."""
    m = clean_machine(machine)
    head = " ".join(m[k] for k in ("make", "model") if k in m)
    tail = [f"SN {m['serial']}" if "serial" in m else "", f"unit {m['unit']}" if "unit" in m else ""]
    return ", ".join(p for p in [head] + tail if p)


def _recent_path() -> str:
    return os.path.join(config.config_dir(), RECENT_MACHINES)


def recent_machines() -> list[dict[str, str]]:
    """Machines used before, newest first (to pick again without typing)."""
    try:
        with open(_recent_path()) as f:
            d = json.load(f)
    except (OSError, ValueError):
        return []
    return [m for m in (clean_machine(x) for x in d if isinstance(x, dict)) if m] if isinstance(d, list) else []


def remember_machine(machine: dict | None):
    """Put ``machine`` at the top of the recent list (a same make / model / serial replaces the old one)."""
    m = clean_machine(machine)
    if not m:
        return

    def key(x):
        return tuple(x.get(k, "").lower() for k in ("make", "model", "serial"))
    rest = [x for x in recent_machines() if key(x) != key(m)]
    config.ensure_dir(config.config_dir())
    tmp = _recent_path() + ".tmp"
    with open(tmp, "w") as f:
        json.dump([m] + rest[:MAX_RECENT - 1], f, indent=2)
    os.replace(tmp, _recent_path())


# ----------------------------------------------------------------------------
# Marker-list templates
# ----------------------------------------------------------------------------
BUILTIN_TEMPLATES = {
    "Intermittent shutdown": ["key on", "start", "drive", "shutdown", "wait", "key cycle 1",
                              "key cycle 2", "key on again", "start"],
    "Cold start": ["key on", "glow / preheat", "crank", "start", "idle", "first load"],
    "Fault reproduction": ["baseline", "fault appears", "fault clears"],
}


def _templates_path() -> str:
    return os.path.join(config.config_dir(), "marker_templates.json")


def load_templates() -> dict[str, list[str]]:
    """Built-in templates plus the user's (user ones win on a name clash)."""
    out = dict(BUILTIN_TEMPLATES)
    try:
        with open(_templates_path()) as f:
            user = json.load(f)
        out.update({str(k): [str(x) for x in v] for k, v in user.items() if isinstance(v, list)})
    except (OSError, ValueError, AttributeError):
        pass
    return out


def _user_templates() -> dict:
    try:
        with open(_templates_path()) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_template(name: str, labels: list[str]):
    d = _user_templates()
    d[name] = list(labels)
    config.ensure_dir(config.config_dir())
    with open(_templates_path(), "w") as f:
        json.dump(d, f, indent=2)


def delete_template(name: str) -> bool:
    d = _user_templates()
    if name not in d:
        return False
    del d[name]
    with open(_templates_path(), "w") as f:
        json.dump(d, f, indent=2)
    return True
