"""Extended live data from OBDb signalsets.

OBDb (github.com/OBDb) describes, per make and model, the maker-specific values a car's modules
answer. CANopener reads its files as they are, in OBDb's own format (the schema is ``signals.json``
in github.com/OBDb/.schemas), and never rewrites them: a model's ``signalsets/v3/*.json`` sit in
``~/.config/canopener/obdb/`` (or a plugin's folder: its ``obdb_dirs`` hook) and are interpreted
each time a car is connected.

What a file says, and how it's used here:

* **Commands** (``commands``): which module to ask (``hdr``; 3 hex digits for 11-bit, 4 for 29-bit,
  where the ID is ``pri`` (default 18) + ``hdr`` + ``tst``, the tester address, default F1), where
  it answers (``rax``), an extended address (``eax``), what to ask (``cmd``: service 01, 21 or 22
  and the identifier; the format has nothing else, so a signalset can only read), how often
  (``freq``, seconds between asks), how long to wait (``tmo``), whether to send flow control
  ourselves (``fcm1``), a diagnostic session to enter first and leave after (``din`` / ``dout``),
  and which model years it's for (``filter``). ``dbg`` marks a command OBDb is still checking, and
  ``dbgfilter`` the model years it's still being checked for: both are left out unless asked for.
  K-line commands (``proto`` 9141-2 / 14230) aren't asked yet.
* **Signals** (each command's ``signals``): where each value sits in the answer and how to scale
  it (``fmt``), decoded the way OBDb's own reference decoder does (``python/can/signals.py``):
  bits from ``bix`` for ``len`` bits, most significant first (``blsb``: the bytes of a field
  longer than 8 bits reversed first), ``sign``, then raw * ``mul`` / ``div`` + ``add``, held to
  ``min`` (default 0) .. ``max`` when max > min, and then 'no value' at or below ``nullmin`` / at
  or above ``nullmax``. A ``map`` turns a raw number into a named value (unmapped: no value).
* **Synthetics** (``synthetics``): values worked out from others (``ratio``, ``select``, ``unit``).
* **Year files**: beside ``default.json`` a model may have ``2012-2020.json``; the one whose
  range holds the car's year (the narrowest, if several) is used whole, else ``default.json``.

Our readings where OBDb's files don't say (marked so it's easy to correct them): ``tmo`` is in
ELM327 ATST units (4 ms) and only ever lengthens the wait; ``dbgfilter`` years work like
``filter`` years; ``offon`` / ``noyes`` name the values 0 and 1 in that order (so ``onoff`` and
``yesno`` are the reverse); ``tst`` on an 11-bit command is kept but not used.

The data is CC BY-SA 4.0 (``CREDIT``): every value read from it says it comes from OBDb.
"""

import json
import os
import re
import shutil
import sys
import time
from dataclasses import dataclass, field

from ..obd.isotp import IsoTpReassembler
from ..uds.target import TESTER, Target

CREDIT = "OBDb (github.com/OBDb), CC BY-SA 4.0"
FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.+-]*\.json$")
YEAR_FILE_RE = re.compile(r"^(\d{4})-(\d{4})\.json$")

# OBDb unit names (signals.json "unitEnum") -> what we show
UNITS = {
    "ampereHours": "Ah", "amps": "A", "ascii": "", "bars": "bar", "celsius": "°C", "centimeters": "cm",
    "coulombs": "C", "degrees": "°", "fahrenheit": "°F", "feet": "ft", "framesPerSecond": "fps",
    "gallons": "gal", "gallonsPerHour": "gal/h", "gigahertz": "GHz", "gramsPerLiter": "g/L",
    "gramsPerSecond": "g/s", "gravity": "g", "hertz": "Hz", "hex": "", "hours": "h", "inches": "in",
    "inchPound": "in·lb", "joules": "J", "kelvin": "K", "kiloampereHours": "kAh", "kiloamps": "kA",
    "kilogramsPerHour": "kg/h", "kilohertz": "kHz", "kilojoules": "kJ", "kilometers": "km",
    "kilometersPerHour": "km/h", "kiloohms": "kΩ", "kilopascal": "kPa", "kilovolts": "kV",
    "kilowattHours": "kWh", "kilowattHoursPer100Kilometers": "kWh/100 km",
    "kilowattHoursPer100Miles": "kWh/100 mi", "kilowatts": "kW", "liters": "L", "litersPerHour": "L/h",
    "megahertz": "MHz", "megaohms": "MΩ", "meters": "m", "metersPerSecond": "m/s",
    "metersPerSecondSquared": "m/s²", "microhertz": "µHz", "microohms": "µΩ", "miles": "mi",
    "milesPerKilowattHour": "mi/kWh", "milesPerHour": "mph", "milliampereHours": "mAh", "milliamps": "mA",
    "milligramsPerDeciliter": "mg/dL", "milligramsPerStroke": "mg/stroke", "millihertz": "mHz",
    "millimeters": "mm", "milliohms": "mΩ", "milliseconds": "ms", "millivolts": "mV", "milliwatts": "mW",
    "minutes": "min", "nanohertz": "nHz", "newtonMeters": "N·m", "ohms": "Ω", "percent": "%",
    "poundFoot": "lb·ft", "psi": "psi", "radians": "rad", "rpm": "rpm", "seconds": "s", "terahertz": "THz",
    "volts": "V", "watts": "W", "yards": "yd",
    "normal": "", "noyes": "", "offon": "", "onoff": "", "yesno": "", "scalar": "", "unknown": "", "": ""}
# Two-state units: the words for 0 and 1 (our reading: the name lists 0 first)
BOOL_WORDS = {"offon": ("Off", "On"), "onoff": ("On", "Off"), "noyes": ("No", "Yes"), "yesno": ("Yes", "No")}
# Diagnostic sessions a read may enter (``din`` / ``dout``): UDS default / extended, KWP2000
# standard and the usual extended ones. Never programming (UDS 02, KWP 85) or safety (UDS 04).
READ_SESSIONS = {0x01, 0x03, 0x81, 0x89, 0x92}
ATST_UNIT = 0.004                       # seconds per unit of ``tmo`` (our reading: ELM327 ATST)

_extra_dirs: list[str] = []


def user_dir() -> str:
    from . import config
    return os.path.join(config.config_dir(), "obdb")


def add_dir(path: str):
    """Look for signalsets in ``path`` too (a plugin's bundled OBDb files); the user's own folder
    wins for the same name."""
    if path not in _extra_dirs:
        _extra_dirs.append(path)


def dirs(folder: str | None = None) -> list[str]:
    """Where signalsets are looked for: the user's folder first, then plugins' (``obdb_dirs``)."""
    if folder:
        return [folder]
    from .. import plugins
    try:
        extra = plugins.extra_obdb_dirs()
    except Exception:                   # noqa: BLE001 - a broken plugin must not stop the car scan
        extra = []
    return [user_dir()] + [d for d in [*extra, *_extra_dirs] if d != user_dir()]


# --- model years ---------------------------------------------------------------------------------

@dataclass
class Filter:
    """OBDb's model-year filter: ``from`` / ``to`` inclusive (``from`` after ``to`` means outside the
    range: that year and later, or that year and earlier), or'd with the listed ``years``."""
    start: int | None = None
    end: int | None = None
    years: tuple = ()

    @classmethod
    def from_json(cls, d) -> "Filter | None":
        if not isinstance(d, dict):
            return None

        def year(v):
            try:
                return int(v)
            except (TypeError, ValueError):
                return None
        return cls(year(d.get("from")), year(d.get("to")), tuple(y for y in map(year, d.get("years") or []) if y))

    def matches(self, year: int) -> bool:
        lo, hi = self.start, self.end
        if lo is not None and hi is not None:
            if (lo <= year <= hi) if lo < hi else (year >= lo or year <= hi):
                return True
        elif hi is not None and year <= hi:
            return True
        elif lo is not None and year >= lo:
            return True
        return year in self.years


# --- signals -------------------------------------------------------------------------------------

def _num(v, default=None):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _hex(v) -> int | None:
    if v is None:
        return None
    try:
        return int(str(v), 16)
    except (TypeError, ValueError):
        return None


@dataclass
class SignalDef:
    id: str
    name: str
    path: str = ""
    bix: int = 0
    bits: int = 8
    lsb_bytes: bool = False             # 'blsb'
    signed: bool = False
    mul: float = 1.0
    div: float = 1.0
    add: float = 0.0
    unit: str = ""                      # what we show ('km/h')
    obdb_unit: str = ""                 # OBDb's name ('kilometersPerHour')
    lo: float | None = None
    hi: float | None = None
    null_below: float | None = None
    null_above: float | None = None
    optimal: tuple = (None, None, None)     # omin, omax, oval
    labels: dict = field(default_factory=dict)  # 'map': raw (str) -> (value, description)
    description: str = ""
    metric: str = ""                    # 'suggestedMetric'
    hidden: bool = False
    unconfirmed: bool = False           # its command is still being checked for this car's year (set when picked)
    source: str = ""                    # ours (``obdb_ours``): the evidence behind it; '' = OBDb's

    def _raw(self, data: bytes) -> int | None:
        if self.bits <= 0 or (self.bix + self.bits + 7) // 8 > len(data):
            return None
        if self.lsb_bytes and self.bits > 8 and not self.labels:
            first, span = self.bix // 8, (self.bits + 7) // 8
            data = data[:first] + data[first:first + span][::-1] + data[first + span:]
        return int.from_bytes(data, "big") >> (len(data) * 8 - self.bix - self.bits) & ((1 << self.bits) - 1)

    def decode(self, data: bytes):
        """The value from a command's data (after the identifier echo): a number, a map's value, a
        string (``ascii`` unit), or None (too short, unmapped or 'no value'). ``hex`` values are
        numbers, shown in hex."""
        raw = self._raw(data)
        if raw is None:
            return None
        if self.labels:
            hit = self.labels.get(str(raw))
            return hit[0] if hit else None
        if self.obdb_unit == "ascii":
            first, span = self.bix // 8, (self.bits + 7) // 8
            return data[first:first + span].decode("ascii", "replace").strip("\x00 ")
        if self.signed and raw >> (self.bits - 1):
            raw -= 1 << self.bits
        value = raw * self.mul / (self.div or 1) + self.add
        lo = 0.0 if self.lo is None else self.lo
        if self.hi is not None and self.hi > lo:
            value = max(lo, min(value, self.hi))
        eps = sys.float_info.epsilon
        if (self.null_below is not None and value <= self.null_below + eps) or \
                (self.null_above is not None and value >= self.null_above - eps):
            return None
        return round(value, 6)

    def shown(self, value):
        """How a decoded value reads on screen: a map's description, On / Off for a two-state unit."""
        if value is None:
            return None
        if self.labels:
            return next((desc for v, desc in self.labels.values() if v == value), str(value))
        words = BOOL_WORDS.get(self.obdb_unit)
        if words and value in (0, 1):
            return words[int(value)]
        if self.obdb_unit == "hex" and isinstance(value, (int, float)):
            return f"{int(value):X}"
        return value


@dataclass
class SyntheticDef:
    """A value OBDb works out from others (``synthetics``)."""
    id: str
    name: str
    path: str = ""
    unit: str = ""
    obdb_unit: str = ""
    lo: float | None = None
    hi: float | None = None
    metric: str = ""
    formula: dict = field(default_factory=dict)
    hidden: bool = False
    labels: dict = field(default_factory=dict)
    description: str = ""
    unconfirmed: bool = False           # worked out from a value still being checked

    def inputs(self) -> set[str]:
        f = self.formula
        op = f.get("op")
        if op == "ratio":
            return {str(f.get("a")), str(f.get("b"))}
        if op == "select":
            cases = f.get("cases") or {}
            return {str(k) for k in cases} | {str(v) for v in cases.values()}
        if op == "unit":
            return {str(f.get("value")), str(f.get("key"))}
        return set()

    def compute(self, values: dict):
        """From the latest values by signal id; None when it can't be worked out (yet). A ``unit``
        formula also sets this value's unit (the number is relabelled, not converted)."""
        f = self.formula
        op = f.get("op")
        if op == "ratio":
            a, b = values.get(str(f.get("a"))), values.get(str(f.get("b")))
            if isinstance(a, (int, float)) and isinstance(b, (int, float)) and b:
                return round(a / b, 6)
            return None
        if op == "select":
            keys = [k for k in (f.get("cases") or {}) if values.get(str(k)) == f.get("match")]
            return values.get(str(f["cases"][keys[0]])) if len(keys) == 1 else None
        if op == "unit":
            v, key = values.get(str(f.get("value"))), values.get(str(f.get("key")))
            name = (f.get("units") or {}).get(key) if key is not None else None
            if v is None or name is None:
                return None
            self.obdb_unit, self.unit = name, UNITS.get(name, name)
            return v
        return None

    def shown(self, value):
        return value


# --- commands ------------------------------------------------------------------------------------

@dataclass
class Command:
    target: Target
    request: bytes                      # 22 xx xx / 21 xx / 01 xx
    signals: list
    debug: bool = False                 # 'dbg': still being checked
    years: Filter | None = None         # 'filter': only these model years
    debug_years: Filter | None = None   # 'dbgfilter': still being checked for these years
    freq: float = 1.0                   # seconds between asks
    timeout: float | None = None        # 'tmo', in seconds (our reading)
    flow_control: bool = False          # 'fcm1': send flow control ourselves
    session_in: int | None = None       # 'din'
    session_out: int | None = None      # 'dout'
    id: str = ""                        # OBDb's command ID: hdr.rax.service+identifier ('701.709.220103')
    confirmed_years: Filter | None = None   # years our own captures confirmed it for (``obdb_ours``)

    @property
    def echo(self) -> bytes:
        """What a positive answer starts with: the service + 0x40, then the identifier."""
        return bytes([self.request[0] + 0x40]) + self.request[1:]

    def fits(self, year: int | None) -> bool:
        return self.years is None or year is None or self.years.matches(year)

    def is_debug(self, year: int | None) -> bool:
        if self.confirmed_years is not None and year is not None and self.confirmed_years.matches(year):
            return False
        return self.debug or (self.debug_years is not None and year is not None and self.debug_years.matches(year))

    def values(self, answer: bytes) -> list[tuple[SignalDef, object]]:
        if not answer.startswith(self.echo):
            return []
        data = answer[len(self.echo):]
        return [(s, s.decode(data)) for s in self.signals]


@dataclass
class Signalset:
    name: str                           # "Subaru-Impreza"
    path: str                           # the file read
    commands: list
    modules: list = field(default_factory=list)      # 'ecu' entries: dicts with hdr / eax / rax / filter / type
    synthetics: list = field(default_factory=list)
    groups: list = field(default_factory=list)       # 'signalGroups', as given
    diagnostic_level: int | None = None              # 'diagnosticLevel', as given (not used yet)
    skipped: list = field(default_factory=list)      # (what, why): commands not taken in
    notice: str = ""
    ours: list = field(default_factory=list)         # (what, why): what our own file changed (``obdb_ours``)

    def for_year(self, year: int | None, debug: bool = False) -> list[Command]:
        return [c for c in self.commands if c.fits(year) and (debug or not c.is_debug(year))]

    def pick_commands(self, year: int | None, unconfirmed: bool = False) -> list[Command]:
        """The commands to ask for a car of ``year``, with each signal marked ``unconfirmed`` when
        OBDb is still checking its command for that year (only included when ``unconfirmed``)."""
        cmds = self.for_year(year, debug=unconfirmed)
        for c in cmds:
            mark = c.is_debug(year)
            for s in c.signals:
                s.unconfirmed = mark
        unsure = {s.id for c in cmds for s in c.signals if s.unconfirmed}
        for syn in self.synthetics:
            syn.unconfirmed = bool(syn.inputs() & unsure)
        return cmds

    @property
    def make(self) -> str:
        return self.name.split("-")[0].replace("_", " ")

    def count(self, year: int | None = None, debug: bool = False) -> int:
        return sum(len([s for s in c.signals if not s.hidden]) for c in self.for_year(year, debug))

    def module_kind(self, cmd: Command, year: int | None = None) -> str:
        """The kind of module a command goes to ('engine', 'tpms' ...), from the 'ecu' entries: of
        those matching, the one that sets the most of eax, rax and filter."""
        best, score = "", -1
        for e in self.modules:
            if e["hdr"] != cmd.id.split(".")[0]:
                continue
            n = 0
            if e["eax"] is not None:
                if cmd.target.address != e["eax"]:
                    continue
                n += 1
            if e["rax"] is not None:
                if cmd.target.response_id & 0xFFFFFF != e["rax"] & 0xFFFFFF and \
                        (cmd.target.response_id & 0xFF) != e["rax"]:
                    continue
                n += 1
            if e["filter"] is not None:
                if year is not None and not e["filter"].matches(year):
                    continue
                n += 1
            if n > score:
                best, score = e["type"], n
        return best

    def synthetics_for(self, commands: list[Command]) -> list[SyntheticDef]:
        """The synthetics whose inputs those commands give."""
        have = {s.id for c in commands for s in c.signals}
        return [s for s in self.synthetics if s.inputs() and s.inputs() <= have]


def _target(c: dict) -> Target:
    """A command's module, from hdr / rax / eax / pri / tst (and proto)."""
    hdr_text = str(c["hdr"])
    hdr = int(hdr_text, 16)
    rax, eax, pri, tst = _hex(c.get("rax")), _hex(c.get("eax")), _hex(c.get("pri")), _hex(c.get("tst"))
    if len(hdr_text) <= 3 and str(c.get("proto", "")) != "15765-4-29bit":
        return Target(hdr, rax if rax is not None else (hdr + 8) & 0x7FF, address=eax)
    priority = (pri if pri is not None else 0x18) & 0x1F
    if len(hdr_text) >= 8:
        request = hdr & 0x1FFFFFFF                      # a whole 29-bit ID (not OBDb's own form)
    elif len(hdr_text) >= 5:
        request = (priority << 24) | (hdr & 0xFFFFFF)
    else:
        request = (priority << 24) | (hdr << 8) | (tst if tst is not None else TESTER)
    if rax is None:
        response = (request & 0x1FFF0000) | ((request & 0xFF) << 8) | ((request >> 8) & 0xFF)
    elif rax > 0xFFFFFF:
        response = rax & 0x1FFFFFFF
    elif rax <= 0xFF:
        response = (priority << 24) | 0xDAF100 | rax
    else:
        response = (priority << 24) | (rax & 0xFFFFFF)
    return Target(request, response, extended=True, address=eax)


def _signal(s: dict) -> SignalDef:
    f = s.get("fmt") or {}
    unit = str(f.get("unit", ""))
    labels = {}
    for k, v in (f.get("map") or {}).items():
        if isinstance(v, dict):
            labels[str(k)] = (str(v.get("value", k)), str(v.get("description") or v.get("value") or k))
        else:
            labels[str(k)] = (str(v), str(v))
    return SignalDef(
        id=str(s.get("id", "")), name=str(s.get("name") or s.get("id") or "?"), path=str(s.get("path", "")),
        bix=int(f.get("bix", 0)), bits=int(f.get("len", 8)), lsb_bytes=bool(f.get("blsb")),
        signed=bool(f.get("sign")), mul=_num(f.get("mul"), 1.0), div=_num(f.get("div"), 1.0),
        add=_num(f.get("add"), 0.0), unit=UNITS.get(unit, unit), obdb_unit=unit,
        lo=_num(f.get("min")), hi=_num(f.get("max")),
        null_below=_num(f.get("nullmin")), null_above=_num(f.get("nullmax")),
        optimal=(_num(f.get("omin")), _num(f.get("omax")), _num(f.get("oval"))),
        labels=labels, description=str(s.get("description", "")),
        metric=str(s.get("suggestedMetric", "")), hidden=bool(s.get("hidden")))


def parse(doc: dict, name: str = "", path: str = "") -> Signalset:
    """An OBDb signalset (a ``signalsets/v3/*.json``). Raises ValueError if it isn't one."""
    if not isinstance(doc, dict) or not isinstance(doc.get("commands"), list):
        raise ValueError("not an OBDb signalset (no 'commands' list)")
    cmds, skipped = [], []
    for c in doc["commands"]:
        try:
            (svc, ident), = dict(c["cmd"]).items()
            request = bytes([int(svc, 16)]) + bytes.fromhex(ident)
            target = _target(c)
        except (KeyError, TypeError, ValueError, AttributeError):
            skipped.append((str(c.get("hdr", "?")) if isinstance(c, dict) else "?", "not readable"))
            continue
        what = f"{c['hdr']} {svc}{ident}"
        if request[0] not in (0x22, 0x21, 0x01):
            skipped.append((what, f"service {svc} isn't a read"))
            continue
        if str(c.get("proto", "")) in ("9141-2", "14230"):
            skipped.append((what, "a K-line command: not asked yet"))
            continue
        din, dout = _hex(c.get("din")), _hex(c.get("dout"))
        bad = [s for s in (din, dout) if s is not None and s not in READ_SESSIONS]
        if bad:
            skipped.append((what, f"needs diagnostic session {bad[0]:02X}, which a read doesn't enter"))
            continue
        sigs = [_signal(s) for s in c.get("signals") or [] if isinstance(s, dict)]
        if not sigs:
            skipped.append((what, "no signals"))
            continue
        tmo = _hex(c.get("tmo"))
        cid = ".".join([str(c["hdr"]).upper()] + ([str(c["rax"]).upper()] if c.get("rax") is not None else [])
                       + [f"{svc}{ident}".upper()])
        cmds.append(Command(target, request, sigs, bool(c.get("dbg")), Filter.from_json(c.get("filter")),
                            Filter.from_json(c.get("dbgfilter")), _num(c.get("freq"), 1.0) or 1.0,
                            tmo * ATST_UNIT if tmo else None, bool(c.get("fcm1")), din, dout, cid))
    modules = [{"hdr": str(e["hdr"]).upper(), "eax": _hex(e.get("eax")), "rax": _hex(e.get("rax")),
                "filter": Filter.from_json(e.get("filter")), "type": str(e.get("type", ""))}
               for e in doc.get("ecu") or [] if isinstance(e, dict) and "hdr" in e]
    synth = []
    for s in doc.get("synthetics") or []:
        if isinstance(s, dict) and isinstance(s.get("formula"), dict):
            unit = str(s.get("unit", ""))
            synth.append(SyntheticDef(str(s.get("id", "")), str(s.get("name") or s.get("id") or "?"),
                                      str(s.get("path", "")), UNITS.get(unit, unit), unit, _num(s.get("min")),
                                      _num(s.get("max")), str(s.get("suggestedMetric", "")), dict(s["formula"])))
    return Signalset(name, path, cmds, modules, synth, list(doc.get("signalGroups") or []),
                     _hex(doc.get("diagnosticLevel")), skipped, str(doc.get("notice", "")))


# --- files ---------------------------------------------------------------------------------------

def year_file(folder: str, year: int | None) -> str:
    """Of a model's signalset files (``default.json``, ``2012-2020.json`` ...), the one for ``year``:
    the narrowest range holding it, else ``default.json``."""
    best, width = os.path.join(folder, "default.json"), None
    if year is not None:
        for n in os.listdir(folder):
            m = YEAR_FILE_RE.match(n)
            if m and int(m.group(1)) <= year <= int(m.group(2)):
                w = int(m.group(2)) - int(m.group(1))
                if width is None or w < width:
                    best, width = os.path.join(folder, n), w
    return best


def load(path: str, year: int | None = None) -> Signalset:
    """A signalset file, or a model's folder of them (the file for ``year`` is picked)."""
    name = os.path.splitext(os.path.basename(path.rstrip(os.sep)))[0]
    if os.path.isdir(path):
        path = year_file(path, year)
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    s = parse(doc, name, path)
    if year is not None:
        apply_ours(s, year)
    return s


# --- our own additions and corrections -----------------------------------------------------------
#
# OBDb's files stay as OBDb publishes them. What our own captures show about a model goes in a file of
# ours with the same name, in OBDb's format (so it can be offered upstream), in ``ours_dirs()``. Each
# command in it is for the years its ``filter`` names, and carries its ``source`` (the capture and
# what showed it):
#   * signals given: it replaces OBDb's command with the same ID for those years (or adds one);
#   * ``"signals": []``: the command isn't on those years (it answers, but not with that value):
#     OBDb's is left out;
# and ``"confirmed"`` lists OBDb commands our captures checked, by ID and years: those count as
# confirmed for those years, without the '?'.

def ours_dirs() -> list[str]:
    """Where our own files are: the user's (``~/.config/canopener/obdb-ours``) first, then the ones
    that ship with CANopener (``canopener/obdb_ours``)."""
    from . import config
    return [os.path.join(config.config_dir(), "obdb-ours"),
            os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "obdb_ours")]


def _ours_docs(name: str) -> list[tuple[str, dict]]:
    out = []
    for d in reversed(ours_dirs()):                     # shipped first, so the user's own win
        p = os.path.join(d, name + ".json")
        try:
            with open(p, encoding="utf-8") as f:
                doc = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(doc, dict):
            out.append((p, doc))
    return out


def _wire(c) -> tuple:
    """What goes on the wire for a command (ours as a dict, or a parsed ``Command``): module, answer
    ID and request. OBDb's IDs name the answer ID only sometimes, so they're not compared."""
    if isinstance(c, dict):
        dummy = {k: v for k, v in c.items() if k not in ("filter", "signals")}
        dummy["signals"] = [{"id": "_", "fmt": {"len": 8}}]
        parsed = parse({"commands": [dummy]}).commands
        if not parsed:
            raise ValueError("not a command we can read")
        c = parsed[0]
    t = c.target
    return (t.request_id, t.response_id, t.extended, t.address, bytes(c.request))


def apply_ours(s: Signalset, year: int) -> Signalset:
    """Put our own file's commands for ``year`` over OBDb's (see above); ``s.ours`` says what changed."""
    for path, doc in _ours_docs(s.name):
        where = os.path.basename(path)
        for c in doc.get("commands") or []:
            try:
                key, years = _wire(c), Filter.from_json(c.get("filter"))
            except (KeyError, TypeError, ValueError, AttributeError):
                s.ours.append((str(c.get("hdr", "?")) if isinstance(c, dict) else "?", f"not readable ({where})"))
                continue
            if years is not None and not years.matches(year):
                continue
            what = f"{c['hdr']} {''.join(dict(c['cmd']).popitem())}"
            why = str(c.get("source") or where)
            kept = [x for x in s.commands if _wire(x) != key]
            replaced, s.commands = len(s.commands) - len(kept), kept
            if not c.get("signals"):
                s.ours.append((what, f"not on {year}: {why}"))
                continue
            mine = parse({"commands": [{k: v for k, v in c.items() if k != "filter"}]}, s.name, path)
            for m in mine.commands:
                m.debug, m.debug_years, m.years = bool(c.get("dbg")), None, years
                for sig in m.signals:
                    sig.source = why
            s.commands += mine.commands
            s.ours.append((what, ("corrected" if replaced else "added") + f" for {year}: {why}"))
        for k in doc.get("confirmed") or []:
            try:
                key, years = _wire(k), Filter.from_json(k.get("filter"))
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
            if years is not None and not years.matches(year):
                continue
            hit = [x for x in s.commands if _wire(x) == key and not x.signals[0].source]
            for x in hit:
                x.confirmed_years = years or Filter(years=(year,))
            if hit:
                s.ours.append((f"{k['hdr']} {''.join(dict(k['cmd']).popitem())}",
                               f"confirmed for {year}: {k.get('source') or where}"))
    return s


def installed(folder: str | None = None) -> list[str]:
    """The signalsets that can be used, by name ('Subaru-Impreza'): single files and model folders."""
    names = set()
    for d in dirs(folder):
        try:
            entries = os.listdir(d)
        except OSError:
            continue
        for n in entries:
            p = os.path.join(d, n)
            if n.endswith(".json") and os.path.isfile(p):
                names.add(n[:-5])
            elif os.path.isfile(os.path.join(p, "default.json")):
                names.add(n)
    return sorted(names)


def path_of(name: str, folder: str | None = None) -> str:
    """Where a signalset is: its model folder or its file, in the first folder that has it."""
    for d in dirs(folder):
        for p in (os.path.join(d, name), os.path.join(d, name + ".json")):
            if os.path.exists(p):
                return p
    return os.path.join(dirs(folder)[0], name + ".json")


def _signalset_files(src: str) -> tuple[str, list[str]]:
    """A downloaded signalset: a file, an OBDb checkout or its signalsets/v3 folder.
    Returns (the folder or file, the json files in it)."""
    if os.path.isfile(src):
        return src, [src]
    for d in (os.path.join(src, "signalsets", "v3"), src):
        if os.path.isdir(d):
            files = sorted(os.path.join(d, n) for n in os.listdir(d) if n == "default.json" or YEAR_FILE_RE.match(n))
            if files:
                return d, files
    raise ValueError(f"{src}: no OBDb signalset in it (signalsets/v3/default.json)")


def import_file(src: str, name: str = "", folder: str | None = None) -> tuple[str, Signalset]:
    """Install a downloaded signalset unchanged: one file, or a model's whole checkout /
    ``signalsets/v3`` folder (its year files too, and its LICENSE). ``name``: 'Make-Model' (default:
    from the file name or the checkout's folder). Returns (where it went, the parsed signalset)."""
    where, files = _signalset_files(src)
    if not any(load(f).commands for f in files):
        raise ValueError("no readable commands in it")
    single_file = os.path.isfile(src) and os.path.basename(src) != "default.json"
    if not name:
        parts = os.path.abspath(where).split(os.sep)
        if single_file:
            name = os.path.splitext(parts[-1])[0]
        elif os.path.isfile(src):               # .../Make-Model/signalsets/v3/default.json
            name = parts[-4] if len(parts) >= 4 else ""
        else:
            name = parts[-3] if parts[-2:] == ["signalsets", "v3"] and len(parts) >= 3 else parts[-1]
    if not FILE_RE.match(name + ".json") or name in ("default", "v3"):
        raise ValueError(f"{name!r} isn't a usable name: letters, digits, '-' and '_' (e.g. Subaru-Impreza)")
    folder = folder or user_dir()
    os.makedirs(folder, exist_ok=True)
    single, model = os.path.join(folder, name + ".json"), os.path.join(folder, name)
    if single_file:
        if os.path.isdir(model):
            shutil.rmtree(model)
        shutil.copyfile(src, single)
        dest = single
    else:
        if os.path.exists(single):
            os.remove(single)
        os.makedirs(model, exist_ok=True)
        for f in files:
            shutil.copyfile(f, os.path.join(model, os.path.basename(f)))
        d = os.path.dirname(files[0])
        root = os.path.dirname(os.path.dirname(d)) if d.endswith(os.path.join("signalsets", "v3")) else d
        if os.path.isfile(os.path.join(root, "LICENSE")):
            shutil.copyfile(os.path.join(root, "LICENSE"), os.path.join(model, "LICENSE"))
        dest = model
    s = load(dest)
    s.name = name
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


# --- reading -------------------------------------------------------------------------------------

class Decoder:
    """Values from the frames on the bus, whoever asked: answers to a signalset's commands,
    reassembled per answer ID, and the synthetics worked out from them. ``feed`` returns
    [(answer id, SignalDef or SyntheticDef, value as shown)]; hidden signals feed synthetics only."""

    def __init__(self, commands: list[Command], synthetics: list | None = None):
        self.by_answer: dict[tuple, list[Command]] = {}
        for c in commands:
            self.by_answer.setdefault((c.target.response_id, c.target.extended, c.target.rx_address), []).append(c)
        self.synthetics = list(synthetics or [])
        self.values: dict[str, object] = {}     # latest decoded value by signal id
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
        out, changed = [], set()
        for c in cmds:
            for s, v in c.values(done[1]):
                self.values[s.id] = v
                changed.add(s.id)
                if not s.hidden:
                    out.append((can_id, s, s.shown(v)))
        for syn in self.synthetics:
            if syn.inputs() & changed:
                v = syn.compute(self.values)
                if v is not None:
                    self.values[syn.id] = v
                    if not syn.hidden:
                        out.append((can_id, syn, v))
        return out


def ask(client, cmd: Command, default_timeout: float) -> bytes:
    """Send one command through a ``core.uds.UdsClient``: its session first and after (``din`` /
    ``dout``), its own longer wait (``tmo``). Raises like ``UdsClient.request``."""
    client.timeout = max(default_timeout, cmd.timeout or 0.0)
    try:
        if cmd.session_in is not None:
            client.request(bytes([0x10, cmd.session_in]))
        return client.request(cmd.request)
    finally:
        if cmd.session_out is not None:
            try:
                client.request(bytes([0x10, cmd.session_out]))
            except Exception:           # noqa: BLE001 - the module goes back by itself after a few seconds
                pass


def client_for(session, cmd: Command, clients: dict, timeout: float):
    """One ``UdsClient`` per module; tells the backend when a command wants its own flow control
    (``fcm1``: an ELM327 adapter then sends it to the module's request ID)."""
    from .uds import UdsClient
    t = cmd.target
    key = (t.request_id, t.extended, t.address, t.response_id)
    client = clients.get(key)
    if client is None:
        client = clients[key] = UdsClient(session, target=t, timeout=timeout)
    if cmd.flow_control:
        hint = getattr(getattr(session, "backend", None), "force_flow_control", None)
        if hint is not None:
            try:
                hint(t)
            except OSError:             # the adapter can't reach this module: the request says so
                pass
    return client


def read_once(session, commands: list[Command], timeout: float = 0.5, stop=None) -> list[tuple[Command, list]]:
    """Ask each command once: [(command, [(SignalDef, value)])], and [] for the ones that went
    unanswered or were refused."""
    out = []
    clients: dict = {}
    try:
        for c in commands:
            if stop is not None and stop():
                break
            client = client_for(session, c, clients, timeout)
            try:
                answer = ask(client, c, timeout)
            except Exception:           # noqa: BLE001 - no answer, refused, not reachable here
                answer = b""
            out.append((c, c.values(answer) if answer else []))
    finally:
        for client in clients.values():
            client.close()
    return out


def due(commands: list[Command], last: dict, now: float | None = None) -> list[Command]:
    """The commands whose own interval (``freq``) has passed since they were last asked
    (``last``: id(command) -> time)."""
    now = time.time() if now is None else now
    return [c for c in commands if now - last.get(id(c), 0.0) >= c.freq]
