"""The vehicle library: what's known about a maker's cars that the car itself doesn't say, one file
per maker in ``canopener/vehicles/*.json`` (built in) and ``~/.config/canopener/vehicles/*.json``
(the user's own, or a plugin's; these win for the same address).

Today that's where each maker's diagnostic modules listen (``modules``: request / answer IDs,
extended address, the kind of module, the models it was seen on), so the car scan asks those
addresses first and can say "Subaru's ABS address" beside a module that doesn't name itself.
Every entry names its ``source``; ``"sure": false`` marks a fact not yet confirmed by a capture of
ours. The built-in entries come from opendbc (``scripts/gen_vehicles.py``).

A maker's own trouble codes and data identifiers can go here too (``codes``: {"C1234": "text"},
``dids``: {"F40C": {"name": ..., "len": 2}}), each from a public source or our own captures. ``part_did``
and ``parts`` name a module by the part number it gives, at any address (``Maker.part``).
"""

import glob
import json
import os
from dataclasses import dataclass, field

from ..uds.target import Target, parse
from . import config

BUILTIN_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "vehicles")


def user_dir() -> str:
    return os.path.join(config.config_dir(), "vehicles")


@dataclass
class Hint:
    target: Target
    kind: str = ""
    name: str = ""
    models: list = field(default_factory=list)
    protocol: str = ""          # "uds" / "kwp" when the source says which
    source: str = ""
    sure: bool = False

    def why(self, make: str) -> str:
        """'Subaru's ABS address (opendbc; seen on Forester, Outback ...)'."""
        from .carscan import kind_name
        what = self.name or kind_name(self.kind) or "module"
        seen = ", ".join(self.models[:3]) + (" ..." if len(self.models) > 3 else "")
        src = self.source.split(" (")[0] if self.source else "vehicle library"
        return f"{make}'s {what} address ({src}{'; seen on ' + seen if seen else ''})"


@dataclass
class Maker:
    make: str
    makes: list = field(default_factory=list)        # vPIC make names this covers
    hints: list = field(default_factory=list)
    codes: dict = field(default_factory=dict)        # a maker's own codes: "C1234" -> text
    dids: dict = field(default_factory=dict)         # data identifier (int) -> {"name", "len", ...}
    source: str = ""
    files: list = field(default_factory=list)
    part_did: int = 0                                # where a module gives its assembly part number (Ford: F113)
    parts: dict = field(default_factory=dict)        # that number's middle ("14B531") -> {"name", "kind"}

    def part(self, number: str) -> dict:
        """What a module is by its part number: 'JC3T-14B531-BA' is a driver's door module, whatever
        its address and whatever the model. {} when it isn't one we know."""
        bits = (number or "").strip().upper().split("-")
        return self.parts.get(bits[1], {}) if len(bits) >= 3 else {}

    def covers(self, make: str) -> bool:
        m = (make or "").strip().lower()
        return bool(m) and any(m == x.lower() or m in x.lower().split(" / ") for x in [self.make, *self.makes])

    def hint_for(self, target: Target) -> Hint | None:
        for h in self.hints:
            if h.target.request_id == target.request_id and h.target.extended == target.extended and \
                    h.target.address == target.address:
                return h
        return None


def _hint(e: dict) -> Hint | None:
    try:
        spec = e["tx"] + (f".{e['ext']}" if e.get("ext") else "") + (f":{e['rx']}" if e.get("rx") else "")
        t = parse(spec)
    except (KeyError, ValueError):
        return None
    if e.get("rx_ext"):
        t = Target(t.request_id, t.response_id, t.extended, t.address, int(e["rx_ext"], 16))
    return Hint(t, e.get("kind", ""), e.get("name", ""), list(e.get("models") or []), e.get("protocol", ""),
                e.get("source", ""), bool(e.get("sure")))


def load(dirs: list[str] | None = None) -> list[Maker]:
    """Every maker in the library (built-in first, then the user's, which add to or override it)."""
    dirs = dirs if dirs is not None else [BUILTIN_DIR, user_dir()]
    makers: dict[str, Maker] = {}
    for d in dirs:
        for path in sorted(glob.glob(os.path.join(d, "*.json"))):
            try:
                with open(path, encoding="utf-8") as f:
                    doc = json.load(f)
            except (OSError, ValueError):
                continue
            name = doc.get("make") or os.path.splitext(os.path.basename(path))[0]
            m = makers.setdefault(name.lower(), Maker(name))
            m.makes = sorted(set(m.makes) | set(doc.get("makes") or []))
            m.source = m.source or doc.get("source", "")
            m.files.append(path)
            for e in doc.get("modules") or []:
                h = _hint(e)
                if h is None:
                    continue
                m.hints = [x for x in m.hints if not (x.target == h.target)] + [h]
            if doc.get("part_did"):
                m.part_did = int(doc["part_did"], 16)
            m.parts.update({k.upper(): v for k, v in (doc.get("parts") or {}).items() if isinstance(v, dict)})
            m.codes.update({k.upper(): v for k, v in (doc.get("codes") or {}).items()})
            for k, v in (doc.get("dids") or {}).items():
                try:
                    m.dids[int(k, 16)] = v
                except ValueError:
                    pass
    return list(makers.values())


def for_make(make: str, makers: list[Maker] | None = None) -> Maker | None:
    """The library entry covering a make as the VIN decode names it ('Subaru', 'Lexus / Toyota')."""
    makers = makers if makers is not None else load()
    for part in (make or "").split(" / "):
        for m in makers:
            if m.covers(part):
                return m
    return None
