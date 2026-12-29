"""Finds a value we can ask for in what a controller broadcasts, by comparing the two.

A controller of a known maker gives some measurements when asked (the device library's ``"live"`` objects:
"motor temperature is 0x2110"). Many of them are also in the messages it sends all the time, but at a place
and in a scale its maker chose for that model. ``match`` looks for each answer in the broadcasts of the
same moment: the same number, at the same place, in every controller that has it.

One controller proves little: with a handful of small numbers on a bus, a made-up answer turns up somewhere
in one try out of three (measured on a Hyster-Yale rider with three Zapi controllers, 2026-12-29). The same
place fitting in all three is down to about one in three thousand. So ``luck`` is measured every
time, with made-up answers of about the same size against the same traffic, and goes with the result:
``sure`` below ``SURE``, a guess (marked ``?``) below ``GUESS``, nothing above that. An answer of 0 (a motor at
rest) matches everything and says nothing.

``fits`` is the check the other way round: does a layout known from another truck agree with what this
controller says itself? One that doesn't isn't used.

What was found is kept per maker, hardware and software version (``remember``), so the next session can
confirm it: found again on another day, it's confirmed.

Standard library only; no Qt, no Pygame; nothing here sends anything.
"""

import json
import os
import random
import time
from bisect import bisect_left
from dataclasses import dataclass, field

from . import config

NEAR = 0.6              # seconds between an answer and the broadcast it's compared with, at most
SURE, GUESS = 0.01, 0.05    # chance that made-up answers would have matched as well
TRIALS = 400            # made-up answers tried to measure it
RATIOS = (1.0, 0.1, 0.01, 10.0, 100.0)     # answer = broadcast x this: the same thing in another step
PLACES = tuple([(o, 2, "little") for o in range(7)] + [(o, 2, "big") for o in range(7)]
               + [(o, 1, "little") for o in range(8)])


@dataclass(frozen=True)
class Answer:
    """What a node gave for one of its objects."""

    t: float
    node: int
    name: str               # "Motor temperature"
    raw: int
    scale: float = 1.0      # raw x scale + offset = the value in ``unit``
    offset: float = 0.0
    unit: str = ""


@dataclass
class Found:
    """A broadcast place that agrees with an answer."""

    name: str
    unit: str
    pdo: int                # the TPDO (1-4) it's in
    start: int
    length: int
    order: str              # "little" / "big"
    ratio: float            # answer (raw) = broadcast (raw) x this
    scale: float            # broadcast x scale + offset = the value in ``unit``
    offset: float
    nodes: list = field(default_factory=list)       # the ones it agrees in
    luck: float = 1.0       # chance that made-up answers match this well
    signed: bool = False

    @property
    def sure(self) -> bool:
        return self.luck < SURE

    @property
    def why(self) -> str:
        n = len(self.nodes)
        many = f"{n} controllers at the same place" if n > 1 else "one controller"
        odds = "less than 1 in 400" if not self.luck else f"{100 * self.luck:.1f} %"
        return f"the same as what it answers when asked, in {many}; {odds} by chance"

    def signal(self, node: int, days: int = 1) -> dict:
        """The profile signal for one node (``core.profiles`` format, without a name prefix). It keeps its
        ``?`` until it has been found on a second day."""
        step, sure = self.scale, self.sure and days > 1
        return {"name": self.name + ("" if sure else "?"), "id": f"0x{0x080 + 0x100 * self.pdo + node:03X}",
                "start": self.start, "length": self.length, **({"order": "big"} if self.order == "big" else {}),
                **({"scale": step} if step != 1 else {}), **({"offset": self.offset} if self.offset else {}),
                **({"signed": True} if self.signed else {}), "unit": self.unit,
                "decimals": 0 if step >= 1 else 1 if step >= 0.1 else 2,
                "note": self.why + (f"; found on {days} different days" if days > 1 else "")}


def _signed(v: int, length: int) -> int:
    return v - (1 << 8 * length) if length == 2 and v >> (8 * length - 1) else v


def _near(samples: list, t: float) -> bytes | None:
    """The payload sent nearest to ``t``."""
    k = bisect_left(samples, t, key=lambda s: s[0])
    best = min((samples[j] for j in (k - 1, k) if 0 <= j < len(samples)), key=lambda s: abs(s[0] - t), default=None)
    return best[1] if best is not None and abs(best[0] - t) <= NEAR else None


def _table(answers: list, streams: dict) -> dict:
    """{(pdo, place): {index of the answer: the broadcast's number there}}, places that are always 0 left out."""
    out: dict = {}
    for i, a in enumerate(answers):
        for pdo in (1, 2, 3, 4):
            d = _near(streams.get((a.node, pdo), []), a.t)
            if d is None:
                continue
            for place in PLACES:
                o, n, order = place
                if o + n <= len(d):
                    out.setdefault((pdo, place), {})[i] = _signed(int.from_bytes(d[o:o + n], order), n)
    return {k: v for k, v in out.items() if any(v.values())}


def _agree(table: dict, nodes: list, raws: list) -> list:
    """[(nodes it agrees in, how far off, pdo, place, ratio)]: a node counts when all its answers fit and
    not every one is 0; one that has the message and disagrees costs one that agrees."""
    out = []
    for (pdo, place), seen in table.items():
        for ratio in RATIOS:
            fit: dict = {}                          # node -> [answers that fit, that don't, that were 0]
            off = 0.0
            for i, x in seen.items():
                want = raws[i]
                n = fit.setdefault(nodes[i], [0, 0, 0])
                near = max(1.0, 0.004 * abs(want))
                if not want:
                    n[2 if abs(x * ratio) <= near else 1] += 1
                    continue
                miss = abs(x * ratio - want)
                if x and ratio <= max(2.0, 0.1 * abs(want)) and miss <= max(near, 0.5 * ratio):
                    n[0] += 1
                    off += miss / abs(want)
                else:
                    n[1] += 1
            # one reading in four may miss: caught while the value was on its way to the next one
            good = {k for k, (y, no, z) in fit.items() if y and no * 3 <= y + z}
            bad = {k for k, (y, no, z) in fit.items() if no * 3 > y + z}
            if good and len(good) > len(bad):
                out.append((good, off / len(seen), pdo, place, ratio))
    return out


def _as_good(fits: list, count: int, off: float) -> bool:
    """Is there a fit in at least as many nodes, about as close?"""
    return any(len(f[0]) >= count and f[1] <= off for f in fits)


def match(answers: list[Answer], streams: dict, seed: int = 1) -> list[Found]:
    """``streams``: {(node, TPDO number): [(time, payload)]}, oldest first. ``answers`` of nodes of one maker
    (their object numbers mean the same). Each measurement found in the broadcasts, the surest first;
    one that fits two places, or a place that fits two measurements, equally well isn't given: which is
    which can't be told until they differ."""
    rng = random.Random(seed)
    fits: dict[str, list] = {}
    given: dict[str, list] = {}
    for name in dict.fromkeys(a.name for a in answers):
        mine = [a for a in answers if a.name == name]
        if not any(a.raw for a in mine):
            continue                                # at rest: 0 is everywhere
        table, nodes, raws = _table(mine, streams), [a.node for a in mine], [a.raw for a in mine]
        found = _agree(table, nodes, raws)
        if not found:
            continue
        top = max(len(f[0]) for f in found)
        close = 1.2 * min(f[1] for f in found if len(f[0]) == top) + 0.002
        # made-up answers of about this size, one per node: how often do they fit as many nodes?
        hits = 0
        for _ in range(TRIALS):
            factor = {n: rng.uniform(0.4, 1.6) for n in set(nodes)}
            fake = [round(r * factor[n]) if r else 0 for r, n in zip(raws, nodes)]
            hits += _as_good(_agree(table, nodes, fake), top, close)
        fits[name] = [f for f in found if len(f[0]) == top]
        given[name] = [mine[0], hits / TRIALS, top]
    out = []
    for name, found in fits.items():
        a, luck, top = given[name]
        if luck >= GUESS:
            continue
        # the closest; among the same bytes read another way, the plain one: two bytes, low byte first, even
        closest = min(f[1] for f in found)
        good, off, pdo, place, ratio = min((f for f in found if f[1] <= closest + 0.01), key=lambda f: (
            f[3][2] != "little", f[3][0] % 2, -f[3][1], f[4] != 1, f[1]))
        covers = lambda pl: set(range(pl[0], pl[0] + pl[1]))  # noqa: E731
        elsewhere = any(f[2] != pdo or not covers(f[3]) & covers(place) for f in found if f[1] <= off + 0.01)
        shared = any(o[2] == pdo and o[3] == place and len(o[0]) >= top and o[1] <= off + 0.01
                     for other, those in fits.items() if other != name for o in those)
        if elsewhere or shared:
            continue
        out.append(Found(name, a.unit, pdo, *place, ratio, round(ratio * a.scale, 8), a.offset, sorted(good), luck,
                         signed=place[1] == 2 and any(x.raw < 0 for x in answers if x.name == name)))
    return sorted(out, key=lambda f: (f.luck, f.pdo, f.start))


def fits(template: dict, node: int, pdo: int, answers: list[Answer], streams: dict) -> bool | None:
    """Does a layout known from elsewhere (a profile signal entry) agree with what this node answers for the
    same measurement? None: it wasn't asked, or answered 0, so nothing can be said."""
    name = str(template.get("name", "")).rstrip("? ")
    said = []
    for a in answers:
        if a.node != node or a.name.rstrip("? ") != name or a.unit != template.get("unit", ""):
            continue
        d = _near(streams.get((node, pdo), []), a.t)
        o, n = int(template.get("start", 0)), int(template.get("length", 1))
        if d is None or template.get("bits") or o + n > len(d) or not a.raw:
            continue
        raw = int.from_bytes(d[o:o + n], template.get("order", "little"))
        if template.get("signed"):
            raw = _signed(raw, n)
        step = float(template.get("scale", 1))
        got, want = raw * step + float(template.get("offset", 0)), a.raw * a.scale + a.offset
        said.append(abs(got - want) <= max(1.5 * max(step, a.scale), 0.02 * abs(want)))
    return all(said) if said else None


# --- what was learned before ---------------------------------------------------------------------
def path() -> str:
    return os.path.join(config.config_dir(), "learned", "layouts.json")


def load(file: str | None = None) -> dict:
    try:
        with open(file or path(), encoding="utf-8") as f:
            doc = json.load(f)
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def _key(vendor: int | None, hardware: str, software: str) -> str:
    return f"{vendor or 0:08X} {hardware or '?'} {software or '?'}"


def remember(found: Found, vendor: int | None, hardware: str, software: str, *, file: str | None = None,
             now: float | None = None) -> int:
    """Keep a find for this kind of controller. Returns on how many different days it has been found."""
    file = file or path()
    doc = load(file)
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    rows = doc.setdefault(_key(vendor, hardware, software), [])
    where = {"pdo": found.pdo, "start": found.start, "length": found.length, "order": found.order}
    row = next((r for r in rows if r["name"] == found.name and all(r.get(k) == v for k, v in where.items())), None)
    if row is None:
        row = {"name": found.name, "unit": found.unit, **where, "scale": found.scale, "offset": found.offset,
               **({"signed": True} if found.signed else {}), "days": []}
        rows.append(row)
    if day not in row["days"]:
        row["days"].append(day)
    os.makedirs(os.path.dirname(file), exist_ok=True)
    tmp = file + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1, ensure_ascii=False)
    os.replace(tmp, file)
    return len(row["days"])


def known(vendor: int | None, hardware: str, software: str, *, file: str | None = None) -> list[dict]:
    """What was found on this kind of controller before."""
    return list(load(file).get(_key(vendor, hardware, software), []))
