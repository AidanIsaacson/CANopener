"""An electric truck's battery voltage, watched while it's being read: which battery it is, and when it's too low.

A lead-acid battery that drops under about 1.7 V a cell is flat, worn out or badly connected, however hard it's
working, and a truck on one throws communication and logic faults that send people looking in the wrong place. So:

* **Which battery.** The first ``SETTLE`` seconds of readings say (``BANDS``): 36 to 40 V is a 36 V truck. It stays that
  until the connection ends: a sagging 36 V battery must not turn into a 24 V one. ``battery.truck`` in the
  settings overrides it (24, 36, 48; 0 = no alarm).
* **Too low.** Under ``LIMITS`` (1.7 V a cell, in round numbers) for ``HOLD`` seconds, or in two readings running when
  they come slower. Under half the battery's voltage is a key turned off, not a battery.
* **Dismissed.** No notice for ``QUIET`` seconds, even for a new dip, and no more sound until the next connection.
  Low values stay red on Live all the while.
* **Over.** Once it has been ``CLEAR`` volts above the limit for ``STEADY`` seconds.

Only values that are the battery's (``is_pack``: battery, keyswitch, supply), from the bus's own messages or
answers to what's being asked (Live data has to be open for those). Nothing is asked for here. A machine with an
engine is left alone: a starter pulls a good 24 V system lower than this. Standard library only.
"""

import re
from collections import deque
from dataclasses import dataclass, field
from functools import lru_cache

from .. import canopen as protocol
from ..j1939.signals import all_signals, id_signals
from . import canopen

SETTING = "battery.truck"
CHOICES = [("Auto", "auto"), ("24 V", 24), ("36 V", 36), ("48 V", 48), ("No alarm", 0)]
LIMITS = {24: 20.0, 36: 30.0, 48: 40.0}         # volts: about 1.7 a cell (12, 18 and 24 cells)
BANDS = [(18.0, 28.5, 24), (28.5, 42.0, 36), (42.0, 60.0, 48)]     # what it read when first seen -> which it is
SETTLE = 3.0            # seconds of readings before it's decided
HOLD = 0.3              # seconds under the limit, with at least two readings
CLEAR, STEADY = 1.0, 2.0
FRESH = 3.0             # seconds: an older reading says nothing about now
AGAIN = 10.0            # seconds between two alarms' sounds
QUIET = 300.0           # seconds without the notice once it's been dismissed, whatever the voltage does
SHOW = 6.0              # seconds the notice stays up at least: a dip is over before anyone looks
ENGINE = 0xF004         # J1939 engine speed

_IS = re.compile(r"\b(battery|key ?switch|key|supply)\b.*\b(voltage|volts)\b", re.I)
_NOT = re.compile(r"\b(cell|cells|per|min|max|minimum|maximum|threshold|limit|nominal|output|sensor|charger|backup|"
                  r"5 ?v|12 ?v|empty|full|reset|adjust)\b", re.I)


@lru_cache(maxsize=2048)
def is_pack(name: str, unit: str) -> bool:
    """Whether a value called ``name`` is the battery's own voltage."""
    return unit == "V" and bool(_IS.search(name)) and not _NOT.search(name)


@dataclass
class Reading:
    name: str
    volts: float
    t: float


def readings(session) -> dict[tuple, Reading]:
    """The battery voltages ``session`` has at the moment, keyed as ``core.live`` keys its rows."""
    out: dict[tuple, Reading] = {}

    def add(sig, src, data, t):
        v = sig.decode(data)
        if isinstance(v, (int, float)):
            out[(sig.key, src)] = Reading(sig.name, float(v), t)
    wanted = [s for s in all_signals() if s.can_id is None and is_pack(s.name, s.unit)]
    by_id = [(cid, s) for cid, sigs in id_signals().items() for s in sigs if is_pack(s.name, s.unit)]
    reads = [s for s in list(protocol.READS) if is_pack(s.name, s.unit)]
    with session.lock:
        if any(pgn == ENGINE for pgn, _sa in session.latest):
            return {}
        j1939 = [(s, sa, d, t) for (pgn, sa), (t, d) in session.latest.items() for s in wanted
                 if s.pgn == pgn and s.accepts(sa)] if wanted else []
        std = [(s, canopen.id_src(cid), *reversed(session.latest_std[cid])) for cid, s in by_id
               if cid in session.latest_std]
        nodes = session.canopen.nodes
        asked = [(s, canopen.node_src(s.read[0]), n.od[s.read[1:]], n.od_t.get(s.read[1:], 0.0)) for s in reads
                 if (n := nodes.get(s.read[0])) is not None and s.read[1:] in n.od]
    for sig, src, data, t in [*j1939, *std, *asked]:
        add(sig, src, data, t)
    return out


@dataclass
class _Source:
    recent: deque = field(default_factory=lambda: deque(maxlen=64))    # (t, volts), the last SETTLE seconds
    below: list = field(default_factory=list)                           # (first, last) time under the limit, in a row
    worst: float = 0.0                                                  # the lowest of those


@dataclass
class Alarm:
    """One stretch of low voltage."""
    name: str
    volts: float                # now, or the last low one
    lowest: float
    since: float
    last_low: float


class PackWatch:
    """Fed ``readings`` a few times a second (``update``). ``low``: the keys under the limit right now, for the
    live views to highlight. ``alarm``: what to show, until it's over and has been up for ``SHOW`` seconds."""

    def __init__(self):
        self.reset()

    def reset(self):
        """Another connection, maybe another truck."""
        self.found = 0                  # the battery its first readings said it is
        self.seen = 0.0                 # what those readings were
        self.low: set[tuple] = set()
        self.marked: set[tuple] = set()     # low since the alarm began: highlighted until it's over
        self.alarm: Alarm | None = None
        self._first: float | None = None
        self._first_seen: list[float] = []
        self._sources: dict[tuple, _Source] = {}
        self._ok_since: float | None = None
        self._sounded = 0.0
        self._now = 0.0
        self._quiet_until = 0.0         # dismissed: no notice before this
        self._hushed = False            # dismissed once on this connection: no more sound

    def nominal(self, setting="auto") -> int:
        return self.found if setting == "auto" else int(setting or 0)

    def update(self, got: dict[tuple, Reading], now: float, setting="auto") -> bool:
        """Take in the latest readings. True when an alarm starts and should be heard."""
        self._now = now
        fresh = {k: r for k, r in got.items() if now - r.t < FRESH}
        for k, r in fresh.items():
            s = self._sources.setdefault(k, _Source())
            if not s.recent or s.recent[-1][0] != r.t:
                s.recent.append((r.t, r.volts))
                if not self.found and r.volts >= BANDS[0][0]:
                    self._first = now if self._first is None else self._first
                    self._first_seen.append(r.volts)
                self._judge(s, r, self.nominal(setting))
        if not self.found and self._first is not None and now - self._first >= SETTLE:
            v = sorted(self._first_seen)[len(self._first_seen) // 2]
            self.found, self.seen = next((n for lo, hi, n in BANDS if lo <= v < hi), 0), v
            if not self.found:
                self._first, self._first_seen = None, []        # nothing we know: look again
        limit = LIMITS.get(self.nominal(setting))
        if limit is None:
            self.low, self.marked, self.alarm = set(), set(), None
            return False
        self.low = {k for k, r in fresh.items() if limit > r.volts >= self.nominal(setting) / 2}
        low = [(k, fresh[k]) for k in self.low if len(b := self._sources[k].below) > 1 and b[-1] - b[0] >= HOLD]
        if low:
            self.marked |= {k for k, _r in low}
            _k, r = min(low, key=lambda x: x[1].volts)
            self._ok_since = None
            new = self.alarm is None
            if new:
                self.alarm = Alarm(r.name, r.volts, r.volts, now, now)       # (its lowest may be behind it already)
            a = self.alarm
            a.name, a.volts, a.last_low = r.name, r.volts, now
            a.lowest = min(a.lowest, *(self._sources[k].worst for k, _r in low))
            if new and not self._hushed and now - self._sounded >= AGAIN:
                self._sounded = now
                return True
        elif self.alarm is not None:
            if fresh and any(r.volts < limit + CLEAR for r in fresh.values() if r.volts >= self.nominal(setting) / 2):
                self._ok_since = None                   # hanging about the limit: not over
            elif self._ok_since is None:
                self._ok_since = now
            if self._ok_since is not None and now - self._ok_since >= STEADY \
                    and (now < self._quiet_until or now - self.alarm.last_low >= SHOW):
                self.alarm, self.marked = None, set()
        return False

    def _judge(self, s: _Source, r: Reading, nominal: int):
        limit = LIMITS.get(nominal)
        if limit is not None and limit > r.volts >= nominal / 2:
            s.worst = min(s.worst, r.volts) if s.below else r.volts
            s.below = [s.below[0], r.t] if s.below else [r.t]
        else:
            s.below = []

    def notice(self, setting="auto") -> tuple[str, str]:
        """``text`` while it has to be seen, else ("", ""): nothing wrong, or dismissed a moment ago."""
        return ("", "") if self.alarm is None or self._now < self._quiet_until else self.text(setting)

    def dismiss(self):
        """The notice was read (either of its buttons)."""
        self._quiet_until, self._hushed = self._now + QUIET, True

    def keys(self) -> list[tuple]:
        """Every battery voltage it watches, the low ones first: what "View" opens on Live."""
        return sorted(self._sources, key=lambda k: k not in self.marked)

    def text(self, setting="auto") -> tuple[str, str]:
        """(headline, the line under it) for the notice."""
        a, n = self.alarm, self.nominal(setting)
        if a is None:
            return "", ""
        low = f" (lowest {a.lowest:.1f} V)" if a.lowest < a.volts - 0.05 else ""
        why = f"{self.seen:.0f} V when connected" if setting == "auto" else "set in Settings"
        return (f"Battery low: {a.volts:.1f} V{low}",
                f"{a.name}. Under {LIMITS[n]:.0f} V is too low for a {n} V truck ({why}), even under load.")
