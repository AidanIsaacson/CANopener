"""The built-in device library: what CANopener knows about a controller once it has said what it is.

A CANopen node answers its identity (0x1018 vendor ID / product code, 0x1008 device name) when
asked. A device file says, for one maker's device: its plain name, how to recognise it, names
(and, where the maker publishes them, units and scales) for the objects it maps into its PDOs,
how its EMCY codes are built, and how its fault history is cleared. ``match`` finds the entry
for an identity; ``Device.object`` names a mapped object.

Files: ``canopener/devices/*.json`` (built in, public sources only, each citing them: CLAUDE.md
"Provenance") then a plugin's (its ``device_dirs()``), then ``~/.config/canopener/devices/*.json``
(yours): an entry read later with the same ``id`` replaces the one before. Format::

    {"vendor": "0x4349", "maker": "Curtis Instruments",
     "source": "where every fact in this file comes from",
     "devices": [
        {"id": "curtis-1220e", "name": "Curtis 1220E steering controller",
         "match": {"name": ["1220"], "product": ["0x0000..."]},      # any one is enough
         "objects": {"0x352F:0": {"name": "Motor speed", "unit": "rpm", "scale": 1}},
         "faults": {"0xFF12": {"name": "...", "does": "...", "clears": "...",   # by EMCY error code,
                               "watch": ["Motor temperature"]},     # live values to show with it
                    "12": {...}},                                              # or 0xFF + these hex digits
         "receives": {"1": [{"name": "Display text", "start": 2, "length": 3, "type": "text"}]},
         "sends": {"1": [...]},          # what's in its PDOs by number, as profile signals without an ID
         "emcy": "FFxxh: the code its status LED flashes (xx)",
         "clear": "how its fault history is cleared, in words",
         "clear_by": {"object": "0x20F0:1", "values": [0, 1]},    # ...and as writes, when it's an object
         "unconfirmed": ["what isn't checked against a capture yet"]}]}

``"match": {"hardware": ["ACE0"]}`` goes by the hardware version text (0x1009), the whole of it:
Zapi's says which controller it is. A node that gives no vendor ID still matches when its device
name is one of the file's ``"anonymous"`` names (what that maker's nodes answer when they don't say).
``"like": "zapi-2uc"`` takes the faults (its own are added), EMCY format, fault log and clear method of an earlier
entry, in the same file or one read before it: a plugin's entry may be like the built-in one it replaces.
A fault's ``"cause"`` and ``"check"`` are shown with its name. The file's ``"numbers"`` are the maker's alarm numbers
that mean the same on all its controllers, for the ones an entry doesn't list.
``"history"`` says what the high 16 bits of its 0x1003 entries are: ``"zapi"``, Zapi's alarm
number (the fault entries' ``"zapi"`` field) and a count; ``"machine"``, a display keeping the
machine's log: where the fault came from and a count, the fault number being the machine maker's.
``"log": "0x1004"`` is where its fault log is, when that isn't 0x1003: sub 0 counts the entries, and each holds
the maker's alarm number (16 bits) and the node it was on (the next byte).
``"alarm": {"pdo": 2, "start": 2, "node": {"248": 4}}`` is where it broadcasts the number of the alarm it has now
(0: none), for a maker whose controllers send no EMCY; ``"node"`` gives, for some numbers, the byte that says
which node it's about.
``"needs": "CIOS"`` names the hardware version of a module's other processor: Auto says so when that
one isn't on the bus.

``"clear_by"`` is the documented clear as SDO writes: each of ``"values"`` written in turn to
``"object"`` (``[0, 1]``: a command that acts when it goes from 0 to 1). The clear uses it first and
falls back to the CiA 301 0x1003 write (``core.canopen.CanopenClient.clear_error_history``). Its
size is the object's own (read first), else ``"size"`` in bytes. ``"known": "as ..."`` says how it's known, when
that isn't the maker's manual.

``"live": ["0x2114:0", ...]`` picks the objects that are measurements, not settings: what Auto asks the
module for, and Live data keeps asking while it's open (``core.sdo_stream``).
``"beside": [{"hardware": ["AE2P", "EPS"], "objects": {...}}]`` adds measurements that belong to one
machine's program, not to every controller of this kind: only when modules with all those hardware
versions are on the bus too.
``"copied": true``: copies of it are around that keep its object numbers, so a node that says nothing
about itself may be tried against them. Not for a maker whose controllers share their numbers.
``"motor": true`` is a motor controller that could drive the wheels or the pump; ``"role"`` (a
``core.roles`` name) is for a device whose name says which job it does. A ``"sends"`` entry with a
``"role"`` is only used when the controller has that job.

``"match": {"any": true}`` makes an entry the maker's fallback: a node with that vendor ID that no
other entry matches gets it (Zapi nodes answer "NA" as their name, so only the vendor tells).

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


@dataclass(frozen=True)
class ClearBy:
    """A device's documented fault-history clear: write each of ``values`` to (index, sub)."""
    index: int
    sub: int
    values: tuple[int, ...] = (1,)
    size: int = 0                         # bytes; 0 = the object's own size (read it first)
    name: str = ""                        # the maker's name for the object
    known: str = "as its maker's manual describes"

    @property
    def place(self) -> str:
        return f"{self.index:04X} sub {self.sub}"


def _clear_by(raw, objects_: dict) -> ClearBy | None:
    if not isinstance(raw, dict):
        return None
    idx, _, sub = str(raw.get("object") or "").partition(":")
    index, s = _int(idx), _int(sub) if sub else 0
    values = tuple(v for v in (_int(x) for x in raw.get("values", [1])) if v is not None)
    if index is None or s is None or not values:
        return None
    named = (objects_.get((index, s)) or {}).get("name", "")
    return ClearBy(index, s, values, _int(raw.get("size")) or 0, str(raw.get("name") or named),
                   str(raw.get("known") or ClearBy.known))


@dataclass(frozen=True)
class AlarmAt:
    """Where a controller broadcasts the number of the alarm it has now: byte ``start`` of its PDO ``pdo``."""
    pdo: int
    start: int
    about: tuple = ()                     # ((alarm number, the byte with the node it's about), ...)

    def cob(self, node: int) -> int:
        return 0x80 + 0x100 * self.pdo + node


def _alarm_at(raw) -> AlarmAt | None:
    if not isinstance(raw, dict) or not 1 <= (_int(raw.get("pdo")) or 0) <= 4:
        return None
    about = tuple((n, b) for k, v in (raw.get("node") or {}).items()
                  if (n := _int(k)) is not None and (b := _int(v)) is not None)
    return AlarmAt(_int(raw["pdo"]), _int(raw.get("start")) or 0, about)


@dataclass
class Device:
    id: str
    name: str
    maker: str
    vendor: int | None
    source: str
    names: tuple[str, ...] = ()           # 0x1008 device names that identify it (case-insensitive, prefix)
    products: tuple[int, ...] = ()        # 0x1018 sub 2 product codes
    hardware: tuple[str, ...] = ()        # 0x1009 hardware version texts (case-insensitive, the whole text)
    anonymous: tuple[str, ...] = ()       # 0x1008 names this maker's nodes give when they don't say who they are
    numbers: dict = field(default_factory=dict)     # the maker's alarm numbers that mean the same everywhere
    history: str = ""                     # layout of a 0x1003 entry's high 16 bits: "zapi", "machine" or ""
    log: int = 0                          # the object its fault log is in, when that isn't 0x1003
    alarm: AlarmAt | None = None          # where it broadcasts the alarm it has now
    code_label: str = ""                  # how its codes are written on the machine: "Hyster {}" (decimal)
    motor: bool = False                   # a motor controller: traction or hydraulics, its name may not say
    live: tuple = ()                      # (index, sub) of the objects that are measurements
    beside: tuple = ()                    # ((hardware versions that must be there too), {(index, sub): object})
    copied: bool = False                  # copies keep its object numbers: a nameless node may be one
    role: str = ""                        # its job, when its name says (core.roles)
    needs: str = ""                       # hardware version of its other processor, which should be there too
    objects: dict = field(default_factory=dict)     # (index, sub) -> {"name", "unit", "scale", ...}
    emcy: str = ""
    clear: str = ""
    clear_by: ClearBy | None = None       # the documented clear as SDO writes, when there is one
    unconfirmed: tuple[str, ...] = ()
    file: str = ""
    faults: dict = field(default_factory=dict)      # "0xFF12" / "12" -> {"name", "does", "clears", ...}
    receives: dict = field(default_factory=dict)    # PDO number -> [profile signal templates]: what it's sent
    sends: dict = field(default_factory=dict)       # PDO number -> [templates]: what it sends
    fallback: bool = False                          # "match": {"any": true}

    def object(self, index: int, sub: int) -> dict | None:
        return self.objects.get((index, sub)) or self.objects.get((index, -1))

    def fault(self, code: int, extra: int | None = None) -> dict | None:
        """What an EMCY / error-history code means on this device: its own entry for the code, or
        for 0xFFxx codes the entry for xx (the maker's code: Curtis flash codes as hex digits).
        ``extra`` is a history entry's high 16 bits: with the maker's alarm number in it
        (``history``), that decides, and the CAN error code beside it doesn't."""
        number = self.alarm_number(extra)
        if number:
            own = next((f for f in self.faults.values() if f.get("zapi") == number), None)
            return own or ({"name": self.numbers[number]} if number in self.numbers else None)
        f = self.faults.get(f"0x{code:04X}")
        if f is None and code >> 8 == 0xFF:
            f = self.faults.get(f"{code & 0xFF:02X}")
        return f

    def measurements(self, there: set[str] = frozenset()) -> list[tuple[tuple[int, int], dict]]:
        """((index, sub), object) for everything to ask it for, with ``there`` the hardware versions of
        the modules on the bus."""
        out = [(where, self.object(*where) or {}) for where in self.live]
        for needed, objs in self.beside:
            if needed <= there:
                out += [((i, max(s, 0)), o) for (i, s), o in objs.items()]
        return out

    def alarm_number(self, extra: int | None) -> int:
        """The maker's own alarm number in a history entry's high 16 bits, or 0."""
        return extra & 0xFF if extra and self.history == "zapi" else 0

    def label(self, code: int, extra: int | None = None) -> str:
        """The code as it's looked up: the maker's alarm number where there is one."""
        number = self.alarm_number(extra)
        if number:
            return f"{self.maker} {number}"
        if self.code_label:
            return self.code_label.format(code)
        return f"Fault {code}" if 0 < code < 0x100 else f"EMCY {code:04X}"

    def times(self, extra: int | None) -> int:
        """How often a history entry says it happened, or 0 (it doesn't say)."""
        return extra >> 8 if extra and self.history else 0

    def fault_text(self, code: int, extra: int | None = None) -> str | None:
        number, f = self.alarm_number(extra), self.fault(code, extra)
        if f is None and self.code_label:
            return f"{self.code_label.format(code)}: the machine's own fault number, no description for it here"
        if f is None and number:
            return f"{self.maker} alarm {number} (not in the list for this controller)"
        return str(f.get("name") or "") or None if f else None

    def fault_detail(self, code: int, extra: int | None = None) -> str:
        """The longer form, for a report or a details page: name, cause, what to check, what it does,
        how it clears."""
        f = self.fault(code, extra)
        if not f:
            return self.fault_text(code, extra) or ""
        bits = [str(f.get("name", ""))]
        if f.get("cause"):
            bits.append(str(f["cause"]))
        if f.get("check"):
            bits.append(f"check: {f['check'].replace(';', ',')}")
        if f.get("does"):
            bits.append(f"it {f['does']}")
        if f.get("clears"):
            bits.append(f"clears: {f['clears']}")
        return "; ".join(b for b in bits if b)


@dataclass
class Vendor:
    vendor: int
    maker: str
    source: str
    also: tuple[int, ...] = ()            # other vendor IDs its nodes give


@dataclass
class Library:
    devices: list[Device] = field(default_factory=list)
    vendors: dict[int, Vendor] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)

    def same_maker(self, vendor: int | None) -> int | None:
        """The vendor ID this library files a maker under, for any of the ones its nodes give."""
        return next((v.vendor for v in self.vendors.values() if vendor in v.also), vendor)

    def maker(self, vendor: int | None) -> str:
        vendor = self.same_maker(vendor)
        v = self.vendors.get(vendor) if vendor is not None else None
        return v.maker if v else ""

    def match(self, vendor: int | None, product: int | None = None, name: str = "",
              hardware: str = "") -> tuple[Device | None, str]:
        """(device, how it matched) for an identity, or (None, ""). The product code is the
        strongest match, then the hardware version, then the device name; all only within the same
        vendor when the vendor is known. A hardware version is a short text anyone could use, so
        without a vendor ID it only counts beside one of that maker's ``anonymous`` names."""
        name = (name or "").strip().lower()
        given, vendor = vendor, self.same_maker(vendor)
        same = [d for d in self.devices if vendor is None or d.vendor is None or d.vendor == vendor]
        if product:
            for d in same:
                if product in d.products:
                    return d, f"product code {product:08X}"
        hw = (hardware or "").strip().upper()
        if hw:
            for d in same:
                if hw in d.hardware and (vendor is not None and d.vendor == vendor or name in d.anonymous):
                    return d, f"hardware version '{hw}'"
        if name:
            for d in same:
                if any(name.startswith(n.lower()) for n in d.names):
                    return d, f"device name '{name}'"
        if vendor is not None:
            for d in same:
                if d.fallback and d.vendor == vendor:
                    return d, f"vendor ID {given:08X} (the maker's general entry)"
        return None, ""

    def get(self, device_id: str) -> Device | None:
        return next((d for d in self.devices if d.id == device_id), None)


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


def _places(raw) -> tuple:
    """``["0x2114:0"]`` -> ((0x2114, 0),)."""
    out = []
    for key in raw or []:
        idx, _, sub = str(key).partition(":")
        if (i := _int(idx)) is not None:
            out.append((i, _int(sub) or 0))
    return tuple(out)


def _layouts(raw) -> dict:
    """``{"1": [signal, ...]}`` -> {1: [...]}: a PDO's bytes, as profile signal entries without an ID."""
    out = {}
    for k, v in (raw or {}).items():
        n = _int(k)
        if n is not None and isinstance(v, list):
            out[n] = [dict(t) for t in v if isinstance(t, dict) and t.get("name")]
    return out


_ALIKE = ("faults", "emcy", "clear", "clear_by", "history", "log", "alarm")     # what "like" takes over


def loads(doc: dict, file: str = "", earlier: dict | None = None) -> tuple[list[Device], Vendor | None]:
    """A device file's entries. ``earlier`` collects each one as written, for a later file's ``"like"``."""
    ids = doc.get("vendor")
    ids = [v for v in (_int(x) for x in (ids if isinstance(ids, list) else [ids])) if v is not None]
    vendor = ids[0] if ids else None
    maker = str(doc.get("maker") or "")
    source = str(doc.get("source") or "")
    anonymous = tuple(str(n).strip().lower() for n in doc.get("anonymous", []))
    numbers = {n: str(v) for k, v in (doc.get("numbers") or {}).items() if (n := _int(k)) is not None}
    out, raw = [], earlier if earlier is not None else {}
    for d in doc.get("devices", []):
        like = raw.get(str(d.get("like") or ""), {})
        d = {**{k: like[k] for k in _ALIKE if k in like}, **d}
        d["faults"] = {**like.get("faults", {}), **(d.get("faults") or {})}
        d["numbers"] = {**like.get("numbers", {}), **numbers}
        raw[str(d.get("id") or "")] = d
        m = d.get("match") or {}
        out.append(Device(
            id=str(d.get("id") or ""), name=str(d.get("name") or d.get("id") or "?"), maker=maker,
            vendor=_int(d.get("vendor")) if d.get("vendor") is not None else vendor,
            source=str(d.get("source") or source),
            names=tuple(str(n) for n in m.get("name", [])),
            products=tuple(p for p in (_int(x) for x in m.get("product", [])) if p is not None),
            hardware=tuple(str(h).strip().upper() for h in m.get("hardware", [])), anonymous=anonymous,
            numbers=d["numbers"],
            history=str(d.get("history") or ""), log=_int(d.get("log")) or 0, alarm=_alarm_at(d.get("alarm")),
            code_label=str(d.get("code_label") or ""),
            motor=bool(d.get("motor")), live=_places(d.get("live")),
            beside=tuple((frozenset(str(h).strip().upper() for h in b.get("hardware", [])), _objects(b.get("objects")))
                         for b in d.get("beside", []) if b.get("hardware")),
            copied=bool(d.get("copied")), role=str(d.get("role") or ""),
            needs=str(d.get("needs") or "").strip().upper(),
            objects=(objs := _objects(d.get("objects"))), emcy=str(d.get("emcy") or ""),
            clear=str(d.get("clear") or ""), clear_by=_clear_by(d.get("clear_by"), objs),
            unconfirmed=tuple(str(u) for u in d.get("unconfirmed", [])), file=file,
            faults={str(k): v for k, v in (d.get("faults") or {}).items() if isinstance(v, dict)},
            fallback=bool(m.get("any")),
            receives=_layouts(d.get("receives")), sends=_layouts(d.get("sends"))))
    return out, (Vendor(vendor, maker, source, tuple(ids[1:])) if vendor is not None and maker else None)


def load(dirs: list[str] | None = None) -> Library:
    """Every device file, built-in first. A broken file is skipped and noted in ``problems``."""
    lib = Library()
    by_id: dict[str, int] = {}
    earlier: dict = {}
    if dirs is None:
        from .. import plugins
        dirs = [BUILTIN_DIR, *plugins.extra_device_dirs(), user_dir()]
    for folder in dirs:
        for path in sorted(glob.glob(os.path.join(folder, "*.json"))):
            try:
                with open(path, encoding="utf-8") as f:
                    devs, vendor = loads(json.load(f), path, earlier)
            except (OSError, ValueError, AttributeError, TypeError) as e:
                lib.problems.append(f"{os.path.basename(path)}: {e}")
                continue
            if vendor is not None:
                before = lib.vendors.get(vendor.vendor)
                if before is not None:              # (a later file adds to a maker, it doesn't drop its other IDs)
                    vendor.also = tuple(dict.fromkeys(before.also + vendor.also))
                lib.vendors[vendor.vendor] = vendor
            for d in devs:
                if d.id in by_id:
                    lib.devices[by_id[d.id]] = d
                else:
                    by_id[d.id] = len(lib.devices)
                    lib.devices.append(d)
    return lib


# --- the library in use, and which device each node is ------------------------------------------
_library: Library | None = None


def library(reload: bool = False) -> Library:
    """The device files, loaded once (``reload`` reads them again: Auto does at the start)."""
    global _library
    if _library is None or reload:
        _library = load()
    return _library


# node ID -> the Device its error codes are described by (assign / assign_all keep it in step).
_assigned: dict[int, Device] = {}


def assigned(node: int) -> Device | None:
    """The device a node was matched to (by Auto or a profile's "devices"), or None."""
    return _assigned.get(node)


def assign(node: int, device: Device | None):
    """From now on, ``node``'s error codes are described by ``device`` (None: the CiA 301 class)."""
    from .. import canopen
    if device is None:
        canopen.NODE_FAULTS.pop(node, None)
        _assigned.pop(node, None)
    else:
        canopen.NODE_FAULTS[node] = device.fault_text
        _assigned[node] = device


def assign_all(by_node: dict):
    """A profile's ``"devices"`` (node -> device id): exactly those nodes, nothing else."""
    from .. import canopen
    lib = library() if by_node else None
    canopen.NODE_FAULTS.clear()
    _assigned.clear()
    for node, device_id in (by_node or {}).items():
        d = lib.get(str(device_id)) if lib is not None else None
        if d is not None:
            canopen.NODE_FAULTS[node] = d.fault_text
            _assigned[node] = d
