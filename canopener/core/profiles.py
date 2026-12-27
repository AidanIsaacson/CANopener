"""Machine profiles: per make/model labels for source addresses, SPNs, PGNs and custom signals.

A profile is a JSON file. Built-in profiles ship in ``canopener/profiles``; user profiles go
in ``~/.config/canopener/profiles`` (that's also where generated / private profiles belong,
so OEM data never has to live in this repository). Numbers may be decimal or "0x.." strings::

    {
      "name": "Example loader",
      "description": "...",
      "protocol": "j1939",
      "sources": {"0x27": "Machine controller"},
      "spns":    {"520205": "OEM code description"},
      "pgns":    {"0xFF10": "Boom status (proprietary)"},
      "detect":  {"addresses": ["0x00", "0x27", "0xE4"], "min_match": 2},
      "signals": [
        {"name": "Boom angle raw", "pgn": "0xFF10", "sa": "0x27", "start": 1, "length": 2,
         "unit": "counts", "decimals": 0, "group": "Boom"},
        {"name": "Seat switch", "pgn": "0xFF10", "start": 4, "bit": 4, "bits": 1,
         "enum": {"0": "Open", "1": "Closed"}, "group": "Operator"}
      ]
    }

Signal keys: ``name``, ``pgn`` (or ``id``, below), ``start`` (0-based byte) are required. Optional:

* ``length`` (bytes: 1, 2, 4) for whole-byte values, or ``bit`` (0 = LSB of ``start``) and
  ``bits`` (width) for bit fields, which may span bytes (J1939 / Intel order)
* ``scale`` (default 1), ``offset`` (default 0), ``unit``, ``decimals``, ``signed``
* ``spn``, ``group`` (Live Data grouping), ``enum`` (raw value -> text), ``low`` / ``high``
  (normal range; values outside it are highlighted)
* ``sa``: only decode from this source address, or a list of addresses
* ``na_check``: treat all-ones / J1939 error values as "not available" (default true for
  standard PGNs, false for proprietary ones and 11-bit IDs)
* ``id`` instead of ``pgn``: an 11-bit CAN ID, e.g. a CANopen PDO (``"0x181"`` = TPDO1 of node 1)
* ``"order": "big"``: a 2- or 4-byte value with its high byte first (default little-endian)
* ``"note"``: a caveat shown beside the value, in Live data and the capture summary ("reads
  double on the 2015s, check against the dash"); ``"verified"``: what it was checked against and
  when ("2019 F-550, dash gauge, 2026-12-14"). A scaling worked out on one machine can be wrong on
  the next: say so where the value is read.
* ``"type": "text"``: ``length`` (1-8) bytes of ASCII text, e.g. a display message. No scale,
  unit, range, bit field or enum; the Live views show the latest message and the last few seen.
  ``"charset": "hex-digits"`` reads the bytes 0-15 as the digits 0-F (Curtis 3140-style displays)

CANopen (11-bit) machines, alongside or instead of J1939::

      "nodes": {"0x01": "Traction controller", "0x02": "Pump controller"},
      "emcy":  {"0xFF01": "OEM text for a manufacturer EMCY code"},
      "detect": {"nodes": ["0x01", "0x02"]}

``nodes`` names CANopen node IDs (like ``sources`` for J1939 addresses), ``emcy`` describes
manufacturer EMCY error codes, and ``detect.nodes`` recognises the machine from the nodes heard.

``"watch": {"spns": {"520205": [190, "Boom angle raw"]}, "emcy": {"0xFF01": ["Motor temp"]}}``
lists the live values to show with a fault code (``core.code_live``): SPNs as numbers, any
signal by its name. They come first, before the built-in group for a standard SPN.

``protocol`` is what the machine speaks: ``"j1939"`` (the default: fault codes, live data,
network, machine info), ``"canopen"`` (the same screens for CANopen nodes: EMCY errors and error
history, node states, NMT; nothing J1939 is shown or sent), ``"j1939+canopen"`` (both on one bus,
for the machines that mix them) or ``"obd2"`` (a car / light truck: the OBD-II reader instead).
Front-ends show only the screens for the active profile's protocol (``speaks_j1939`` /
``speaks_canopen``).

``"checked_on": {"software": ["0.1.70", "SIM 2.1.0"]}`` lists the software versions the
profile's values were checked on (CANopen 0x100A, a J1939 software ID). Auto compares them with
what the modules report and says when this machine's differ (``software_check``): a value worked
out on one firmware can move on the next. It never stops the profile being used.

``detect`` lets the app recognise a machine from the source addresses it sees on the bus and
offer to switch to the profile. The same list is the machine's modules for the missing-module
check (``core.roster``): one the profile lists that isn't heard is flagged. When those should
differ (say ``detect`` names only a few telling modules), ``"expect": {"addresses": [...],
"nodes": [...]}`` lists the modules to check instead.

``extends`` (a profile id) builds on another profile: its sources, SPN / PGN names, signals,
detect section and protocol carry over, and this file only adds or replaces things. A signal here
replaces the base's signal at the same place (PGN, byte, bit, width). That's how labels you make
in the app (``core.labeling``) sit on top of a built-in profile without copying it, so the base
keeps getting updates.

Applying a profile fills the override tables in ``canopener.j1939`` so every view (GUI,
CLI, reports, a future on-device UI) picks the labels up without knowing about profiles.
"""

import dataclasses
import glob
import json
import os
from dataclasses import dataclass, field

from .. import canopen
from ..canopen import emcy as canopen_emcy
from ..j1939 import addresses, constants, signals, spn
from ..j1939.signals import Signal
from . import config, units

J1939, OBD2, CANOPEN, J1939_CANOPEN = "j1939", "obd2", "canopen", "j1939+canopen"
PROTOCOLS = (J1939, OBD2, CANOPEN, J1939_CANOPEN)
BUILTIN_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "profiles")


def user_dir() -> str:
    return os.path.join(config.config_dir(), "profiles")


@dataclass
class Profile:
    id: str
    name: str
    description: str = ""
    sources: dict[int, str] = field(default_factory=dict)
    spns: dict[int, str] = field(default_factory=dict)
    pgns: dict[int, str] = field(default_factory=dict)
    signals: list[Signal] = field(default_factory=list)
    detect_addresses: frozenset[int] = frozenset()
    detect_min: int = 0
    path: str = ""
    builtin: bool = False
    protocol: str = J1939
    extends: str = ""           # id of the profile this one builds on ("" = standalone)
    nodes: dict[int, str] = field(default_factory=dict)        # CANopen node ID -> name
    emcy: dict[int, str] = field(default_factory=dict)         # CANopen EMCY code -> text
    devices: dict[int, str] = field(default_factory=dict)      # CANopen node ID -> device-library id
    detect_nodes: frozenset[int] = frozenset()
    watch_spns: dict[int, tuple] = field(default_factory=dict)  # J1939 SPN -> values to show with it
    watch_emcy: dict[int, tuple] = field(default_factory=dict)  # CANopen EMCY code -> values to show
    # The machine's modules for the missing-module check (core.roster): "expect", else "detect".
    expect_addresses: frozenset[int] = frozenset()
    expect_nodes: frozenset[int] = frozenset()
    reads: list[Signal] = field(default_factory=list)   # CANopen objects to ask for (Signal.read)
    by_auto: bool = False       # Auto made it (core.auto): a newer run may replace it
    software: tuple[str, ...] = ()  # the software versions its values were checked on ("checked_on")

    @property
    def replaceable(self) -> bool:
        """Auto may put its own result in this one's place: nobody picked it for this machine."""
        return self.by_auto or self.id in GENERIC.values()


class ProfileError(ValueError):
    pass


def _int(v) -> int:
    if isinstance(v, int):
        return v
    return int(str(v).strip(), 0)


def _num_map(d: dict, what: str) -> dict[int, str]:
    try:
        return {_int(k): str(v) for k, v in (d or {}).items()}
    except ValueError as e:
        raise ProfileError(f"bad {what} key: {e}") from None


def _watch(doc: dict) -> tuple[dict, dict]:
    """``"watch"``: {"spns": {spn: [SPN or signal name ...]}, "emcy": {code: [...]}}."""
    w = doc.get("watch") or {}
    try:
        def one(d):
            return {_int(k): tuple(_int(x) if isinstance(x, int) or str(x).strip().isdigit() else str(x)
                                   for x in (v if isinstance(v, list) else [v])) for k, v in (d or {}).items()}
        return one(w.get("spns")), one(w.get("emcy"))
    except (ValueError, TypeError, AttributeError) as e:
        raise ProfileError(f"bad watch section: {e}") from None


def _opt_float(v):
    return None if v is None else float(v)


def parse_signal(s: dict) -> Signal:
    can_id = None
    if s.get("id") is not None and s.get("pgn") is None:
        can_id = _int(s["id"])
        if not 0 <= can_id <= 0x7FF:
            raise ValueError("id must be an 11-bit CAN ID (0x000-0x7FF)")
        pgn = -1
    else:
        pgn = _int(s["pgn"])
    order = str(s.get("order", "little")).lower()
    if order not in ("little", "big"):
        raise ValueError("order must be 'little' or 'big'")
    bits = int(s.get("bits", 0))
    bit = int(s.get("bit", 0))
    length = int(s.get("length", 1))
    kind = str(s.get("type", "") or "").lower()
    if kind in ("number", "numeric"):
        kind = ""
    if kind not in ("", signals.TEXT):
        raise ValueError("type must be 'text' (or left out for a number)")
    charset = str(s.get("charset", "") or "").lower()
    if charset not in signals.CHARSETS:
        raise ValueError(f"charset must be one of: {', '.join(c for c in signals.CHARSETS if c)}")
    if charset and kind != signals.TEXT:
        raise ValueError("charset is for text signals (\"type\": \"text\")")
    if kind == signals.TEXT:
        if bits or s.get("enum") or s.get("signed") or s.get("scale") not in (None, 1) \
                or s.get("offset") not in (None, 0) or order == "big":
            raise ValueError("a text signal is whole bytes of ASCII: no bits, enum, signed, scale, offset or order")
        if not 1 <= length <= 8 or int(s["start"]) + length > 8:
            raise ValueError("a text signal is 1-8 bytes and has to fit in the 8-byte frame")
    elif bits:
        if not 1 <= bits <= 64 or not 0 <= bit <= 7:
            raise ValueError("bits must be 1-64 and bit 0-7")
        length = (bit + bits + 7) // 8
    elif length not in (1, 2, 4):
        raise ValueError("length must be 1, 2 or 4 (or use bit / bits)")
    if order == "big" and bits:
        raise ValueError("big-endian ('order': 'big') works for whole bytes (length 2 or 4), not bit fields")
    state = " ".join(str(s.get("state") or "").split())
    try:
        state_above = float(s.get("state_above", 0))
    except (TypeError, ValueError):
        raise ValueError("state_above must be a number") from None
    if state and kind:
        raise ValueError("a state comes from a number, not a text signal")
    sa = s.get("sa")
    if isinstance(sa, list):
        sa = tuple(_int(x) for x in sa) or None
    elif sa is not None:
        sa = _int(sa)
    enum = tuple(sorted((_int(k), str(v)) for k, v in (s.get("enum") or {}).items()))
    return Signal(
        name=str(s["name"]), pgn=pgn, start=int(s["start"]), length=length,
        scale=float(s.get("scale", 1)), offset=float(s.get("offset", 0)),
        unit="" if kind else units.normalize_unit(str(s.get("unit") or "")),
        spn=_int(s["spn"]) if s.get("spn") is not None else None,
        decimals=int(s.get("decimals", 0 if (enum or bits == 1) else 1)), sa=sa,
        # Proprietary payloads don't follow the J1939 'not available' convention.
        na_check=bool(s.get("na_check", can_id is None and not constants.is_proprietary(pgn))),
        bit=bit, bits=bits, signed=bool(s.get("signed", False)), enum=enum,
        group=str(s.get("group", "")), low=_opt_float(s.get("low")), high=_opt_float(s.get("high")),
        can_id=can_id, big_endian=order == "big" and length > 1, kind=kind, charset=charset,
        note=str(s.get("note") or "").strip(), verified=str(s.get("verified") or "").strip(),
        state=state, state_above=state_above,
    )


def parse_read(r: dict) -> Signal:
    """A ``"reads"`` entry: a value a CANopen node gives when asked. ``{"name", "node", "index", "sub",
    "length", "signed", "scale", "offset", "unit", "decimals", "group", "note", "verified"}``."""
    node, index, sub = _int(r["node"]), _int(r["index"]), _int(r.get("sub", 0))
    if not 1 <= node <= 127 or not 0 <= index <= 0xFFFF or not 0 <= sub <= 0xFF:
        raise ValueError("node must be 1-127, index 0-0xFFFF and sub 0-255")
    sig = parse_signal({**{k: v for k, v in r.items() if k not in ("node", "index", "sub")},
                        "id": "0x000", "start": 0, "na_check": False})
    return dataclasses.replace(sig, can_id=None, read=(node, index, sub))


def parse_profile(doc: dict, pid: str = "custom", path: str = "") -> Profile:
    if not isinstance(doc, dict) or "name" not in doc:
        raise ProfileError("profile must be a JSON object with a 'name'")
    sigs = []
    for i, s in enumerate(doc.get("signals", [])):
        try:
            sigs.append(parse_signal(s))
        except (KeyError, ValueError, TypeError) as e:
            raise ProfileError(f"signal #{i + 1} ({s.get('name', '?') if isinstance(s, dict) else '?'}): "
                               f"{e}") from None
    reads = []
    for i, r in enumerate(doc.get("reads", [])):
        try:
            reads.append(parse_read(r))
        except (KeyError, ValueError, TypeError) as e:
            raise ProfileError(f"read #{i + 1} ({r.get('name', '?') if isinstance(r, dict) else '?'}): {e}") from None
    det = doc.get("detect") or {}
    try:
        det_addr = frozenset(_int(a) for a in det.get("addresses", []))
        det_nodes = frozenset(_int(a) for a in det.get("nodes", []))
        det_min = int(det.get("min_match", min(2, len(det_addr) or len(det_nodes))))
    except (ValueError, TypeError) as e:
        raise ProfileError(f"bad detect section: {e}") from None
    exp = doc.get("expect")
    try:
        exp_addr = frozenset(_int(a) for a in exp.get("addresses", [])) if exp else det_addr
        exp_nodes = frozenset(_int(a) for a in exp.get("nodes", [])) if exp else det_nodes
    except (ValueError, TypeError, AttributeError) as e:
        raise ProfileError(f"bad expect section: {e}") from None
    extends = str(doc.get("extends") or "").strip()
    # A profile that extends another inherits its protocol unless it names one ("" until resolved).
    protocol = str(doc.get("protocol", "" if extends else J1939)).lower()
    if protocol and protocol not in PROTOCOLS:
        raise ProfileError(f"protocol must be one of {', '.join(PROTOCOLS)}, not {protocol!r}")
    watch_spns, watch_emcy = _watch(doc)
    return Profile(
        id=pid, name=str(doc["name"]), description=str(doc.get("description", "")), protocol=protocol,
        sources=_num_map(doc.get("sources"), "sources"), spns=_num_map(doc.get("spns"), "spns"),
        pgns=_num_map(doc.get("pgns"), "pgns"), signals=sigs,
        detect_addresses=det_addr, detect_min=det_min, path=path, extends=extends,
        nodes=_num_map(doc.get("nodes"), "nodes"), emcy=_num_map(doc.get("emcy"), "emcy"),
        devices=_num_map(doc.get("devices"), "devices"), detect_nodes=det_nodes,
        expect_addresses=exp_addr, expect_nodes=exp_nodes, watch_spns=watch_spns, watch_emcy=watch_emcy,
        by_auto=isinstance(doc.get("auto"), dict), reads=reads,
        software=tuple(str(v).strip() for v in ((doc.get("checked_on") or {}).get("software") or []) if str(v).strip()),
    )


def software_check(profile: "Profile | None", reported) -> tuple[str, str] | None:
    """A profile checked on certain software against what the machine's modules report
    (``reported``: their software version texts). None when the profile names none; else ("ok" or
    "other" or "unknown", the line to show). A match is a listed version inside a reported text,
    case and spacing aside (a J1939 software ID can carry several, "A / B")."""
    if profile is None or not profile.software:
        return None
    norm = lambda x: " ".join(str(x).split()).lower()   # noqa: E731
    said = sorted({" ".join(str(r).split()) for r in reported if str(r).strip()})
    listed = ", ".join(profile.software)
    if not said:
        return "unknown", (f"Profile '{profile.name}' was checked on software {listed}; this machine's "
                           "software wasn't read, so its values can't be matched to it")
    if any(norm(w) in norm(r) for w in profile.software for r in said):
        return "ok", f"Profile '{profile.name}' was checked on this software ({listed})"
    return "other", (f"Profile '{profile.name}' was checked on software {listed}; this machine reports "
                     f"{', '.join(said)}: check its values against the machine before trusting them")


def merged(base: "Profile", own: "Profile") -> "Profile":
    """``own`` laid over ``base`` (see ``extends``); keeps ``own``'s id, name, path and origin."""
    taken, asked = {s.location for s in own.signals}, {r.read for r in own.reads}
    return Profile(
        id=own.id, name=own.name, description=own.description or base.description,
        sources={**base.sources, **own.sources}, spns={**base.spns, **own.spns},
        pgns={**base.pgns, **own.pgns},
        signals=[s for s in base.signals if s.location not in taken] + list(own.signals),
        detect_addresses=own.detect_addresses or base.detect_addresses,
        detect_min=own.detect_min if (own.detect_addresses or own.detect_nodes) else base.detect_min,
        path=own.path, builtin=own.builtin, protocol=own.protocol or base.protocol, extends=own.extends,
        nodes={**base.nodes, **own.nodes}, emcy={**base.emcy, **own.emcy},
        devices={**base.devices, **own.devices}, detect_nodes=own.detect_nodes or base.detect_nodes,
        watch_spns={**base.watch_spns, **own.watch_spns}, watch_emcy={**base.watch_emcy, **own.watch_emcy},
        **({"expect_addresses": own.expect_addresses, "expect_nodes": own.expect_nodes}
           if own.expect_addresses or own.expect_nodes else
           {"expect_addresses": base.expect_addresses, "expect_nodes": base.expect_nodes}),
        by_auto=own.by_auto, reads=[r for r in base.reads if r.read not in asked] + list(own.reads),
        software=own.software or base.software,
    )


def _resolve(found: dict[str, "Profile"], errors: list[str]) -> dict[str, "Profile"]:
    """Apply every profile's ``extends`` (chains allowed). A missing base or a loop is reported
    and the profile loads on its own, so a deleted base never makes labels vanish."""
    out: dict[str, Profile] = {}

    def get(pid: str, chain: tuple = ()) -> Profile:
        if pid in out:
            return out[pid]
        p = found[pid]
        if p.extends:
            if p.extends in chain or p.extends == pid:
                errors.append(f"{os.path.basename(p.path)}: 'extends' loops back to {p.extends!r}")
            elif p.extends not in found:
                errors.append(f"{os.path.basename(p.path)}: extends {p.extends!r}, which isn't installed "
                              f"(loaded on its own)")
            else:
                p = merged(get(p.extends, chain + (pid,)), p)
        if not p.protocol:
            p.protocol = J1939
        out[pid] = p
        return p

    for pid in found:
        get(pid)
    return out


def load_profile(path: str) -> Profile:
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        raise ProfileError(f"{os.path.basename(path)}: {e}") from None
    pid = os.path.splitext(os.path.basename(path))[0]
    try:
        p = parse_profile(doc, pid, path)
    except ProfileError as e:
        raise ProfileError(f"{os.path.basename(path)}: {e}") from None
    p.builtin = os.path.dirname(os.path.abspath(path)) == os.path.abspath(BUILTIN_DIR)
    return p


def available_profiles() -> tuple[list[Profile], list[str]]:
    """All loadable profiles and any errors. Later folders win on the same id:
    built-in < plugin < user."""
    found: dict[str, Profile] = {}
    errors = []
    from .. import plugins  # plugins may ship their own (e.g. private) profiles
    for d in (BUILTIN_DIR, *plugins.extra_profile_dirs(), user_dir()):
        for path in sorted(glob.glob(os.path.join(d, "*.json"))):
            try:
                p = load_profile(path)
            except ProfileError as e:
                errors.append(str(e))
                continue
            found[p.id] = p
    found = _resolve(found, errors)
    return sorted(found.values(), key=lambda p: (p.id != "generic", p.name.lower())), errors


@dataclass(frozen=True)
class Match:
    profile: Profile
    matched: int            # detect addresses seen
    total: int              # detect addresses listed
    signals: int = 0        # profile signals whose PGN is on the bus from an accepted address

    @property
    def score(self) -> float:
        return self.matched / self.total if self.total else 0.0

    def describe(self) -> str:
        sig = f", {self.signals} of its signals on the bus" if self.signals else ""
        return f"{self.profile.name} ({self.matched} of {self.total} expected modules seen{sig})"


def signal_coverage(profile: Profile, present: dict) -> int:
    """How many of the profile's signals are on the bus: their PGN from an address they accept,
    or their 11-bit ID (``present`` as ``present_pgns`` builds it)."""
    n = 0
    for sig in profile.signals:
        if sig.can_id is not None:
            n += ("id", sig.can_id) in present
        else:
            n += any(sig.accepts(sa) for sa in present.get(sig.pgn, ()))
    return n


def matched_modules(profile: Profile, seen_addresses, seen_nodes=()) -> int:
    """How many of the profile's ``detect`` J1939 addresses and CANopen nodes are on the bus."""
    return len(profile.detect_addresses & set(seen_addresses)) + len(profile.detect_nodes & set(seen_nodes))


def detect(seen_addresses, candidates: list[Profile], present: dict | None = None, seen_nodes=()) -> list[Match]:
    """Profiles whose ``detect`` addresses (J1939) and nodes (CANopen) are on the bus, best first.

    A profile matches when at least ``min_match`` of them are seen. With ``present``
    (from ``present_pgns``), matches are ranked by how many of their signals are actually
    on the bus: real machines often have only some of a family's optional modules, and the
    decodable data tells families apart better than the module list does. Without it, ranking
    is by modules matched, then by the fraction matched.
    """
    out = []
    for p in candidates:
        total = len(p.detect_addresses) + len(p.detect_nodes)
        if not total:
            continue
        n = matched_modules(p, seen_addresses, seen_nodes)
        if n >= max(1, p.detect_min):
            out.append(Match(p, n, total, signal_coverage(p, present) if present else 0))
    out.sort(key=lambda m: (-m.signals, -m.matched, -m.score, m.profile.name.lower()))
    return out


def present_pgns(session) -> dict:
    """PGN -> source addresses from a Session's latest messages, plus ("id", can_id) -> {can_id}
    for the 11-bit IDs heard (for ``detect``)."""
    with session.lock:
        keys = list(session.latest)
        ids = list(session.latest_std)
    out: dict = {}
    for pgn, sa in keys:
        out.setdefault(pgn, set()).add(sa)
    for can_id in ids:
        out[("id", can_id)] = {can_id}
    return out


_active: Profile | None = None


def active() -> Profile | None:
    return _active


def _replace(table: dict, new: dict):
    for k in [k for k in table if k not in new]:
        del table[k]
    table.update(new)


def apply(profile: Profile | None, *, spn_csv: str | None = None):
    """Make ``profile`` the active one (None = no profile). A user SPN CSV is layered on top."""
    global _active
    _active = profile
    signals.set_profile_signals(profile.signals if profile else [])
    # Replace in place without emptying first: other threads may be looking names up meanwhile.
    _replace(addresses.SA_OVERRIDES, profile.sources if profile else {})
    _replace(constants.PGN_OVERRIDES, profile.pgns if profile else {})
    _replace(spn.SPN_OVERRIDES, profile.spns if profile else {})
    _replace(canopen.NODE_OVERRIDES, profile.nodes if profile else {})
    _replace(canopen_emcy.EMCY_OVERRIDES, profile.emcy if profile else {})
    canopen.READS[:] = profile.reads if profile else []
    from . import devices  # (late: devices reads the config folder)
    devices.assign_all(profile.devices if profile else {})
    spn.load_spn_csv(spn_csv if spn_csv is not None else config.spn_csv_path())


def protocol() -> str:
    """The active profile's protocol (J1939 with no profile)."""
    return _active.protocol if _active is not None else J1939


def speaks_j1939(proto: str | None = None) -> bool:
    """Whether the (active) protocol includes J1939: its codes, lamps, requests and screens."""
    return (proto or protocol()) in (J1939, J1939_CANOPEN)


def speaks_canopen(proto: str | None = None) -> bool:
    """Whether the (active) protocol includes CANopen: nodes, EMCY, SDO reads, NMT."""
    return (proto or protocol()) in (CANOPEN, J1939_CANOPEN)


GENERIC = {J1939: "generic", OBD2: "obd2", CANOPEN: "generic-canopen", J1939_CANOPEN: "generic-j1939-canopen"}


def find(pid: str) -> Profile | None:
    for p in available_profiles()[0]:
        if p.id == pid:
            return p
    return None


# --- which profiles the picker offers, in what order (Profiles > Manage profiles) ------------
# Kept in ~/.config/canopener/profile_list.json so every front-end shares it. Disabled profiles
# stay installed (a plugin's, say) but aren't offered or auto-detected.

def _list_path() -> str:
    return os.path.join(config.config_dir(), "profile_list.json")


def list_prefs() -> tuple[list[str], set[str]]:
    """(order, disabled) as saved: profile ids, missing file = defaults."""
    try:
        with open(_list_path(), encoding="utf-8") as f:
            doc = json.load(f)
        return [str(x) for x in doc.get("order", [])], {str(x) for x in doc.get("disabled", [])}
    except (OSError, ValueError, AttributeError):
        return [], set()


def save_list_prefs(order: list[str], disabled) -> None:
    config.ensure_dir(config.config_dir())
    with open(_list_path(), "w", encoding="utf-8") as f:
        json.dump({"order": list(order), "disabled": sorted(disabled)}, f, indent=2)


def arrange(found: list[Profile], include_disabled: bool = False) -> list[Profile]:
    """Profiles in the user's order (ones not ordered yet keep their default place, after), without
    the disabled ones unless asked."""
    order, disabled = list_prefs()
    rank = {pid: i for i, pid in enumerate(order)}
    out = sorted(found, key=lambda p: (rank.get(p.id, len(rank)), found.index(p)))
    return out if include_disabled else [p for p in out if p.id not in disabled]


def origin(p: Profile) -> str:
    """'built-in', 'plugin' or 'user', from where the file lives."""
    if p.builtin:
        return "built-in"
    from .. import plugins
    folder = os.path.dirname(os.path.abspath(p.path))
    if any(folder == os.path.abspath(d) for d in plugins.extra_profile_dirs()):
        return "plugin"
    return "user"
