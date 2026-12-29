"""Which values follow a control: they moved each time the technician was told to act, and went back
each time they were told to let go.

A bus carries thousands of bits that change by themselves, so "it changed while the lever was held"
says little: on a parked 2019 F-550 (2,000 frames a second, capture f550-20261228) about 27 bits
do that by chance in any seven seconds. Asked twice, with a look at whether each went *back*, chance
leaves one bit in a hundred tries (measured with cues at random moments and nobody touching anything;
forklift captures the same).

``judge`` takes what each message carried and the ``Cue`` windows (told to act, told to let go) and gives
the ``Follower``s: single bits, neighbouring bits that make one position (a switch with several), and
numbers that leave their resting band the same way every time. A person needs a moment to react, so
the first ``REACT`` seconds after each cue don't count; how long after the cue each one moved is
kept (``lag``), since a control's own message moves before the ones that answer to it.

It works on whole payloads as integers, so a pass over a busy car's bus takes a few hundredths of a
second. Standard library only; no Qt, no Pygame.
"""

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from statistics import median

from . import places

REACT = 2.0             # seconds a person may take after a cue before the value has to be there: reading it, moving
                        # a foot, and the message's own pace took 1.3 s on a real truck
STEADY = 0.95           # share of a window's frames a bit has to agree in
GLIDES = 5              # different values a number shows on its way: fewer, and it may as well be flags
APART = 3.0             # a number has to leave its resting band by this many times the band's own width


@dataclass(frozen=True)
class Cue:
    start: float
    end: float
    on: bool                # told to do it (else: hands off / let go)
    react: float = REACT    # not judged for this long after ``start``


@dataclass(frozen=True)
class Follower:
    stream: tuple
    where: str
    rest: int
    held: int
    rounds: int             # times it was told to move, and did
    lag: float              # seconds after the cue it moved, typically
    number: bool = False


def _window(times: list, cue: Cue) -> tuple[int, int]:
    """(first, one past the last) sample inside the judged part of a cue. The sample just before counts
    too: a message sent only when it changes still holds its last value."""
    a, b = bisect_left(times, cue.start + min(cue.react, (cue.end - cue.start) * 0.7)), bisect_right(times, cue.end)
    return (a, b) if b > a else (max(0, b - 1), b)


def _steady_bits(xs: list[int], full: int) -> tuple[int, int]:
    """(bits set, bits clear) through nearly all of a window."""
    ones, zeros = full, full
    for x in xs:
        ones &= x
        zeros &= ~x
    loose = full & ~(ones | zeros)
    if loose and len(xs) >= 20:                     # forgive a stray frame
        for k in range(full.bit_length()):
            if loose >> k & 1:
                share = sum(x >> k & 1 for x in xs) / len(xs)
                if share >= STEADY:
                    ones |= 1 << k
                elif share <= 1 - STEADY:
                    zeros |= 1 << k
    return ones, zeros


def _lag(times: list, values: list, cues: list[Cue], rest: int) -> float:
    """The usual time from 'do it' to the first sample away from rest."""
    out = []
    for c in cues:
        if c.on:
            a, b = bisect_left(times, c.start), bisect_right(times, c.end)
            t = next((times[i] for i in range(a, b) if values[i] != rest), None)
            if t is not None:
                out.append(t - c.start)
    return median(out) if out else 0.0


def _switches(key: tuple, times: list, data: list[bytes], cues: list[Cue], spans: list, whole: bool,
              taken: set) -> list[Follower]:
    """Bits that were one thing at every rest and the other every time it was held. ``whole``: a value is
    expected, so three or more in one byte are the byte (a lever that reads 0 or 156), not flags."""
    n = len(data[0])
    full = (1 << n * 8) - 1
    xs = [int.from_bytes(d, "little") for d in data]
    up = down = full
    for c, (a, b) in zip(cues, spans):
        ones, zeros = _steady_bits(xs[a:b], full)
        up &= ones if c.on else zeros
        down &= zeros if c.on else ones
        if not up | down:
            return []
    out, rounds = [], sum(c.on for c in cues)
    k, both = 0, up | down
    for b in taken:
        both &= ~(1 << b)
    for i in range(n) if whole else ():
        if (both >> i * 8 & 0xFF).bit_count() >= 3:
            both &= ~(0xFF << i * 8)
            vals = [d[i] for d in data]
            a, b = spans[0]
            rest = int(median(vals[a:b]))
            held = int(median([v for c, (a, b) in zip(cues, spans) if c.on for v in vals[a:b]]))
            out.append(Follower(key, f"b{i}", rest, held, rounds, _lag(times, vals, cues, rest), True))
    while k < n * 8:
        if not both >> k & 1:
            k += 1
            continue
        j = k + 1
        while j < n * 8 and both >> j & 1 and j % 8:    # neighbours in one byte: one position
            j += 1
        width = j - k
        where = f"b{k // 8}.{k % 8}" + (f":{width}" if width > 1 else "")
        mask = (1 << width) - 1
        rest, held = down >> k & mask, up >> k & mask
        out.append(Follower(key, where, rest, held, rounds, _lag(times, [x >> k & mask for x in xs], cues, rest)))
        k = j
    return out


def _number(key: tuple, where: str, times: list, data: list[bytes], cues: list[Cue], spans: list) -> Follower | None:
    """A number that left its resting band the same way every time it was asked for."""
    p = places.parse(where)
    vals = [p.read(d) for d in data]
    if None in vals or len(set(vals)) < GLIDES:
        return None
    rests = [v for c, (a, b) in zip(cues, spans) if not c.on for v in sorted(vals[a:b])[(b - a) // 20:
                                                                                     (b - a) - (b - a) // 20 or None]]
    helds = [median(vals[a:b]) for c, (a, b) in zip(cues, spans) if c.on]
    if not rests or not helds:
        return None
    lo, hi = min(rests), max(rests)
    steps = [abs(b - a) for a, b in zip(vals, vals[1:]) if a != b]
    if p.bits <= 8 and median(steps) * 4 > max(vals) - min(vals):
        return None                                 # jumps from one value to another: flags side by side
    room = max(3, APART * (hi - lo))
    if all(h >= hi + room for h in helds) or all(h <= lo - room for h in helds):
        rest = int(median(rests))
        moved = [v if v > hi or v < lo else rest for v in vals]
        return Follower(key, where, rest, int(median(helds)), len(helds), _lag(times, moved, cues, rest), True)
    return None


@dataclass(frozen=True)
class Position:
    """A field with a different, steady value for each position a switch was put in."""

    stream: tuple
    where: str
    values: tuple           # one per position, in the order they were asked for
    lag: float


def positions(streams: dict, cues: list[Cue], numbers: dict | None = None) -> list[Position]:
    """Fields that tell a switch's positions apart. ``cues``: one per position, in order, and the first
    position once more at the end (it has to read the same again)."""
    out = []
    for key, samples in streams.items():
        n = min((len(d) for _t, d in samples), default=0)
        if not n:
            continue
        times, xs = [t for t, _d in samples], [int.from_bytes(d[:n], "little") for _t, d in samples]
        spans = [_window(times, c) for c in cues]
        if any(b <= a for a, b in spans):
            continue
        full = (1 << n * 8) - 1
        steady, on, seen = full, full, []
        for a, b in spans:
            ones, zeros = _steady_bits(xs[a:b], full)
            steady &= ones | zeros
            on &= ones
            seen.append(ones)
        off = full
        for ones in seen:
            off &= ~ones
        moved = steady & ~on & ~off
        taken = set().union(*(places.parse(w).covers for w in (numbers or {}).get(key, ())
                              if places.parse(w).bits > 8 or not places.parse(w).whole_bytes), frozenset())
        k = 0
        while k < n * 8:
            if not moved >> k & 1:
                k += 1
                continue
            j = k + 1
            while j < n * 8 and moved >> j & 1 and j % 8:
                j += 1
            mask = (1 << (j - k)) - 1
            values = [ones >> k & mask for ones in seen]
            if values[0] == values[-1] and len(set(values)) == len(values) - 1 and not taken & set(range(k, j)):
                where = f"b{k // 8}.{k % 8}" + (f":{j - k}" if j - k > 1 else "")
                lag = _lag(times, [x >> k & mask for x in xs], [Cue(c.start, c.end, True) for c in cues[1:2]],
                           values[0])
                out.append(Position(key, where, tuple(values[:-1]), lag))
            k = j
    out.sort(key=lambda p: (p.lag, p.stream[1], p.where))
    return out


def judge(streams: dict, cues: list[Cue], numbers: dict | None = None, value: bool = False) -> list[Follower]:
    """``streams``: {stream key: [(time, payload)]}; ``numbers``: {stream key: [where, ...]}, the fields that
    may be numbers (``FieldWatch.numbers``); ``value``: the control is expected to move a number, not a switch.
    The ones that moved first come first."""
    if not any(c.on for c in cues) or not any(not c.on for c in cues):
        return []
    out = []
    for key, samples in streams.items():
        n = min((len(d) for _t, d in samples), default=0)
        if not n:
            continue
        times, data = [t for t, _d in samples], [d[:n] for _t, d in samples]
        spans = [_window(times, c) for c in cues]
        if any(b <= a for a, b in spans):
            continue                                # silent before the first cue: nothing to compare with
        taken: set = set()
        for w in (numbers or {}).get(key, ()):
            f = _number(key, w, times, data, cues, spans)
            if f is not None:
                taken |= places.parse(w).covers
                out.append(f)
        out += _switches(key, times, data, cues, spans, value, taken)
    out.sort(key=lambda f: (f.lag, f.stream[1], f.where))
    return out
