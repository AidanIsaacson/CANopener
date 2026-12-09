"""The diesel particulate filter (DPF): what the engine says about it, in plain words, and the
standard J1939 way to ask for a regeneration (cleaning the filter by burning the soot off).

Status comes from standard broadcasts only: DPFC1 (PGN 64892: regeneration state, how badly
one is needed, whether it's inhibited and why, forced status, lamps), AT1S (64891: soot and ash
load, time since the last one) and the exhaust temperatures. Nothing is sent to read it. The
inhibit reasons are the useful part: an engine refuses a regeneration, from a dash switch or a
service tool, while any of them is set (a cold engine, the accelerator pressed, the parking brake
off ...), and they say what to change.

The request is CM1 (PGN 57344) with the regeneration force switch (SPN 3696) On, sent to every
module for a few seconds, as a dash switch would; Stop is the inhibit switch (SPN 3695). Both are
SAE J1939-71 standard. The engine decides: whether it listens to a switch from a scan tool's
address at all is up to its maker, and on machines where another module already sends CM1 (a
truck's own controller), that module's next message puts the switches back. ``warning()`` says so,
and ``request()`` watches DPFC1 afterwards and reports what actually happened.

This **changes the machine**: every front-end shows ``warning()`` and asks first (default No),
and nothing is sent in listen-only mode. Qt / Pygame-free.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from ..can.frame import CanFrame
from ..j1939.addresses import sa_name
from ..j1939.constants import GLOBAL_SA
from ..j1939.ids import build_id
from ..j1939.signals import SIGNALS_BY_PGN

DPFC1, AT1S, CM1 = 0xFD7C, 0xFD7B, 0xE000
FORCE, STOP = "force", "stop"
HOLD = 3.0          # seconds the switch is held
PERIOD = 0.5        # one CM1 every half second while it's held
WATCH = 15.0        # seconds to watch DPFC1 afterwards for the engine's answer
FRESH = 5.0         # a broadcast older than this doesn't count

# Why a regeneration is inhibited (DPFC1, SPNs 3703-3717), in our own words.
REASONS: tuple[tuple[int, str], ...] = (
    (3703, "the regeneration inhibit switch is on"),
    (3704, "the clutch is disengaged"),
    (3705, "the service brake is on"),
    (3706, "PTO is engaged"),
    (3707, "the accelerator isn't at idle"),
    (3708, "the transmission is out of neutral"),
    (3709, "the machine is moving too fast"),
    (3710, "the parking brake isn't set"),
    (3711, "the exhaust is too cool"),
    (3712, "of a fault in the system"),
    (3713, "the system timed out"),
    (3714, "of a temporary lockout"),
    (3715, "of a permanent lockout"),
    (3716, "the engine isn't warmed up"),
    (3717, "the machine is moving too slowly"),
)

# Exhaust temperatures worth showing beside it, by SPN (all in j1939/signals.py).
TEMPS = (3242, 3249, 3246, 4765, 4766, 173)


def _signal(pgn: int, spn: int):
    return next((s for s in SIGNALS_BY_PGN.get(pgn, ()) if s.spn == spn), None)


def _temp_signals():
    return [s for sigs in SIGNALS_BY_PGN.values() for s in sigs if s.spn in TEMPS]


@dataclass
class Status:
    """What the engine last said about its DPF. ``None`` means not reported."""
    seen: bool = False                  # DPFC1 or AT1S on the bus
    source: int | None = None           # who sends DPFC1
    soot: float | None = None           # % of what the filter can hold
    ash: float | None = None
    hours_since: float | None = None
    active: str | None = None           # active regeneration: Not active / Active / Needed
    passive: str | None = None
    need: str | None = None             # how badly one is needed, in words
    need_level: int | None = None       # 0 (not needed) .. 3 (highest)
    inhibited: bool | None = None
    reasons: list[str] = field(default_factory=list)
    forced: str | None = None           # forced status (SPN 4175), in words
    forced_code: int | None = None
    auto: str | None = None             # automatic regeneration enabled / disabled
    lamp: str | None = None
    hot_lamp: str | None = None
    temps: list[tuple[str, float, str]] = field(default_factory=list)   # (name, value, unit)
    cm1_senders: list[int] = field(default_factory=list)                # other modules sending CM1

    @property
    def regenerating(self) -> bool:
        return self.active == "Active" or self.forced_code in (1, 2)

    def short(self) -> str:
        """One line, for a log."""
        if not self.seen:
            return "no DPF data"
        parts = [f"soot {self.soot:.0f} %" if self.soot is not None else "",
                 "regenerating" if self.regenerating else "not regenerating",
                 ("inhibited (" + ", ".join(self.reasons) + ")" if self.reasons else "inhibited")
                 if self.inhibited else ""]
        return ", ".join(p for p in parts if p)

    def lines(self, fmt=None) -> list[str]:
        """The status in plain words, one fact a line. ``fmt(value, unit)`` formats a temperature
        (default: as sent)."""
        fmt = fmt or (lambda v, u: f"{v:.0f} {u}")
        if not self.seen:
            return ["No DPF data on the bus: this engine doesn't broadcast DPFC1 or AT1S "
                    "(no DPF, or it keeps it on a private bus)."]
        out = []
        load = [f"soot {self.soot:.0f} %" if self.soot is not None else "",
                f"ash {self.ash:.0f} %" if self.ash is not None else "",
                f"{self.hours_since:.1f} h since the last regeneration" if self.hours_since is not None else ""]
        load = [x for x in load if x]
        out.append("Filter: " + (", ".join(load) if load else "soot and ash load not reported") + ".")
        if self.regenerating:
            how = f" ({self.forced[len('Active: '):]})" if self.forced and self.forced.startswith("Active: ") else ""
            out.append(f"Regeneration: RUNNING{how}.")
        elif self.active is not None:
            out.append("Regeneration: not running" + (", and the engine says one is needed" if
                                                       self.active == "Needed" else "") + ".")
        if self.need_level is not None and 0 <= self.need_level <= 3:
            out.append(f"Need: {('none', 'low', 'moderate', 'high')[self.need_level]} "
                       f"(level {self.need_level} of 3).")
        if self.inhibited:
            why = (" because " + _join(self.reasons)) if self.reasons else " (no reason given)"
            out.append(f"Inhibited{why}. The engine won't start one until that changes.")
        elif self.inhibited is False:
            out.append("Not inhibited: nothing is stopping a regeneration right now.")
        else:
            out.append("Inhibited or not: not reported.")
        if self.auto:
            out.append(f"Automatic regeneration: {self.auto.lower()}.")
        lamps = [f"DPF lamp {self.lamp.lower()}" if self.lamp else "",
                 f"high exhaust temperature lamp {self.hot_lamp.lower()}" if self.hot_lamp else ""]
        lamps = [x for x in lamps if x]
        if lamps:
            out.append("Lamps: " + ", ".join(lamps) + ".")
        if self.temps:
            out.append("Exhaust: " + ", ".join(f"{n} {fmt(v, u)}" for n, v, u in self.temps) + ".")
        if self.cm1_senders:
            out.append("CM1 (the regeneration switches) is sent by " + _join([sa_name(sa) for sa in self.cm1_senders])
                       + ": the engine may take its switches from there only.")
        return out


def _join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1] if items else ""


def _latest(session, pgn: int, now: float):
    """The freshest frame of a PGN, the engine (SA 00) first: (sa, data) or None."""
    for sa, t, data in session.latest_for(pgn):
        if now - t <= FRESH:
            return sa, data
    return None


def status(session, now: float | None = None) -> Status:
    """The DPF status from the latest broadcasts (nothing is sent)."""
    now = time.time() if now is None else now
    st = Status()
    at1s, dpfc1 = _latest(session, AT1S, now), _latest(session, DPFC1, now)

    def value(frame, pgn, spn):
        sig = _signal(pgn, spn)
        if frame is None or sig is None:
            return None, None
        v = sig.decode(frame[1])
        return v, sig.text(v)

    if at1s:
        st.seen = True
        st.soot, st.ash, st.hours_since = (value(at1s, AT1S, spn)[0] for spn in (3719, 3720, 3721))
    if dpfc1:
        st.seen, st.source = True, dpfc1[0]
        st.active = value(dpfc1, DPFC1, 3700)[1]
        st.passive = value(dpfc1, DPFC1, 3699)[1]
        level, st.need = value(dpfc1, DPFC1, 3701)
        st.need_level = int(level) if level is not None else None
        inhibited = value(dpfc1, DPFC1, 3702)[0]
        st.inhibited = None if inhibited is None else inhibited == 1
        st.reasons = [words for spn, words in REASONS if value(dpfc1, DPFC1, spn)[0] == 1]
        code, st.forced = value(dpfc1, DPFC1, 4175)
        st.forced_code = int(code) if code is not None else None
        st.auto = value(dpfc1, DPFC1, 3718)[1]
        st.lamp = value(dpfc1, DPFC1, 3697)[1]
        st.hot_lamp = value(dpfc1, DPFC1, 3698)[1]
    for sig in _temp_signals():
        got = _latest(session, sig.pgn, now)
        v = sig.decode(got[1]) if got else None
        if v is not None:
            st.temps.append((sig.name, v, sig.unit))
    st.cm1_senders = [sa for sa, t, _d in session.latest_for(CM1)
                      if sa != session.tool_sa and now - t <= FRESH]
    return st


# ----------------------------------------------------------------------
# the standard regeneration request (CM1)
# ----------------------------------------------------------------------
def cm1_data(force: bool = False, inhibit: bool = False) -> bytes:
    """A CM1 payload with only the two regeneration switches set; everything else "not available".
    Byte 6 (index 5): bits 1-2 inhibit switch (SPN 3695), bits 3-4 force switch (SPN 3696)."""
    data = bytearray(b"\xff" * 8)
    data[5] = 0xF0 | (1 if inhibit else 0) | ((1 if force else 0) << 2)
    return bytes(data)


def cm1_frame(sa: int, force: bool = False, inhibit: bool = False) -> CanFrame:
    return CanFrame(build_id(CM1, sa, GLOBAL_SA, priority=6), cm1_data(force, inhibit), True)


def warning(action: str = FORCE, senders: list[int] | None = None, hold: float = HOLD) -> str:
    """What front-ends show before asking for a regeneration or stopping one."""
    if action == STOP:
        text = ("Ask the engine to stop the DPF regeneration?\n\n"
                f"This sends the standard regeneration inhibit switch (J1939 CM1) to every module for "
                f"{hold:.0f} s, as if a dash switch were pressed.\n\n"
                "  • The soot that hasn't burnt off stays in the filter.\n"
                "  • The exhaust stays hot for a while after it stops.\n"
                "  • The engine may start another regeneration on its own later.")
    else:
        text = ("Ask the engine to start a DPF regeneration (burn the soot out of the filter)?\n\n"
                f"This sends the standard regeneration force switch (J1939 CM1) to every module for "
                f"{hold:.0f} s, as if a dash switch were held. While it regenerates:\n"
                "  • the exhaust and everything near it gets very hot (600 °C / 1100 °F and more): "
                "outdoors, away from anything that can burn, people kept clear,\n"
                "  • the engine may raise its idle and sound different,\n"
                "  • let it finish (often 20-40 minutes); stopping early leaves soot in.\n\n"
                "The engine decides. It won't start while anything inhibits it (cold engine, "
                "accelerator pressed, parking brake off, in gear ...): this app shows the reasons. "
                "Some engines only take a forced regeneration from their maker's service tool.")
    if senders:
        text += ("\n\nNote: " + _join([sa_name(sa) for sa in senders]) + " already sends CM1. The engine may "
                 "only listen to that module, and its next message sets the switches back to Off.")
    return text


@dataclass
class RegenResult:
    action: str
    sent: int = 0                       # CM1 frames sent
    refused: str = ""                   # why nothing was sent
    tx_error: str | None = None
    before: Status | None = None
    after: Status | None = None
    outcome: str = ""                   # started / stopped / inhibited / unchanged / no-data
    waited: float = 0.0

    @property
    def ok(self) -> bool:
        return self.outcome in ("started", "stopped")

    def lines(self) -> list[str]:
        if self.refused:
            return [self.refused]
        if self.tx_error:
            return [f"Sending failed after {self.sent} frame(s): {self.tx_error} "
                    "(nothing ACKing on the bus? wrong bitrate?)"]
        word = "force" if self.action == FORCE else "inhibit"
        out = [f"Sent the regeneration {word} switch (CM1) {self.sent} time(s), then let it go."]
        after = self.after or Status()
        if self.outcome == "started":
            out.append(f"The engine started a regeneration ({self.waited:.1f} s later). Let it finish.")
        elif self.outcome == "stopped":
            out.append(f"The regeneration stopped ({self.waited:.1f} s later).")
        elif self.outcome == "already":
            out.append("A regeneration was already running." if self.action == FORCE
                       else "No regeneration was running.")
        elif self.outcome == "no-data":
            out.append("The engine doesn't broadcast DPFC1, so whether it took the request can't be seen "
                       "here. Watch the soot load and exhaust temperatures.")
        elif self.outcome == "inhibited":
            out.append("Nothing happened: the engine says regeneration is inhibited because "
                       + _join(after.reasons) + ".")
        else:
            out.append(f"Nothing changed in {self.waited:.0f} s: the engine didn't take the request.")
            if after.cm1_senders:
                out.append("It probably listens to CM1 from " + _join([sa_name(sa) for sa in after.cm1_senders])
                           + " only. Use the machine's own regeneration switch or menu, or its maker's "
                           "service tool.")
            else:
                out.append("This engine may not accept a forced regeneration from a scan tool's address. "
                           "Use the machine's own switch or menu, or its maker's service tool.")
        return out


def request(session, action: str = FORCE, *, hold: float = HOLD, watch: float = WATCH,
            sleep=time.sleep, clock=time.time, on_line=None) -> RegenResult:
    """Hold the regeneration force (or, for STOP, inhibit) switch, let it go, then watch DPFC1 for
    the engine's answer. Front-ends must have asked the user first (``warning()``).
    ``on_line(text)`` is told each step as it happens, for a log."""
    say = on_line or (lambda _t: None)
    r = RegenResult(action)
    if session.offline or session.listen_only:
        r.refused = "Listen-only: nothing was sent. Asking for a regeneration has to transmit."
        return r
    r.before = status(session, clock())
    say(f"Before: {r.before.short()}.")
    force, inhibit = action == FORCE, action == STOP
    t_end = clock() + hold
    while True:
        if not session.send_frame(cm1_frame(session.tool_sa, force, inhibit)):
            r.tx_error = session.health.tx_error or "the adapter refused the frame"
            say(f"Sending CM1 failed: {r.tx_error}")
            return r
        r.sent += 1
        if clock() >= t_end:
            break
        sleep(PERIOD)
    session.send_frame(cm1_frame(session.tool_sa))      # let the switch go
    t0 = clock()
    while True:
        st = status(session, clock())
        r.after, r.waited = st, clock() - t0
        if not st.seen and not (r.before and r.before.seen):
            r.outcome = "no-data"
            break
        if force and st.regenerating:
            r.outcome = "already" if r.before and r.before.regenerating else "started"
            break
        if inhibit and not st.regenerating:
            r.outcome = "stopped" if r.before and r.before.regenerating else "already"
            break
        if r.waited >= watch:
            r.outcome = "inhibited" if force and st.inhibited and st.reasons else "unchanged"
            break
        sleep(0.5)
    for line in r.lines():
        say(line)
    return r


def mark(capture, label: str) -> None:
    """Tag a request in the capture being recorded (``core.capture.Capture``), if one is."""
    from . import capture as cap
    if capture is not None and capture.state == cap.RECORDING:
        capture.add_marker(label)
