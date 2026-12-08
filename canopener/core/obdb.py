"""Extended live data from OBDb signalsets the user installs.

OBDb (github.com/OBDb) describes, per make and model, the maker-specific values a car's modules
answer: which module to ask (``hdr``, answering on ``rax``, extended address ``eax``), what to ask
(``cmd``: UDS 0x22 or KWP 0x21 with an identifier) and where each value sits in the answer
(``fmt``: bit index ``bix``, ``len`` bits, ``sign``, ``mul`` / ``div`` / ``add``, ``unit``, a ``map``
of named values). Its data is licensed CC BY-SA 4.0, which can't be mixed into this GPL program,
so none ships with CANopener: the user downloads a model's signalset from OBDb and installs it
(``canopener-cli car obdb import FILE``) into ``~/.config/canopener/obdb/``. Every value read from
one says it comes from OBDb.

Reads only: each command is a ReadDataByIdentifier (or KWP ReadDataByLocalIdentifier).
Commands OBDb marks ``dbg`` (still being checked) are left out unless asked for, and a command's
``filter`` (model years) is followed when the year is known.
"""

import json
import os
import re
import shutil
from dataclasses import dataclass, field

from ..obd.isotp import IsoTpReassembler
from ..uds.target import Target

CREDIT = "OBDb (github.com/OBDb), CC BY-SA 4.0"
FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.+-]*\.json$")

# OBDb unit names -> ours (core.units knows these)
UNITS = {"celsius": "°C", "fahrenheit": "°F", "percent": "%", "volts": "V", "amps": "A", "kilometersPerHour": "km/h",
         "milesPerHour": "mph", "kilometers": "km", "miles": "mi", "rpm": "rpm", "seconds": "s", "minutes": "min",
         "hours": "h", "degrees": "°", "psi": "psi", "kilopascal": "kPa", "bars": "bar", "liters": "L",
         "gallons": "gal", "kilowatts": "kW", "kilowattHours": "kWh", "newtonMeters": "N·m", "ohms": "Ω",
         "milliseconds": "ms", "hertz": "Hz", "grams": "g", "gramsPerSecond": "g/s", "litersPerHour": "L/h",
         "scalar": "", "unknown": "", "": ""}


def user_dir() -> str:
    from . import config
    return os.path.join(config.config_dir(), "obdb")


@dataclass
class SignalDef:
    id: str
    name: str
    path: str = ""
    bix: int = 0
    bits: int = 8
    signed: bool = False
    mul: float = 1.0
    div: float = 1.0
    add: float = 0.0
    unit: str = ""
    lo: float | None = None
    hi: float | None = None
    null_below: float | None = None
    null_above: float | None = None
    labels: dict = field(default_factory=dict)     # raw value -> text (a ``map``)
    description: str = ""

    def decode(self, data: bytes):
        """The value from a command's data (after the identifier echo): a number, a label, or
        None when the answer is too short or the value means 'not available'."""
        if self.bits <= 0 or (self.bix + self.bits + 7) // 8 > len(data):
            return None
        raw = int.from_bytes(data, "big") >> (len(data) * 8 - self.bix - self.bits) & ((1 << self.bits) - 1)
        if self.signed and raw >> (self.bits - 1):
            raw -= 1 << self.bits
        if self.labels:
            return self.labels.get(str(raw), f"value {raw}")
        if (self.null_below is not None and raw <= self.null_below) or \
                (self.null_above is not None and raw >= self.null_above):
            return None
        return round(raw * self.mul / (self.div or 1) + self.add, 6)


@dataclass
class Command:
    target: Target
    request: bytes                      # 22 xx xx / 21 xx
    signals: list
    debug: bool = False                 # OBDb's 'dbg': still being checked
    years: tuple | None = None          # (from, to, [years]) from 'filter'
    freq: float = 1.0

    @property
    def echo(self) -> bytes:
        """What a positive answer starts with: the service + 0x40, then the identifier."""
        return bytes([self.request[0] + 0x40]) + self.request[1:]

    def fits(self, year: int | None) -> bool:
        if self.years is None or year is None:
            return True
        lo, hi, listed = self.years
        return year in listed or (lo is not None and year >= lo) or (hi is not None and year <= hi)

    def values(self, answer: bytes) -> list[tuple[SignalDef, object]]:
        if not answer.startswith(self.echo):
            return []
        data = answer[len(self.echo):]
        return [(s, s.decode(data)) for s in self.signals]


@dataclass
class Signalset:
    name: str                           # "Subaru-Impreza" (the file name)
    path: str
    commands: list
    modules: dict = field(default_factory=dict)    # request id -> type ("engine", "tpms")

    def for_year(self, year: int | None, debug: bool = False) -> list[Command]:
        return [c for c in self.commands if c.fits(year) and (debug or not c.debug)]

    @property
    def make(self) -> str:
        return self.name.split("-")[0].replace("_", " ")

    def count(self, year: int | None = None, debug: bool = False) -> int:
        return sum(len(c.signals) for c in self.for_year(year, debug))


def _num(v, default=None):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def parse(doc: dict, name: str = "", path: str = "") -> Signalset:
    """An OBDb signalset (``signalsets/v3/default.json``). Raises ValueError if it isn't one."""
    if not isinstance(doc, dict) or not isinstance(doc.get("commands"), list):
        raise ValueError("not an OBDb signalset (no 'commands' list)")
    cmds = []
    for c in doc["commands"]:
        try:
            hdr = int(str(c["hdr"]), 16)
            (svc, ident), = dict(c["cmd"]).items()
            request = bytes([int(svc, 16)]) + bytes.fromhex(ident)
        except (KeyError, TypeError, ValueError):
            continue
        if request[0] not in (0x22, 0x21, 0x01, 0x09):
            continue                    # reads only
        extended = hdr > 0x7FF
        if "rax" in c:
            rax = int(str(c["rax"]), 16)
        else:
            rax = (0x18DAF100 | ((hdr >> 8) & 0xFF)) if extended else hdr + 8
        eax = int(str(c["eax"]), 16) if c.get("eax") else None
        target = Target(hdr, rax, extended=extended, address=eax)
        sigs = []
        for s in c.get("signals") or []:
            f = s.get("fmt") or {}
            unit = str(f.get("unit", ""))
            sigs.append(SignalDef(
                id=str(s.get("id", "")), name=str(s.get("name") or s.get("id") or "?"), path=str(s.get("path", "")),
                bix=int(f.get("bix", 0)), bits=int(f.get("len", 8)), signed=bool(f.get("sign")),
                mul=_num(f.get("mul"), 1.0), div=_num(f.get("div"), 1.0), add=_num(f.get("add"), 0.0),
                unit=UNITS.get(unit, unit), lo=_num(f.get("min")), hi=_num(f.get("max")),
                null_below=_num(f.get("nullmin")), null_above=_num(f.get("nullmax")),
                labels={str(k): (v.get("description") or v.get("value") or str(k)) if isinstance(v, dict) else str(v)
                        for k, v in (f.get("map") or {}).items()},
                description=str(s.get("description", ""))))
        flt = c.get("filter")
        years = None
        if isinstance(flt, dict):
            years = (flt.get("from"), flt.get("to"), list(flt.get("years") or []))
        cmds.append(Command(target, request, sigs, bool(c.get("dbg")), years, _num(c.get("freq"), 1.0)))
    modules = {}
    for e in doc.get("ecu") or []:
        try:
            modules[int(str(e["hdr"]), 16)] = str(e.get("type", ""))
        except (KeyError, ValueError):
            pass
    return Signalset(name, path, cmds, modules)


def load(path: str) -> Signalset:
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    return parse(doc, os.path.splitext(os.path.basename(path))[0], path)


def installed(folder: str | None = None) -> list[str]:
    """The signalsets installed, by name ('Subaru-Impreza')."""
    folder = folder or user_dir()
    try:
        return sorted(os.path.splitext(n)[0] for n in os.listdir(folder) if n.endswith(".json"))
    except OSError:
        return []


def path_of(name: str, folder: str | None = None) -> str:
    return os.path.join(folder or user_dir(), name + ".json")


def import_file(src: str, name: str = "", folder: str | None = None) -> tuple[str, Signalset]:
    """Check a downloaded signalset and copy it in. ``name``: 'Make-Model' (default: from the file
    name, or the folder of an OBDb checkout). Returns (where it went, the parsed signalset)."""
    s = load(src)
    if not s.commands:
        raise ValueError("no readable commands in it")
    if not name:
        base = os.path.splitext(os.path.basename(src))[0]
        if base in ("default", "v3"):   # signalsets/v3/default.json inside a checkout: the repository's name
            parts = os.path.abspath(src).split(os.sep)
            base = parts[-4] if len(parts) >= 4 else base
        name = base
    if not FILE_RE.match(name + ".json"):
        raise ValueError(f"{name!r} isn't a usable name: letters, digits, '-' and '_' (e.g. Subaru-Impreza)")
    folder = folder or user_dir()
    os.makedirs(folder, exist_ok=True)
    dest = path_of(name, folder)
    shutil.copyfile(src, dest)
    s.name, s.path = name, dest
    return dest, s


def pick(make: str, names: list[str] | None = None, chosen: str = "") -> tuple[str, str]:
    """Which installed signalset to use for a car: (name, why) or ('', why not). ``chosen``: the
    user's own pick, which wins."""
    names = installed() if names is None else names
    if chosen:
        return (chosen, "picked by you") if chosen in names else ("", f"{chosen} isn't installed")
    if not make:
        return "", "the make isn't known (no VIN)"
    wants = {m.lower().replace(" ", "") for m in make.split(" / ") if m}
    hits = [n for n in names if n.split("-")[0].lower().replace("_", "") in wants]
    if len(hits) == 1:
        return hits[0], f"the only {make} signalset installed"
    if hits:
        return "", f"{len(hits)} {make} signalsets installed: pick the model"
    return "", f"no {make} signalset installed"


class Decoder:
    """Values from the frames on the bus, whoever asked: answers to a signalset's commands,
    reassembled per answer ID. ``feed`` returns [(answer id, SignalDef, value)]."""

    def __init__(self, commands: list[Command]):
        self.by_answer: dict[tuple, list[Command]] = {}
        for c in commands:
            self.by_answer.setdefault((c.target.response_id, c.target.extended, c.target.rx_address), []).append(c)
        self._reasm = IsoTpReassembler()

    def feed(self, can_id: int, extended: bool, data: bytes, t: float = 0.0) -> list:
        cmds = self.by_answer.get((can_id, extended, None))
        key = can_id
        if cmds is None and data:
            cmds = self.by_answer.get((can_id, extended, data[0]))
            if cmds is not None:
                key, data = (can_id, data[0]), data[1:]
        if not cmds:
            return []
        done = self._reasm.feed(key, bytes(data))
        self._reasm.needs_flow_control.clear()
        if done is None or not done[1]:
            return []
        out = []
        for c in cmds:
            out += [(can_id, s, v) for s, v in c.values(done[1])]
        return out


def read_once(session, commands: list[Command], timeout: float = 0.5, stop=None) -> list[tuple[Command, list]]:
    """Ask each command once: [(command, [(SignalDef, value)])], and [] for the ones that went
    unanswered or were refused."""
    from .uds import UdsClient
    out = []
    clients: dict = {}
    try:
        for c in commands:
            if stop is not None and stop():
                break
            key = (c.target.request_id, c.target.extended, c.target.address)
            client = clients.get(key)
            if client is None:
                client = clients[key] = UdsClient(session, target=c.target, timeout=timeout)
            try:
                answer = client.request(c.request)
            except Exception:           # noqa: BLE001 - no answer, refused, not reachable here
                answer = b""
            out.append((c, c.values(answer) if answer else []))
    finally:
        for client in clients.values():
            client.close()
    return out
