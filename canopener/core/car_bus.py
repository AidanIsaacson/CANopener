"""What a car says on its CAN bus without being asked: broadcast values for models we've worked out.

OBD-II asks one question at a time; the modules meanwhile tell each other everything (engine speed, gear,
wheel speeds, temperatures ...) many times a second. Where the OBD connector carries that bus, a
CAN adapter hears it, and an OBD adapter can listen for a moment between questions
(``can.elm327.ElmBackend.listen``: silent, nothing is sent). ``ObdLiveData.use_bus`` shows the values.

``canopener/car_bus/*.json``, one file per model family (the user's own in ``~/.config/canopener/car-bus``):
``{"name", "makes", "years": [first, last], "vin": regex, "source", "values": [{"id": "204", "byte": 3,
"bit": 4, "bits": 13, "scale", "offset", "unit", "name", "group", "enum", "evidence"}]}``. ``byte`` and
``bit`` (7 = the highest) say where the value's top bit is; it runs on towards the lower bits and the next
bytes. ``evidence`` is what it was checked against, on which vehicle; a name ending in ``?`` wasn't.
Standard library only.
"""

import json
import os
import re
from dataclasses import dataclass, field

HEARD = 0x800           # the "module" broadcast values are listed under: past every 11-bit answer ID


@dataclass(frozen=True)
class BusValue:
    can_id: int
    byte: int
    bit: int
    bits: int
    name: str
    unit: str = ""
    scale: float = 1.0
    offset: float = 0.0
    group: str = ""
    enum: tuple = ()
    evidence: str = ""

    # what the Live page asks of any signal (as core.live.ObdbSignal)
    pid = spn = pgn = low = high = None

    @property
    def key(self) -> str:
        return f"BUS:{self.can_id:03X}:{self.byte}.{self.bit}"

    @property
    def verified(self) -> str:
        return self.evidence

    @property
    def decimals(self) -> int:
        if self.enum or self.scale >= 1:
            return 0
        return 2 if self.scale < 0.1 and self.unit not in ("rpm", "km/h") else 1

    def decode(self, data: bytes) -> float | None:
        top = self.byte * 8 + 7 - self.bit
        end = top + self.bits
        if end > len(data) * 8:
            return None
        raw = int.from_bytes(data, "big") >> (len(data) * 8 - end) & ((1 << self.bits) - 1)
        if raw == (1 << self.bits) - 1 and self.bits >= 7:
            return None                         # all ones: the module has no value for it
        return raw * self.scale + self.offset

    def text(self, value) -> str | None:
        return dict(self.enum).get(int(value)) if self.enum and value is not None else None

    def out_of_range(self, value) -> bool:
        return False

    def accepts(self, sa: int) -> bool:
        return True


@dataclass
class CarBus:
    name: str
    source: str = ""
    makes: tuple = ()
    years: tuple = (0, 9999)
    vin: str = ""
    values: list = field(default_factory=list)

    def __post_init__(self):
        self.by_id: dict[int, list[BusValue]] = {}
        for v in self.values:
            self.by_id.setdefault(v.can_id, []).append(v)

    def fits(self, info) -> bool:
        """Is this the car a decoded VIN (``obd.vin.Vin``) describes?"""
        return (info is not None and info.make in self.makes and info.year is not None
                and self.years[0] <= info.year <= self.years[1]
                and (not self.vin or bool(re.match(self.vin, info.vin))))

    def feed(self, fr) -> list:
        """[(value, number)] in a frame; nothing for one that isn't in the list."""
        if fr.extended:
            return []
        return [(v, x) for v in self.by_id.get(fr.can_id, ()) if (x := v.decode(bytes(fr.data))) is not None]


def parse(doc: dict) -> CarBus:
    values = [BusValue(int(v["id"], 16), int(v["byte"]), int(v["bit"]), int(v["bits"]), str(v["name"]),
                       str(v.get("unit") or ""), float(v.get("scale", 1)), float(v.get("offset", 0)),
                       str(v.get("group") or ""), tuple((int(k), str(t)) for k, t in (v.get("enum") or {}).items()),
                       str(v.get("evidence") or "")) for v in doc["values"]]
    first, last = doc.get("years") or (0, 9999)
    return CarBus(str(doc["name"]), str(doc.get("source") or ""), tuple(doc.get("makes") or ()),
                  (int(first), int(last)), str(doc.get("vin") or ""), values)


def folders() -> list[str]:
    from . import config
    return [os.path.join(config.config_dir(), "car-bus"),
            os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "car_bus")]


def load_all() -> list[CarBus]:
    """Every readable file, the user's own first."""
    out = []
    for d in folders():
        try:
            names = sorted(n for n in os.listdir(d) if n.endswith(".json"))
        except OSError:
            continue
        for n in names:
            try:
                with open(os.path.join(d, n), encoding="utf-8") as f:
                    out.append(parse(json.load(f)))
            except (OSError, ValueError, KeyError, TypeError):
                continue
    return out


def pick(info) -> CarBus | None:
    """The broadcast values known for the car this VIN describes, or None."""
    return next((b for b in load_all() if b.fits(info)), None)
