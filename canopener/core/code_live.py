"""Which live values go with a J1939 or CANopen fault code: a short, ordered group to watch,
so a front-end can jump from the code to everything that helps judge it (as ``obd.dtc_pids``
does for a car's codes).

J1939: the code's own SPN, then the standard SPNs that go with it (``SPN_GROUPS``, our own
engineering judgment over SAE-standard parameters, nothing copied), then the supply voltages for a
voltage-type failure (FMI 3 / 4), then engine speed for what the machine was doing. A profile can
add its own for a maker's codes (``"watch"``).

CANopen: what the node's device-library entry or the profile names for that code (``"watch"``),
else by the CiA 301 class of the code: a temperature error shows the temperatures that node
sends, a voltage error its voltages, a current error its currents. The class match is a guess
(a node sending three temperatures shows all three) and says so.

``resolve`` takes a live model (``core.live.LiveData``) and returns the rows that are on the bus,
what's known but not broadcast, and why these were picked, in words. Qt / Pygame-free.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..j1939.signals import all_signals
from . import devices
from .canopen import node_src

ENGINE_SPEED = 190
BATTERY, KEYSWITCH = 168, 158
VOLTAGE_FMIS = (3, 4)       # voltage above normal / shorted high, below normal / shorted low

# SPN -> the standard SPNs worth watching beside it, most telling first. Only SPNs CANopener
# decodes (j1939/signals.py); a test checks.
SPN_GROUPS: dict[int, tuple[int, ...]] = {
    # engine: lubrication
    100: (175, 98, 1208, 99, 110),                  # oil pressure: oil temp, level, filter
    98: (100, 175),
    99: (100, 1208, 175),
    175: (100, 110, 1135),
    164: (100, 175),                                # injection control pressure (HEUI): oil
    # engine: cooling
    110: (111, 109, 1639, 975, 175, 171, 92),       # coolant temp: level, pressure, fan, load
    111: (110, 109),
    109: (110, 111),
    1639: (110, 975, 986, 977),
    # engine: air
    102: (105, 106, 103, 132, 107, 92),             # boost
    103: (102, 104, 176),
    104: (100, 176),
    105: (102, 52, 172, 171),
    106: (107, 102, 108),
    107: (106, 132, 102),
    108: (102, 106),
    132: (102, 106, 107),
    52: (102, 105, 171, 1134),
    171: (172, 105),
    172: (171, 105, 1172),
    22: (101, 92),
    101: (22, 92),
    # engine: fuel
    94: (95, 174, 157, 183),                        # fuel delivery pressure: filter, temp, rail
    95: (94, 174, 97),
    97: (94, 95, 174),                              # water in fuel: the fuel system around it
    96: (38, 183),
    157: (94, 1349, 183, 174),
    174: (94, 183),
    # engine: control
    190: (513, 92, 91, 515),
    91: (29, 558, 512),
    29: (91, 558),
    51: (91, 3464),
    173: (3241, 3242, 102, 92),
    411: (2659, 412, 102),
    412: (2659, 411, 110),
    1136: (168, 171),
    # electrical
    168: (167, 158, 115, 114),                      # battery: charging, keyswitch, currents
    167: (168, 115, 114, 589, 158),
    158: (168, 167),
    114: (168, 167, 115),
    115: (167, 168, 589),
    # aftertreatment
    3719: (3251, 3720, 3721, 3242, 3246, 3236, 3700, 3701, 3702, 3716, 3707, 92),    # DPF soot load
    3720: (3719, 3251, 3721),
    3251: (3719, 3236, 3242, 3246, 81),
    81: (3251, 3242, 3719, 3236),
    3241: (4765, 4766, 3242, 3700),
    3242: (4766, 3246, 3249, 3251, 3700),
    3245: (3242, 3246, 3251, 3700),
    3246: (3242, 3251, 3700),
    4765: (4766, 3241, 3242, 3700),
    4766: (4765, 3241, 3242, 3700),
    1761: (3031, 3516, 3226),                       # DEF level: temp, quality, NOx out
    3031: (1761, 3515, 171),
    3516: (1761, 3226, 3216),
    3216: (3226, 4360, 4363, 3516, 1761),
    3226: (3216, 4360, 4363, 3516, 1761),
    4360: (4363, 3216, 3226, 1761),
    4363: (4360, 3216, 3226, 1761),
    # transmission / driveline
    127: (177, 124, 126, 161, 191),
    177: (127, 124, 573, 161),
    124: (177, 127),
    126: (127, 177),
    161: (191, 523, 573),
    191: (161, 84, 523),
    84: (191, 904),
    # hydraulics
    1762: (1638,),
    1638: (1762, 110, 171),
}

# CiA 301 EMCY classes (the code's top hex digit) -> the units of the values that class is about.
EMCY_UNITS = {0x2: ("A",), 0x3: ("V",), 0x4: ("°C", "°F")}
EMCY_WORD = {0x2: "current", 0x3: "voltage", 0x4: "temperature"}


@dataclass
class Code:
    """A fault code to find live values for: J1939 (``spn``, ``fmi``, ``sa``) or CANopen
    (``node``, ``emcy``)."""
    spn: int | None = None
    fmi: int | None = None
    sa: int | None = None
    node: int | None = None
    emcy: int | None = None

    @property
    def canopen(self) -> bool:
        return self.node is not None


@dataclass
class Related:
    keys: list = field(default_factory=list)        # live-model rows on the bus, the code's own first
    missing: list[str] = field(default_factory=list)  # named values that aren't on the bus
    why: str = ""                                   # how these were picked, in words
    guess: bool = False                             # picked by a rule of thumb (CANopen class)


def _names() -> dict[int, str]:
    out: dict[int, str] = {}
    for s in all_signals():
        if s.spn is not None:
            out.setdefault(s.spn, s.name)
    return out


def j1939_spns(spn: int, fmi: int | None = None, profile=None) -> list[int | str]:
    """The values to watch for a J1939 code, in order: SPNs (ints) and signal names (strings,
    from a profile's ``"watch"``). The code's own SPN first, engine speed last."""
    out: list[int | str] = [spn]
    out += list(getattr(profile, "watch_spns", {}).get(spn, ()))
    out += SPN_GROUPS.get(spn, ())
    if fmi in VOLTAGE_FMIS:
        out += [BATTERY, KEYSWITCH]
    out.append(ENGINE_SPEED)
    return list(dict.fromkeys(out))


def _find(model, item, prefer_src: int | None) -> object | None:
    """The live row for an SPN or a signal name, from ``prefer_src`` if it sends one."""
    if isinstance(item, int):
        hits = [k for k in model.order if model.rows[k].sig.spn == item]
    else:
        want = str(item).strip().lower()
        hits = [k for k in model.order if model.rows[k].sig.name.strip().lower() == want]
    return next((k for k in hits if model.rows[k].sa == prefer_src), hits[0] if hits else None)


def _label(item, names: dict[int, str]) -> str:
    return names.get(item, f"SPN {item}") if isinstance(item, int) else str(item)


def resolve(model, code: Code, profile=None) -> Related:
    """The rows of ``model`` (a ``core.live.LiveData``) that go with ``code``."""
    return _canopen(model, code, profile) if code.canopen else _j1939(model, code, profile)


def _j1939(model, code: Code, profile) -> Related:
    names = _names()
    want = j1939_spns(code.spn, code.fmi, profile)
    rel = Related()
    for item in want:
        k = _find(model, item, code.sa)
        if k is not None:
            rel.keys.append(k)
        elif item != ENGINE_SPEED and (isinstance(item, str) or item in names):
            rel.missing.append(_label(item, names))
    bits = []
    if code.spn in SPN_GROUPS or getattr(profile, "watch_spns", {}).get(code.spn):
        bits.append(f"the values that go with {_label(code.spn, names)}")
    if code.fmi in VOLTAGE_FMIS:
        bits.append("the supply voltages (a voltage fault)")
    bits.append("engine speed")
    rel.why = "Shows " + ", ".join(bits[:-1]) + (" and " if len(bits) > 1 else "") + bits[-1] + "."
    return rel


def device_watch(node: int, emcy: int) -> list[str]:
    """What the node's device-library entry says to watch for a code ([] if it says nothing)."""
    d = devices.assigned(node)
    f = d.fault(emcy) if d is not None else None
    return [str(x) for x in (f or {}).get("watch", ())]


def _canopen(model, code: Code, profile) -> Related:
    src = node_src(code.node)
    rel = Related()
    named = device_watch(code.node, code.emcy) + [str(x) for x in getattr(profile, "watch_emcy", {}).get(code.emcy, ())]
    for name in dict.fromkeys(named):
        k = _find(model, name, src)
        if k is None:
            rel.missing.append(name)
        elif k not in rel.keys:
            rel.keys.append(k)
    if named:
        rel.why = "Shows the values the device's entry or the profile names for this code."
        return rel
    cls = (code.emcy or 0) >> 12
    units = EMCY_UNITS.get(cls)
    if not units:
        rel.why = "Nothing names a live value for this code, and its kind (CiA 301) doesn't point to one."
        return rel
    rel.keys = [k for k in model.order if model.rows[k].sa == src and model.rows[k].sig.unit in units]
    rel.guess = True
    rel.why = (f"A {EMCY_WORD[cls]} error: shows the {EMCY_WORD[cls]}s this node sends (by the error's "
               "kind, a best guess).")
    return rel


def can_show(code: Code, profile=None) -> bool:
    """Whether a code has anything to show at all (a front-end's button is greyed out if not)."""
    if code.canopen:
        return bool(device_watch(code.node, code.emcy) or getattr(profile, "watch_emcy", {}).get(code.emcy)
                    or EMCY_UNITS.get((code.emcy or 0) >> 12))
    return True     # engine speed at least; the code's own SPN when it's one we decode
