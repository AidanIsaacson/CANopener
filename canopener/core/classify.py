"""What kind of module is this? Best guesses from what a module says about itself and how its
traffic looks, for the modules nothing in the device library names (Auto, ``core.auto``).

Two sources, the first one that answers wins, and every answer says why:

* ``from_identity``: what the node told us. Its CiA 301 device type (0x1000) names a CiA device
  profile (401 I/O module, 402 motor drive, 418 battery module, 419 charger, ...), and its maker or
  device name may be telling ("W.Gessmann GmbH" makes control handles, "3140" is a display).
* ``from_traffic``: the shape of the data. A lithium battery's BMS gives itself away: several
  16-bit values of 2.0-4.5 V side by side that barely move (cell voltages, in mV), a pack voltage that
  is their sum, temperatures as bytes offset by 40. Each detector looks at the frames of one ID.

Everything here is a guess and says so (``Kind.sure`` is False unless the device type said it);
the evidence goes with it. Standard library only.
"""

from dataclasses import dataclass, field
from statistics import pstdev

# CiA device profiles (the low 16 bits of object 0x1000), as the kind of module they make
PROFILE_KINDS = {
    401: "I/O module", 402: "Motor controller", 404: "Sensor / measuring device", 406: "Encoder",
    408: "Hydraulic valve / pump controller", 410: "Inclinometer", 413: "Truck gateway",
    418: "Battery (BMS)", 419: "Battery charger", 425: "Medical add-on", 437: "Photovoltaic device",
    443: "SIIS level-2 device", 447: "Add-on device", 454: "Energy management",
}
# words in a maker's or device's name, and what they suggest (lower case)
NAME_KINDS = (
    (("gessmann", "rema", "tiller", "handle", "joystick", "multifunction"), "Control handle"),
    (("display", "dash", "mdi", "3140", "3141", "3100", "smart disp"), "Display"),
    (("bms", "battery", "lithium", "li-ion", "lifepo"), "Battery (BMS)"),
    (("charger",), "Battery charger"),
    (("steer", "eps", "1220"), "Steering controller"),
    (("telematic", "vam", "tracker", "gps", "fleet", "access control", "speedshield"), "Telematics unit"),
    (("f4-a", "123", "ace", "combi", "ac-", "dualac", "sevcon", "gen4", "inmotion", "zapimos"), "Motor controller"),
)
NOMINAL_PACKS = (12.0, 24.0, 25.6, 36.0, 38.4, 48.0, 51.2, 72.0, 76.8, 80.0, 96.0)


@dataclass
class Kind:
    kind: str
    why: str
    sure: bool = False
    details: dict = field(default_factory=dict)     # e.g. {"cells": [(id, offset, "le"), ...]}

    @property
    def text(self) -> str:
        return self.kind if self.sure else f"{self.kind}?"


def from_identity(device_type: int | None, maker: str = "", device_name: str = "") -> Kind | None:
    if device_type:
        profile = device_type & 0xFFFF
        if profile in PROFILE_KINDS:
            return Kind(PROFILE_KINDS[profile], f"its device type says CiA {profile}", sure=True)
    words = f"{maker} {device_name}".lower()
    for keys, kind in NAME_KINDS:
        hit = next((k for k in keys if k in words), None)
        if hit:
            return Kind(kind, f"its name ('{(device_name or maker).strip()}') suggests it")
    return None


HOUSEKEEPING = {0xEE00, 0xEA00, 0xE800, 0xEB00, 0xEC00}     # address claim, request, ack, transport: every module
TELEMATIC_WORDS = ("communications unit", "gateway", "navigation", "telematic", "cellular", "satellite")


def from_j1939(sa: int, label: str = "", function: str = "", pgns=()) -> Kind | None:
    """A J1939 module: telematics from its preferred-address or address-claim function name; an
    add-on box from sending only proprietary messages (PropA 0xEF00, PropB 0xFF00-0xFFFF) from an
    address above the usual control-module range, as telematics and access-control units tend to."""
    words = f"{label} {function}".lower()
    hit = next((w for w in TELEMATIC_WORDS if w in words), None)
    if hit:
        return Kind("Telematics unit", f"its {'function' if hit in function.lower() else 'address'} says "
                                       f"'{(function if hit in function.lower() else label).strip()}'")
    pgns = set(pgns) - HOUSEKEEPING
    own = {p for p in pgns if p >= 0xFF00 or (p & 0xFF00) == 0xEF00}
    if pgns and sa >= 0x80 and len(pgns) <= 6 and len(own) * 2 >= len(pgns):
        return Kind("Add-on module (telematics or access control)",
                    f"from address {sa:02X}, above the usual control modules, it sends mostly the maker's own "
                    f"messages ({len(own)} of {len(pgns)} kinds)")
    return None


# --- the traffic ---------------------------------------------------------------------------------
def _fields16(frames: list[bytes], order: str) -> dict[int, list[int]]:
    """Every 16-bit value at an even offset, per offset, over the frames (only offsets every frame has)."""
    n = min((len(f) for f in frames), default=0)
    return {off: [int.from_bytes(f[off:off + 2], order) for f in frames] for off in range(0, n - 1, 2)}


def cell_voltages(frames: list[bytes]) -> list[tuple[int, str]]:
    """(offset, byte order) of 16-bit values that look like lithium cell voltages in mV: 2000-4500,
    steady (they wander a few mV at most), and at least three of them side by side within 300 mV."""
    if len(frames) < 3:
        return []
    for order in ("little", "big"):
        cells = []
        for off, vals in _fields16(frames, order).items():
            if all(2000 <= v <= 4500 for v in vals) and max(vals) - min(vals) <= 150:
                cells.append((off, sum(vals) / len(vals)))
        if len(cells) >= 3 and max(c for _, c in cells) - min(c for _, c in cells) <= 300:
            return [(off, order) for off, _ in cells]
    return []


def temperatures(frames: list[bytes]) -> list[int]:
    """Byte offsets that look like battery temperatures with the usual offset of 40 (value - 40 =
    -10..60 °C), four or more alike in one message, and steady."""
    if len(frames) < 3:
        return []
    n = min(len(f) for f in frames)
    offs = [o for o in range(n) if all(30 <= f[o] <= 100 for f in frames)
            and max(f[o] for f in frames) - min(f[o] for f in frames) <= 3]
    if len(offs) >= 4 and pstdev([frames[-1][o] for o in offs]) <= 8:
        return offs
    return []


def pack_voltage(frames: list[bytes], cells_mv: list[float]) -> tuple[int, str, float] | None:
    """(offset, order, scale) of a 16-bit value that reads as the pack voltage (x0.1 or x0.01 V):
    the sum of the cells when they're known, else close to a usual nominal voltage."""
    want = sum(cells_mv) / 1000 if cells_mv else None
    for order in ("little", "big"):
        for off, vals in _fields16(frames, order).items():
            if max(vals) - min(vals) > max(vals) * 0.05:
                continue
            for scale in (0.1, 0.01):
                v = vals[-1] * scale
                if want is not None and abs(v - want) <= want * 0.03:
                    return off, order, scale
                if want is None and any(abs(v - nom) <= nom * 0.15 for nom in NOMINAL_PACKS):
                    return off, order, scale
    return None


def from_traffic(streams: dict[int, list[bytes]]) -> dict[int, Kind]:
    """Guesses for 11-bit IDs from their frames (``{can_id: [data, ...]}``, a few seconds' worth).
    A BMS shows across several IDs: cells on some, the pack voltage and temperatures on others, so
    the IDs near ones with cells are checked for those too."""
    out: dict[int, Kind] = {}
    cells: dict[int, list] = {i: c for i, f in streams.items() if (c := cell_voltages(f))}
    total = []
    for i, c in cells.items():
        f = streams[i]
        n = len(c)
        avg = [sum(int.from_bytes(x[o:o + 2], order) for x in f) / len(f) for o, order in c]
        total += avg
        out[i] = Kind("Battery (BMS)", f"{n} values of {min(avg) / 1000:.2f}-{max(avg) / 1000:.2f} V side by side "
                                       "that barely move: cell voltages", details={"cells": c})
    if cells:
        near = [i for i in streams if i not in cells and any(abs(i - j) <= 0x40 for j in cells)]
        for i in near:
            pv = pack_voltage(streams[i], total)
            if pv is not None:
                v = int.from_bytes(streams[i][-1][pv[0]:pv[0] + 2], pv[1]) * pv[2]
                out[i] = Kind("Battery (BMS)", f"a value of {v:.1f} V, the sum of the {len(total)} cells seen: the "
                                               "pack voltage", details={"pack": pv})
            elif t := temperatures(streams[i]):
                lo, hi = (min(streams[i][-1][o] for o in t) - 40), (max(streams[i][-1][o] for o in t) - 40)
                out[i] = Kind("Battery (BMS)", f"{len(t)} bytes that read as {lo}-{hi} °C with the usual offset "
                                               "of 40, next to the cells: battery temperatures", details={"temps": t})
    return out


def cell_signals(can_id: int, kind: Kind, first_cell: int = 1, group: str = "Battery (BMS)") -> list[dict]:
    """Profile signal entries for what a BMS guess found, named as guesses ('?')."""
    out = []
    for n, (off, order) in enumerate(kind.details.get("cells", []), start=first_cell):
        out.append({"name": f"Cell {n} voltage?", "id": f"0x{can_id:03X}", "start": off, "length": 2,
                    "scale": 0.001, "unit": "V", "decimals": 3, "group": group,
                    **({"order": "big"} if order == "big" else {})})
    pv = kind.details.get("pack")
    if pv:
        off, order, scale = pv
        out.append({"name": "Pack voltage?", "id": f"0x{can_id:03X}", "start": off, "length": 2, "scale": scale,
                    "unit": "V", "decimals": 1, "group": group, **({"order": "big"} if order == "big" else {})})
    for n, off in enumerate(kind.details.get("temps", []), start=1):
        out.append({"name": f"Battery temperature {n} ({can_id:03X})?", "id": f"0x{can_id:03X}", "start": off,
                    "length": 1, "offset": -40, "unit": "°C", "decimals": 0, "group": group})
    return out
