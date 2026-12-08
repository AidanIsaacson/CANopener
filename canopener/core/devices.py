"""The built-in device library: what CANopener knows about a controller once it has said what it is.

A CANopen node answers its identity (0x1018 vendor ID / product code, 0x1008 device name) when
asked. A device file says, for one maker's device: its plain name, how to recognise it, names
(and, where the maker publishes them, units and scales) for the objects it maps into its PDOs,
how its EMCY codes are built, and how its fault history is cleared. ``match`` finds the entry
for an identity; ``Device.object`` names a mapped object.

Files: ``canopener/devices/*.json`` (built in, public sources only, each citing them: CLAUDE.md
"Provenance") and ``~/.config/canopener/devices/*.json`` (yours, or a private plugin's: these
are read after the built-in ones, so an entry there with the same ``id`` replaces it). Format::

    {"vendor": "0x4349", "maker": "Curtis Instruments",
     "source": "where every fact in this file comes from",
     "devices": [
        {"id": "curtis-1220e", "name": "Curtis 1220E steering controller",
         "match": {"name": ["1220"], "product": ["0x0000..."]},      # any one is enough
         "objects": {"0x352F:0": {"name": "Motor speed", "unit": "rpm", "scale": 1}},
         "emcy": "FFxxh: the code its status LED flashes (xx)",
         "clear": "how its fault history is cleared, in words",
         "unconfirmed": ["what isn't checked against a capture yet"]}]}

Standard library only. Nothing here talks to a bus.
"""

import glob
import json
import os
from dataclasses import dataclass, field

from . import config

BUILTIN_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "devices")


def user_dir() -> str:
    return os.path.join(config.config_dir(), "devices")


def _int(v) -> int | None:
    try:
        return int(v, 0) if isinstance(v, str) else int(v)
    except (TypeError, ValueError):
        return None


@dataclass
class Device:
    id: str
    name: str
    maker: str
    vendor: int | None
    source: str
    names: tuple[str, ...] = ()           # 0x1008 device names that identify it (case-insensitive, prefix)
    products: tuple[int, ...] = ()        # 0x1018 sub 2 product codes
    objects: dict = field(default_factory=dict)     # (index, sub) -> {"name", "unit", "scale", ...}
    emcy: str = ""
    clear: str = ""
    unconfirmed: tuple[str, ...] = ()
    file: str = ""

    def object(self, index: int, sub: int) -> dict | None:
        return self.objects.get((index, sub)) or self.objects.get((index, -1))


@dataclass
class Vendor:
    vendor: int
    maker: str
    source: str


@dataclass
class Library:
    devices: list[Device] = field(default_factory=list)
    vendors: dict[int, Vendor] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)

    def maker(self, vendor: int | None) -> str:
        v = self.vendors.get(vendor) if vendor is not None else None
        return v.maker if v else ""

    def match(self, vendor: int | None, product: int | None = None, name: str = "") -> tuple[Device | None, str]:
        """(device, how it matched) for an identity, or (None, ""). The product code is the
        strongest match, then the device name; both only within the same vendor when the
        vendor is known."""
        name = (name or "").strip().lower()
        same = [d for d in self.devices if vendor is None or d.vendor is None or d.vendor == vendor]
        if product:
            for d in same:
                if product in d.products:
                    return d, f"product code {product:08X}"
        if name:
            for d in same:
                if any(name.startswith(n.lower()) for n in d.names):
                    return d, f"device name '{name}'"
        return None, ""


def _objects(raw: dict) -> dict:
    out = {}
    for key, v in (raw or {}).items():
        idx, _, sub = str(key).partition(":")
        i = _int(idx)
        if i is None or not isinstance(v, dict):
            continue
        s = _int(sub) if sub else -1
        out[(i, -1 if s is None else s)] = v
    return out


def loads(doc: dict, file: str = "") -> tuple[list[Device], Vendor | None]:
    vendor = _int(doc.get("vendor"))
    maker = str(doc.get("maker") or "")
    source = str(doc.get("source") or "")
    out = []
    for d in doc.get("devices", []):
        m = d.get("match") or {}
        out.append(Device(
            id=str(d.get("id") or ""), name=str(d.get("name") or d.get("id") or "?"), maker=maker,
            vendor=_int(d.get("vendor")) if d.get("vendor") is not None else vendor,
            source=str(d.get("source") or source),
            names=tuple(str(n) for n in m.get("name", [])),
            products=tuple(p for p in (_int(x) for x in m.get("product", [])) if p is not None),
            objects=_objects(d.get("objects")), emcy=str(d.get("emcy") or ""), clear=str(d.get("clear") or ""),
            unconfirmed=tuple(str(u) for u in d.get("unconfirmed", [])), file=file))
    return out, (Vendor(vendor, maker, source) if vendor is not None and maker else None)


def load(dirs: list[str] | None = None) -> Library:
    """Every device file, built-in first. A broken file is skipped and noted in ``problems``."""
    lib = Library()
    by_id: dict[str, int] = {}
    for folder in dirs if dirs is not None else [BUILTIN_DIR, user_dir()]:
        for path in sorted(glob.glob(os.path.join(folder, "*.json"))):
            try:
                with open(path, encoding="utf-8") as f:
                    devs, vendor = loads(json.load(f), path)
            except (OSError, ValueError, AttributeError, TypeError) as e:
                lib.problems.append(f"{os.path.basename(path)}: {e}")
                continue
            if vendor is not None:
                lib.vendors[vendor.vendor] = vendor
            for d in devs:
                if d.id in by_id:
                    lib.devices[by_id[d.id]] = d
                else:
                    by_id[d.id] = len(lib.devices)
                    lib.devices.append(d)
    return lib
