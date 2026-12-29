"""Where a value sits in a message, as a short text (``where``), and how to read it from there.

===========  ==========================================================================
``b3``       byte 3 (counted from 0)
``w2le``     two bytes from byte 2, low byte first (``w2be``: high byte first)
``b3.5``     one bit: bit 5 of byte 3 (0 = the lowest)
``b3.5:2``   a group of bits, the lowest at bit 5 of byte 3; it runs on upwards (low byte first)
``m3.4:13``  13 bits, the *highest* at bit 4 of byte 3; it runs on downwards (high byte first), the
             way many cars pack their values
===========  ==========================================================================

``numbers`` finds where the numbers in a message start and end, from how often each bit flips: the
lowest bit of a number changes most, and the higher ones less and less. Standard library only.
"""

import re
from dataclasses import dataclass

_WHERE = re.compile(r"w(\d+)(le|be)|([bm])(\d+)(?:\.([0-7])(?::(\d+))?)?")


@dataclass(frozen=True)
class Place:
    start: int              # the first byte
    bit: int                # its lowest bit there (high byte first: its highest)
    bits: int
    big: bool = False       # high byte first

    @property
    def single(self) -> bool:
        return self.bits == 1

    @property
    def whole_bytes(self) -> bool:
        return self.bits % 8 == 0 and self.bit == (7 if self.big else 0)

    @property
    def end(self) -> int:
        """The byte after its last one."""
        return self.start + ((7 - self.bit if self.big else self.bit) + self.bits + 7) // 8

    @property
    def covers(self) -> frozenset:
        """Every bit it uses, as byte x 8 + bit (0 = the lowest)."""
        if not self.big:
            return frozenset(range(self.start * 8 + self.bit, self.start * 8 + self.bit + self.bits))
        top = self.start * 8 + 7 - self.bit
        return frozenset(k // 8 * 8 + 7 - k % 8 for k in range(top, top + self.bits))

    def read(self, data: bytes) -> int | None:
        if self.end > len(data):
            return None
        raw = int.from_bytes(data[self.start:self.end], "big" if self.big else "little")
        shift = (self.end - self.start) * 8 - (7 - self.bit) - self.bits if self.big else self.bit
        return raw >> shift & ((1 << self.bits) - 1)

    def words(self) -> str:
        """For a technician, counted from 1 like J1939 documents: 'byte 2 bit 3', 'bytes 3-4'."""
        first, last = self.start + 1, self.end
        high = " (high byte first)" if self.big and last > first else ""
        if self.whole_bytes:
            return (f"byte {first}" if last == first else f"bytes {first}-{last}") + high
        if self.single:
            return f"byte {first} bit {self.bit + 1}"
        if last == first:
            low = self.bit - self.bits + 1 if self.big else self.bit
            return f"byte {first} bits {low + 1}-{low + self.bits}"
        return f"bytes {first}-{last}, {self.bits} bits from bit {self.bit + 1}{high}"


def parse(where: str) -> Place | None:
    m = _WHERE.fullmatch(where)
    if not m:
        return None
    if m[1] is not None:
        return Place(int(m[1]), 7, 16, True) if m[2] == "be" else Place(int(m[1]), 0, 16)
    start = int(m[4])
    if m[5] is None:
        return Place(start, 0, 8) if m[3] == "b" else None
    if m[3] == "m":
        return Place(start, int(m[5]), int(m[6]), True) if m[6] else None
    return Place(start, int(m[5]), int(m[6] or 1))


def where_of(p: Place) -> str:
    """The text for a place, the short way when it's a whole byte or a byte pair."""
    if p.whole_bytes and p.bits == 8:
        return f"b{p.start}"
    if p.whole_bytes and p.bits == 16:
        return f"w{p.start}{'be' if p.big else 'le'}"
    if p.big and p.end == p.start + 1:              # inside one byte both orders are the same
        p = Place(p.start, p.bit - p.bits + 1, p.bits)
    if p.big:
        return f"m{p.start}.{p.bit}:{p.bits}"
    return f"b{p.start}.{p.bit}" + (f":{p.bits}" if p.bits > 1 else "")


def extract(where: str, data: bytes) -> int | None:
    """The raw value of a field from a payload (None when the payload is too short)."""
    p = parse(where)
    return p.read(data) if p is not None else None


def place_words(where: str) -> str:
    """'b1.2' -> 'byte 2 bit 3', 'w2le' -> 'bytes 3-4', 'm3.4:13' -> 'bytes 4-5, 13 bits from bit 5 ...'."""
    p = parse(where)
    return p.words() if p is not None else where


def profile_keys(where: str) -> dict:
    """The profile signal keys for a place: ``start`` with ``length`` / ``order``, or ``bit`` / ``bits``."""
    p = parse(where)
    if p is None:
        raise ValueError(f"not a field: {where!r}")
    if p.whole_bytes and p.bits in (8, 16):
        return {"start": p.start, "length": p.bits // 8, **({"order": "big"} if p.big else {})}
    return {"start": p.start, "bit": p.bit, "bits": p.bits, **({"order": "big"} if p.big else {})}


# --- where numbers start and end -----------------------------------------------------------------
DROP = 0.6              # the next bit flips less than this share as often: another value starts there
MOVED = 6               # flips of its busiest bit below which there isn't enough to judge a number by
CARRIES = 0.7           # share of the upper part's single steps the lower part must wrap round at, to be one number
ENOUGH = 10             # such steps before that evidence may join two parts the flips say are separate


def _flips(changed: list[int], bits: int) -> list[int]:
    """Per bit (0 = the first on the wire, the highest), how often it changed."""
    if not changed:
        return [0] * bits
    rows = [format(c, f"0{bits}b") for c in changed]
    return [col.count("1") for col in map("".join, zip(*rows))]


def _wraps(xs: list[int], total: int, top: int, mid: int, end: int) -> tuple[int, int]:
    """Do bits top..mid-1 and mid..end-1 make one number? Counting up past the lower part's end puts one
    on the upper part and drops the lower one back (99 -> 100), and the reverse going down; two values
    that sit side by side don't. (single steps of the upper part, those where the lower one wrapped)."""
    low, width = end - mid, end - top
    vals = [x >> (total - end) & ((1 << width) - 1) for x in xs]
    n = wrapped = 0
    for a, b in zip(vals, vals[1:]):
        step = (b >> low) - (a >> low)
        if step in (1, -1):
            n += 1
            wrapped += ((b & (1 << low) - 1) - (a & (1 << low) - 1)) * step < 0
    return n, wrapped


def _split(xs: list[int], bits: int) -> list[tuple[int, int]]:
    """(first bit, one past the last) of each number, reading the message high byte first."""
    flips = _flips([a ^ b for a, b in zip(xs, xs[1:]) if a != b], bits)
    out, k = [], 0
    while k < bits:
        if not flips[k]:
            k += 1
            continue
        j = k + 1
        while j < bits and flips[j]:
            drop = flips[j] < DROP * flips[j - 1]
            if drop or j % 8 == 0:
                n, wrapped = _wraps(xs, bits, k, j, min(bits, (j // 8 + 1) * 8))
                if (n < ENOUGH or wrapped < 0.9 * n) if drop else (n >= 3 and wrapped < CARRIES * n):
                    break                           # another value starts here
            j += 1
        if max(flips[k:j]) >= MOVED:
            out.append((k, j))
        k = j
    return out


def _rough(vals: list[int]) -> float:
    span = max(vals) - min(vals)
    return sum(abs(b - a) for a, b in zip(vals, vals[1:])) / max(1, len(vals) - 1) / span if span else 0.0


def _plain(where: str, payloads: list[bytes]) -> str:
    """The whole byte or byte pair instead, when that reads the same: the bits beside the number never
    moved (and, in a pair, are 0)."""
    p = parse(where)
    n = p.end - p.start
    if n > 2 or p.whole_bytes:
        return where
    whole = f"b{p.start}" if n == 1 else f"w{p.start}{'be' if p.big else 'le'}"
    w = parse(whole)
    used = sum(1 << (b % 8 + 8 * ((p.end - 1 - b // 8) if p.big else (b // 8 - p.start))) for b in p.covers)
    beside = {w.read(d) & ~used for d in payloads}
    return whole if len(beside) == 1 and (n == 1 or (beside == {0} and used & 1)) else where


def numbers(payloads: list[bytes]) -> list[str]:
    """The places of the numbers in a message (``b3``, ``w2be``, ``m3.4:13``, ``b4.1:7`` ...), from
    same-length payloads, oldest first."""
    if len(payloads) < 8 or not payloads[0]:
        return []
    n = len(payloads[0])
    found: list[tuple[float, bool, str]] = []
    for big in (True, False):
        xs = [int.from_bytes(p if big else p[::-1], "big") for p in payloads]
        for top, end in _split(xs, n * 8):
            while top % 8 and not any(x >> (n * 8 - top) & 1 for x in xs):
                top -= 1                            # always 0 so far: room for the number to grow into
            width = end - top
            one = top // 8 == (end - 1) // 8
            if width < 3 or (one and not big):      # inside one byte both orders are the same
                continue
            first = top // 8 if big else n - 1 - (end - 1) // 8
            if one:
                low = 7 - (end - 1) % 8
                where = f"b{first}" if width == 8 else f"b{first}.{low}:{width}"
            elif big:
                where = f"w{first}be" if width == 16 and not top % 8 else f"m{first}.{7 - top % 8}:{width}"
            else:
                low = 7 - (end - 1) % 8
                where = f"w{first}le" if width == 16 and not low else f"b{first}.{low}:{width}"
            where = _plain(where, payloads)
            p = parse(where)
            found.append((_rough([p.read(d) for d in payloads]), one, where))
    out, used = [], set()
    for _r, _one, where in sorted(found, key=lambda f: (f[0], f[2])):
        if not used & parse(where).covers:
            used |= parse(where).covers
            out.append(where)
    return sorted(out)
