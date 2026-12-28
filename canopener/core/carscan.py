"""The car scan: every module in a car, what each one is, and its trouble codes in plain words, the
way a good consumer scan tool's "full system scan" works, but showing every step.

``CarScan.run()`` (on a worker thread):

1. **OBD-II.** Asks the emissions modules the standard way (classic J1979, else OBD on UDS,
   J1979-2): which answer, their names, the VIN.
2. **VIN.** Decoded offline (``obd.vin``, NHTSA's maker list): year and make. The make picks the
   vehicle library entry (``core.vehicles``): where that maker's modules usually listen.
3. **Finding modules.** The emissions modules' own addresses and the library's addresses are
   asked "are you there" (UDS TesterPresent, a standard message that changes nothing). A
   ``full`` scan then asks every 11-bit address (0x700-0x7FF), the maker's other answer offsets,
   and every 29-bit normal-fixed address: up to a minute or two, shown as it goes.
4. **Each module:** its codes (UDS ReadDTCInformation, else KWP2000 ReadDiagnosticTroubleCodes-
   ByStatus; the OBD-II codes for an emissions module that answers nothing else), what it says
   it is (UDS identification identifiers, KWP2000 ReadEcuIdentification, the OBD-II ECU name),
   and from that, the library and its codes, what kind of module it is: sure only when the
   module said so, otherwise a guess marked as one, with the reason.

Every request is a read. Clearing codes (``clear``) is separate, only when the user asks, behind
the front-end's confirmation (``CLEAR_WARNING``). Nothing runs in listen-only.
"""

import os
import threading
import time
from dataclasses import dataclass, field

from .. import obd, uds
from ..obd import vin as vinlib
from ..uds import kwp
from ..uds.target import Target, fixed29, normal
from . import units, vehicles

ASK, FOUND, GUESS, NOTE, WARN, DONE = "ask", "found", "guess", "note", "warn", "done"

# What each kind of module is called on screen.
KINDS = {
    "engine": "Engine", "transmission": "Transmission", "abs": "ABS / stability control",
    "airbag": "Airbags (SRS)", "steering": "Power steering", "body": "Body control",
    "cluster": "Instrument cluster", "climate": "Climate control",
    "hybrid": "Hybrid / EV system", "gateway": "Gateway", "radar": "Radar (cruise / collision)",
    "camera": "Front camera",
    "cruise": "Cruise / driver support", "brakes": "Brake booster / parking brake", "shifter": "Gear shifter",
    "display": "Head-up display", "adas": "Driver assistance", "parking": "Parking assistance",
    "telematics": "Telematics", "tpms": "Tire pressure", "infotainment": "Radio / infotainment",
    "door": "Doors / seats",
    "lighting": "Lighting", "fuel": "Fuel system", "transfer": "Transfer case / 4WD", "emissions": "Emissions system",
    "glow": "Glow plugs",
}
# Words modules use for themselves (identification text) -> kind. Checked in this order; whole
# words only, upper case.
NAME_WORDS = [
    ("abs", ("ABS", "ESP", "ESC", "VSA", "VSC", "VDC", "EBCM", "EBTCM", "DSC", "BRAKE", "BRAKES", "STABILITY")),
    ("airbag", ("SRS", "AIRBAG", "ACM", "RCM", "ORC", "SDM", "OCS", "RESTRAINT", "RESTRAINTS", "SAS")),
    ("steering", ("EPS", "EPAS", "PSCM", "STEERING", "EHPS", "EMPS")),
    ("transmission", ("TCM", "TCU", "TRANS", "TRANSMISSION", "CVT", "GEARBOX", "EGS", "AT", "DCT")),
    ("hybrid", ("HPCM", "HCU", "HYBRID", "BECM", "BMS", "BATTERY", "VCU", "MCU", "INVERTER", "OBC", "CHARGER")),
    ("engine", ("ECM", "PCM", "ECU", "ENGINE", "DME", "DDE", "EMS", "MOTRONIC", "INJECTION")),
    ("body", ("BCM", "BODY", "SJB", "BCU", "GEM", "CEM", "TIPM", "ZEM", "IPDM")),
    ("cluster", ("IPC", "IPMA", "CLUSTER", "METER", "COMBINATION", "KOMBI", "DASH")),
    ("climate", ("HVAC", "CLIMATE", "ATC", "FATC", "AC", "A/C", "AIRCON")),
    ("tpms", ("TPMS", "TIRE", "TYRE")),
    ("infotainment", ("RADIO", "AUDIO", "INFOTAINMENT", "HU", "APIM", "SYNC", "NAV", "NAVI", "MMI", "HEADUNIT")),
    ("gateway", ("GATEWAY", "GWM", "CGW", "SGW", "GW", "SDGM")),
    ("parking", ("PARK", "PARKING", "PAM", "PDC", "SONAR")),
    ("camera", ("CAMERA", "IPMA", "CMR", "FCM")),
    ("radar", ("RADAR", "ACC", "CCM")),
    ("telematics", ("TCU", "TELEMATICS", "ONSTAR", "TCM-T", "OBU")),
    ("transfer", ("TCCM", "TRANSFER", "4WD", "AWD", "RDM")),
    ("glow", ("GPCM", "GLOW")),
    ("emissions", ("NOX", "DEF", "SCR", "DPF", "REDUCTANT")),
    ("door", ("DOOR", "SEAT", "DDM", "PDM", "MSM")),
    ("lighting", ("LIGHT", "LIGHTING", "HEADLAMP", "AFS", "LCM")),
]
# OBD-II Mode 09 ECU names (SAE J1979 lists these acronyms) -> kind.
OBD_NAMES = {"ECM": "engine", "PCM": "engine", "TCM": "transmission", "HPCM": "hybrid", "HCM": "hybrid",
             "BECM": "hybrid", "GPCM": "glow", "DCU": "emissions", "SCR": "emissions", "FICM": "fuel"}
# The standard OBD-II engine / transmission request IDs (ISO 15765-4): a guess, not a fact.
STANDARD_PLACES = {0x7E0: "engine", 0x7E1: "transmission"}
UDS_IDENT = (0xF197, 0xF18A, 0xF187, 0xF191, 0xF195, 0xF18C)
KWP_IDENT = (0x97, 0x8A, 0x87, 0x8C, 0x90, 0x91, 0x92, 0x9B)
SWEEP_11 = range(0x700, 0x800)
SWEEP_29 = range(0x00, 0x100)
# UDS status bits that make a code worth listing: failing now, pending, confirmed, failed since cleared.
LISTED = 0x01 | 0x04 | 0x08 | 0x20

CLEAR_WARNING = (
    "Clear the trouble codes in {what}?\n\n"
    "This erases the module's stored codes and the snapshots saved with them. A warning light "
    "goes out only if the fault is gone: a fault that's still there sets its code again, at once or "
    "on the next drive.\n\n"
    "Airbag (SRS) and some ABS modules keep a code until the repair is checked; a crash record "
    "can't be cleared this way.\n\n"
    "Do it with the engine off and the key on.")
CLEAR_ALL_WARNING = (
    "Clear the trouble codes in every module that was found?\n\n"
    "This also clears the emissions modules the OBD-II way (Mode 04): the freeze frame and test "
    "results go, every readiness monitor is reset, and the vehicle will fail an emissions "
    "inspection until it has been driven enough for them to run again.\n\n"
    "A fault that's still there sets its code again. Engine off, key on.")


def kind_name(kind: str) -> str:
    return KINDS.get(kind, "")


def kind_from_text(text: str) -> tuple[str, str]:
    """(kind, the word that said it) from a module's own text ('VSA', 'EPS ECU'), else ('', '')."""
    words = set("".join(ch if ch.isalnum() or ch in "/-" else " " for ch in (text or "").upper()).split())
    for kind, keys in NAME_WORDS:
        for k in keys:
            if k in words:
                return kind, k
    return "", ""


@dataclass
class Code:
    code: str                   # "C0035-13" (UDS), "P0420" (OBD-II / KWP2000)
    status: int = 0
    state: str = ""             # Active / Stored / Pending / History / Permanent / Intermittent
    words: list = field(default_factory=list)
    text: str = ""
    how: str = ""               # "UDS 19 02", "OBD-II Mode 03", "KWP2000 18"

    @property
    def base(self) -> str:
        return self.code.split("-")[0]

    def line(self) -> str:
        also = " (also permanent: it clears itself once fixed)" if "permanent" in self.words else ""
        return f"{self.code:<9} {self.state:<12} {self.text}{also}"


@dataclass
class Module:
    target: Target
    protocol: str = ""          # "uds", "kwp" or "obd" (answers OBD-II only)
    found_by: str = ""          # "OBD-II", "vehicle library", "sweep"
    kind: str = ""
    kind_sure: bool = False
    kind_why: str = ""
    name: str = ""              # what it calls itself, if it said
    identity: list = field(default_factory=list)      # (label, text)
    codes: list | None = None   # None: not read
    codes_error: str = ""
    obd_ecu: int | None = None  # its OBD-II answer ID, when it's an emissions module
    probe_reply: bytes = b""
    snapshots: dict = field(default_factory=dict)     # code -> snapshot lines, once read
    second_bus: bool = False    # it answers on the connector's second CAN bus (pins 3 and 11), not the first
    place: str = ""             # its address in words, where the CAN ID is only a stand-in (a non-CAN car)

    def title(self) -> str:
        """'ABS / stability control', 'ABS / stability control?' (a guess), else its address."""
        k = kind_name(self.kind)
        if k:
            return k + ("" if self.kind_sure else "?")
        return self.name or f"Module {self.target.label()}"

    def where(self) -> str:
        return self.place or self.target.label()

    def where_both(self) -> str:
        """Its address asked on and answered on ('7E0/7E8'), or its place on a non-CAN car."""
        return self.place or self.target.pair()

    def active_codes(self) -> list:
        return [c for c in self.codes or [] if c.state in ("Active", "Stored", "Pending", "Permanent", "Intermittent")]


@dataclass
class CarReport:
    started: float = 0.0
    finished: float = 0.0
    vin: str = ""
    vin_info: vinlib.Vin | None = None
    maker: str = ""                         # vehicle library entry used
    obd: str = ""                           # "classic (11-bit)", "OBD on UDS (29-bit)", "" = no answer
    modules: list = field(default_factory=list)
    steps: list = field(default_factory=list)
    full: bool = False
    stopped: bool = False
    asked: int = 0                          # addresses asked
    gaps: list = field(default_factory=list)    # what wasn't done, in words
    extended: str = ""                      # the OBDb signalset in use for extended live data ('' none)
    extended_why: str = ""

    def vehicle(self) -> str:
        if self.vin_info is not None and self.vin_info.summary():
            return self.vin_info.summary()
        return "Vehicle (VIN not read)"

    def code_count(self) -> int:
        return sum(len(m.active_codes()) for m in self.modules)

    def lines(self) -> list[str]:
        out = ["CANopener car scan (read-only): every module found, what it is, its trouble codes.",
               f"Started: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(self.started))}"
               + (f", took {self.finished - self.started:.0f} s" if self.finished else ""),
               f"Vehicle: {self.vehicle()}" + (f"  VIN {self.vin}" if self.vin else ""),
               f"OBD-II: {self.obd or 'no answer'}",
               f"Vehicle library: {self.maker or '(none for this make)'}",
               f"Scan: {'full (every address)' if self.full else 'quick (OBD-II and known addresses)'}, "
               f"{self.asked} addresses asked" + (", stopped early" if self.stopped else "")]
        if self.vin_info is not None:
            out += [f"  {n}" for n in self.vin_info.notes()]
        if self.extended or self.extended_why:
            out.append(f"Extended live data: {self.extended or 'none'} ({self.extended_why})")
        out += [f"Not done: {g}" for g in self.gaps]
        out += ["", f"== Modules ({len(self.modules)}), {self.code_count()} code(s) =="]
        for m in self.modules:
            out += ["", f"{m.title()}  [{m.where()}, {m.protocol.upper() or '?'}]"]
            if not m.kind_sure and m.kind_why:
                out.append(f"  why: {m.kind_why}")
            out += [f"  {label}: {text}" for label, text in m.identity]
            if m.codes is None:
                out.append(f"  codes: not read{' (' + m.codes_error + ')' if m.codes_error else ''}")
            elif not m.codes:
                out.append("  codes: none")
            else:
                for c in m.codes:
                    out.append(f"  {c.line()}")
                    out += [f"      {line}" for line in m.snapshots.get(c.code, [])]
        out += ["", "== Every step =="] + [s.line() for s in self.steps]
        return out


@dataclass
class Step:
    t: float
    kind: str
    text: str
    detail: str = ""

    def line(self) -> str:
        mark = {ASK: "->", FOUND: "OK", GUESS: "??", WARN: "!!", DONE: "=="}.get(self.kind, "  ")
        return f"{mark} {self.text}" + (f"  ({self.detail})" if self.detail else "")


class CarScan:
    """``run()`` blocks for the whole scan (seconds for a quick one on a CAN adapter, a minute or
    two for a full one through a Bluetooth adapter); ``stop()`` ends it early, keeping what was
    found. ``progress`` is (done, total) of the address sweep, for a bar."""

    def __init__(self, session, *, full: bool = False, obd_client=None, makers: list | None = None,
                 on_step=None, timeout: float | None = None, read_codes: bool = True,
                 extended_choice: str = "", obdb_dir: str | None = None, extended_unconfirmed: bool = False):
        self.session = session
        self.full = full
        self.obd_client = obd_client
        self.makers = makers
        self.on_step = on_step
        backend = getattr(session, "backend", None)
        self.slow = bool(getattr(backend, "answers_only", False))        # a Bluetooth OBD adapter
        self.backend = backend
        self.timeout = timeout if timeout is not None else (0.6 if self.slow else 0.12)
        self.read_codes = read_codes
        self.report = CarReport(full=full)
        self.progress = (0, 0)
        self.maker: vehicles.Maker | None = None
        self._stop = threading.Event()
        self.extended_choice = extended_choice    # an OBDb signalset the user picked ('' : by make)
        self.obdb_dir = obdb_dir
        self.extended_unconfirmed = extended_unconfirmed   # also OBDb's values still being checked (marked ?)
        self.obdb = None                    # core.obdb.Signalset in use
        self.obdb_commands: list = []       # its commands for this car's model year

    # --- bookkeeping ---
    def step(self, kind: str, text: str, detail: str = "") -> Step:
        s = Step(time.time(), kind, text, detail)
        self.report.steps.append(s)
        if self.on_step is not None:
            try:
                self.on_step(s)
            except Exception:
                pass
        return s

    def stop(self):
        self._stop.set()

    @property
    def stopping(self) -> bool:
        return self._stop.is_set()

    @property
    def old_line(self) -> str:
        """'K-line, ISO 9141-2' or 'SAE J1850 PWM' on a car from before CAN, '' on a CAN one. Only
        OBD-II works there: CANopener asks its UDS / KWP questions on CAN."""
        if not getattr(self.backend, "noncan", False):
            return ""
        name = self.backend.protocol_name.split(" (")[0]
        return name if "J1850" in name else f"K-line, {name}"

    # --- the run ---
    def run(self) -> CarReport:
        r = self.report
        r.started = time.time()
        try:
            if self.session is None or getattr(self.session, "listen_only", False):
                self.step(WARN, "Listen-only: a car scan has to ask the modules, so it can't run",
                          "turn listen-only off in the connection settings")
                r.gaps.append("nothing asked (listen-only)")
                return r
            self._obd()
            self._vin()
            if not self.stopping:
                self._find()
            for m in list(r.modules):
                if self.stopping:
                    break
                self._examine(m)
            r.modules.sort(key=self._order)
            if not self.stopping and (self.full or any(m.second_bus for m in r.modules)):
                self._remember_found()
            self.use_extended(self.extended_choice)
            if self.stopping:
                r.stopped = True
                r.gaps.append("stopped before the end: some modules or codes may be missing")
            n = r.code_count()
            self.step(DONE, f"{len(r.modules)} module(s), {n} code(s)" + (" (stopped early)" if r.stopped else ""))
        finally:
            r.finished = time.time()
        return r

    @staticmethod
    def _order(m: Module):
        rank = list(KINDS).index(m.kind) if m.kind in KINDS else len(KINDS)
        return (rank, not m.kind_sure, m.target.extended, m.target.request_id, m.target.address or 0)

    # 1. OBD-II
    def _obd(self):
        from .obd import ObdClient
        c = self.obd_client
        own = c is None
        if own:
            c = ObdClient(self.session)
            self.obd_client = c
        self.step(ASK, "Asking the emissions modules the OBD-II way", "standard request: supported live values")
        try:
            addr = c.addressing or c.detect_addressing()
        except OSError as e:
            self.step(WARN, "The OBD-II request couldn't be sent", str(e))
            addr = None
        if addr is None:
            self.step(WARN, "No module answered OBD-II", "key on? Plugged into the OBD port? The module search goes on")
            return
        style = "OBD on UDS, SAE J1979-2" if c.on_uds else "classic"
        how = self.old_line or addr.name
        self.report.obd = f"{style} ({how})"
        names = dict(c.ecu_names)
        ecus = sorted(c.known_ecus)
        self.step(FOUND, f"{len(ecus)} emissions module(s) answered OBD-II ({style}, {how})",
                  ", ".join(c.ecu_label(e) for e in ecus))
        for ecu in ecus:
            if addr.extended:
                t = fixed29(ecu & 0xFF)
            else:
                t = normal(addr.request_id(ecu))
            m = Module(t, "obd", "OBD-II", obd_ecu=ecu)
            if self.old_line:
                m.place = self.backend.module_label(ecu)
            nm = (names.get(ecu) or "").strip()
            if nm:
                m.name = nm
                m.identity.append(("OBD-II name", nm))
                kind = OBD_NAMES.get(nm.split("-")[0].upper())
                if kind:
                    m.kind, m.kind_sure, m.kind_why = kind, True, f"it calls itself {nm} (OBD-II)"
            self.report.modules.append(m)

    # 2. VIN
    def _vin(self):
        v = ""
        c = self.obd_client
        if c is not None and c.addressing is not None:
            self.step(ASK, "Reading the VIN", "OBD-II Mode 09")
            try:
                v = c.read_vin() or ""
            except OSError:
                v = ""
        if not v and not self.old_line:
            for m in self.report.modules[:2] or [Module(normal(0x7E0))]:
                try:
                    v = uds.did_text(self._client(m.target).read_data_by_identifier(0xF190))
                except (uds.UdsError, OSError):
                    continue
                if v:
                    break
        r = self.report
        if not v or len(vinlib.clean(v)) < 11:
            if self.old_line:
                self.step(WARN, "No VIN",
                          "many cars from before CAN don't report it; it's on the dash and the door frame")
                r.gaps.append("no VIN: many cars from before CAN don't report it")
            else:
                self.step(WARN, "No VIN",
                          "the make can't be known: only the standard addresses and a sweep find modules")
                r.gaps.append("no VIN: the vehicle library wasn't used")
        else:
            r.vin = vinlib.clean(v)
            r.vin_info = vinlib.decode(r.vin)
            self.step(FOUND, f"VIN {r.vin}: {r.vin_info.summary() or 'maker not in the list'}",
                      vinlib.SOURCE)
            for n in r.vin_info.notes():
                self.step(NOTE, n)
        make = r.vin_info.make if r.vin_info else ""
        self.maker = vehicles.for_make(make, self.makers) if make else None
        if self.maker is not None:
            r.maker = f"{self.maker.make} ({len(self.maker.hints)} known module addresses)"
            self.step(NOTE, f"Vehicle library: {self.maker.make}, {len(self.maker.hints)} module address(es) to try",
                      self.maker.source or "")
        elif make:
            self.step(NOTE, f"No vehicle library entry for {make}", "standard addresses and a sweep only")

    # 3. finding modules
    def _client(self, target: Target):
        from .uds import UdsClient
        return UdsClient(self.session, target=target, timeout=max(self.timeout, 0.25 if not self.slow else 0.6))

    def _plan(self) -> list[tuple[Target, str, "vehicles.Hint | None"]]:
        known = {(m.target.request_id, m.target.extended, m.target.address) for m in self.report.modules}
        plan: list = []
        seen = set(known)

        def add(t: Target, why: str, hint=None):
            key = (t.request_id, t.extended, t.address)
            if key in seen:
                return
            if t.address is not None and getattr(self.session.backend, "answers_only", False):
                return                      # extended addressing: not through a Bluetooth adapter
            seen.add(key)
            plan.append((t, why, hint))

        if self.maker is not None:
            for h in self.maker.hints:
                add(h.target, "vehicle library", h)
        for t in self._obdb_targets():
            add(t, "OBDb signalset")
        for t, title in self._remembered_targets():
            add(t, "found by an earlier full scan of this car" + (f" ({title})" if title else ""))
        for rid in STANDARD_PLACES:
            add(normal(rid), "standard address")
        if self.full:
            offsets = {8}
            if self.maker is not None:
                offsets |= {(h.target.response_id - h.target.request_id) for h in self.maker.hints
                            if not h.target.extended and h.target.address is None}
            for off in sorted(offsets, key=lambda o: (o != 8, o)):
                for rid in SWEEP_11:
                    if rid in (0x7DF,) or rid in range(0x7E8, 0x7F0) or not 0 <= rid + off <= 0x7FF:
                        continue
                    add(Target(rid, rid + off), "sweep")
            # GM-style modules below 0x700 answering 0x400 higher (opendbc's GM answer offset)
            if self.maker is not None and 0x400 in offsets:
                for rid in range(0x240, 0x280):
                    add(Target(rid, rid + 0x400), "sweep")
            for a in SWEEP_29:
                if a == 0xF1:
                    continue
                add(fixed29(a), "sweep")
        return plan

    def _obdb_targets(self) -> list:
        """The modules the OBDb signalset for this car reads (one address each, never the functional
        one): a quick scan asks them too, since the maker's own values come from them (a 2019 F-550's
        body module at 726 was only found by a full scan)."""
        from . import obdb
        r = self.report
        if self.extended_choice == "-" or r.vin_info is None:
            return []
        year = r.vin_info.year
        try:
            name, _why = obdb.pick(r.vin_info.make, obdb.installed(self.obdb_dir), self.extended_choice)
            if not name:
                return []
            commands = obdb.load(obdb.path_of(name, self.obdb_dir), year).pick_commands(year, True)
        except (OSError, ValueError):
            return []
        out = {}
        for c in commands:
            t = c.target
            functional = t.request_id == 0x7DF if not t.extended else (t.request_id & 0xFFFF0000) == 0x18DB0000
            if not functional:
                out.setdefault((t.request_id, t.extended, t.address), t)
        return list(out.values())

    def titles(self) -> dict[int, str]:
        """Answer ID -> what the module is, for this scan's modules, else as an earlier scan of the car left it."""
        from . import car_memory
        out = {m["response"]: m["title"] for m in (car_memory.modules(self.report.vin) if self.report.vin else [])
               if m["title"]}
        out.update({m.target.response_id: m.title() for m in self.report.modules
                    if m.target.address is None and not m.title().startswith("Module ")})
        return out

    def _remembered_targets(self) -> list:
        """The modules earlier full scans of this car (by VIN) found (``core.car_memory``)."""
        from . import car_memory
        vin = self.report.vin
        if not vin:
            return []
        return [(Target(m["request"], m["response"], m["extended"], m["address"]), m["title"])
                for m in car_memory.modules(vin)]

    def _remember_found(self):
        """Keep the modules only a full scan's sweep found, so a quick scan asks them next time, and those on
        the second bus, so their live values are asked there without a scan."""
        from . import car_memory
        r = self.report
        found = [{"request": m.target.request_id, "response": m.target.response_id, "extended": m.target.extended,
                  "address": m.target.address, "title": m.title(), "found": time.strftime("%Y-%m-%d"),
                  "second_bus": getattr(self.session.backend, "second_rate", 0) if m.second_bus else 0}
                 for m in r.modules if m.found_by == "sweep" or m.second_bus]
        if r.vin and found:
            try:
                if car_memory.remember_modules(r.vin, found):
                    why = ("for this car, with the bus they're on" if any(m["second_bus"] for m in found) else
                           "only a full scan found, for this car's quick scans")
                    self.step(NOTE, f"Kept {len(found)} module(s) {why}",
                              ", ".join(m["title"] or f"{m['request']:X}" for m in found))
            except OSError as e:
                self.step(WARN, "Couldn't keep the modules this scan found", str(e))

    def _find(self):
        r = self.report
        if self.old_line:
            self.step(NOTE, f"This car is from before CAN ({self.old_line}): only the emissions modules can be asked")
            r.gaps.append("ABS, airbags and the rest: this car is from before CAN, and those modules only "
                          "speak the maker's own protocol")
            return
        if r.vin:
            from . import car_memory
            car_memory.route(r.vin, self.session.backend)       # known to be on the second CAN bus
        plan = self._plan()
        if not plan:
            return
        self.step(ASK, f"Asking {len(plan)} address(es) 'are you there'",
                  "UDS TesterPresent: a standard message that changes nothing"
                  + ("; through an OBD adapter a full sweep takes a few minutes"
                     if self.full and self.slow else ""))
        replies = self._probe(plan)
        hits = 0
        for i, (t, why, hint) in enumerate(plan):
            reply = replies.get(i)
            if not reply:
                continue
            hits += 1
            m = Module(t, "", why, probe_reply=reply,
                       second_bus=t.request_id in getattr(self.session.backend, "second_ids", ()))
            if hint is not None:
                m.kind, m.kind_why = hint.kind, hint.why(self.maker.make if self.maker else "")
                m.protocol = hint.protocol
                if hint.name:
                    m.name = hint.name
            r.modules.append(m)
            self.step(FOUND, f"A module answers at {t.label()}", m.kind_why or why)
        hits += self._find_second_bus([p for i, p in enumerate(plan) if not replies.get(i)])
        if not self.full:
            r.gaps.append("quick scan: only the OBD-II modules and known addresses were asked (a full scan asks "
                          "every address)")
        self.step(NOTE, f"{hits} more module(s) found" if hits else "No other module answered at those addresses")

    def _find_second_bus(self, silent: list) -> int:
        """The addresses that stayed silent, asked again on the connector's second CAN bus (pins 3 and
        11) when there's traffic on it: listened for first, nothing sent to find out."""
        find = getattr(self.session.backend, "find_second_bus", None)
        silent = [p for p in silent if not p[0].extended and p[0].address is None]
        if find is None or not silent or self.stopping:
            return 0
        rate = find()
        if not rate:
            return 0
        backend = self.session.backend
        self.step(FOUND, f"A second CAN bus on the connector's pins 3 and 11 ({rate // 1000}k)",
                  "heard by listening, nothing sent")
        self.step(ASK, f"Asking the {len(silent)} silent address(es) there too", "UDS TesterPresent again")
        known, hits = set(backend.second_ids), 0
        ids = {t.request_id for t, _why, _hint in silent}
        backend.second_ids |= ids
        try:
            replies = self._probe(silent)
        finally:
            backend.second_ids -= ids - known
        for i, (t, why, hint) in enumerate(silent):
            if not replies.get(i):
                continue
            hits += 1
            backend.second_ids.add(t.request_id)
            m = Module(t, "", why, probe_reply=replies[i], second_bus=True)
            if hint is not None:
                m.kind, m.kind_why = hint.kind, hint.why(self.maker.make if self.maker else "")
                m.protocol, m.name = hint.protocol, hint.name or m.name
            self.report.modules.append(m)
            self.step(FOUND, f"A module answers at {t.label()} on the second bus", m.kind_why or why)
        return hits

    def _probe(self, plan) -> dict[int, bytes]:
        """Ask each planned address 'are you there'. A CAN adapter hears everything, so the probes
        go out in a quick burst; an OBD adapter filters to one answer ID, so one at a time."""
        from .uds import probe, probe_many
        targets = [t for t, _why, _hint in plan]
        r = self.report
        replies: dict[int, bytes] = {}
        if not hasattr(self.session.backend, "expect_response"):
            try:
                got = probe_many(self.session, targets, stop=lambda: self.stopping,
                                 progress=lambda i: setattr(self, "progress", (i + 1, len(targets))))
            except OSError as e:
                self.step(WARN, "Couldn't send the 'are you there' messages", str(e))
                return {}
            r.asked += len(targets)
            # two addresses answering on the same ID: ask those again one at a time
            keys: dict[tuple, list[int]] = {}
            for i in got:
                t = targets[i]
                keys.setdefault((t.response_id, t.extended, t.rx_address), []).append(i)
            for idx in keys.values():
                if len(idx) == 1:
                    replies[idx[0]] = got[idx[0]]
                    continue
                for i in idx:
                    if (reply := probe(self.session, targets[i], max(self.timeout, 0.2))):
                        replies[i] = reply
            return replies
        for i, t in enumerate(targets):
            if self.stopping:
                break
            self.progress = (i + 1, len(targets))
            try:
                reply = probe(self.session, t, self.timeout)
            except OSError as e:
                reply = b""
                if i == 0:
                    self.step(WARN, f"Couldn't ask {t.label()}", str(e))
            r.asked += 1
            if reply:
                replies[i] = reply
        return replies

    # 4. each module
    def _examine(self, m: Module):
        what = m.title() if m.name or m.kind else "the module"
        self.step(ASK, f"Reading {what} at {m.where()}")
        client = self._client(m.target)
        try:
            if self.read_codes:
                self._codes(m, client)
            self._identify(m, client)
        except OSError as e:
            m.codes_error = m.codes_error or str(e)
        finally:
            client.close()
        self._guess_kind(m)
        n = len(m.active_codes())
        self.step(FOUND if m.codes is not None else WARN,
                  f"{m.title()} ({m.where()}): " + (f"{n} code(s)" if m.codes is not None else
                                                    f"codes not read ({m.codes_error or 'no answer'})"),
                  m.kind_why if not m.kind_sure else "")

    def _codes(self, m: Module, client):
        codes: list[Code] = []
        errors = []
        if self.old_line:
            m.codes = self._obd_codes(m, codes)
            m.codes_error = "" if m.codes is not None else "no answer"
            return
        # UDS first, unless the library says the module speaks KWP2000
        order = ("kwp", "uds") if m.protocol == "kwp" else ("uds", "kwp")
        for proto in order:
            try:
                if proto == "uds":
                    got = client.read_dtcs(0xFF)
                    for code, status, _flags in got:
                        if status & LISTED:
                            codes.append(Code(code, status, uds.state(status) or "Stored", uds.status_words(status),
                                              self._text(code), "UDS 19 02"))
                else:
                    got = client.kwp_read_dtcs()
                    for code, status, words in got:
                        codes.append(Code(code, status, kwp.state(status), words, self._text(code), "KWP2000 18"))
                m.protocol = proto
                break
            except uds.UdsError as e:
                errors.append(f"{proto.upper()}: {e}")
                if "no answer" in str(e):
                    break
        if m.obd_ecu is not None and self.obd_client is not None:
            got = self._obd_codes(m, codes)
            if m.protocol not in ("uds", "kwp"):
                m.protocol = "obd"
                if got is None:             # neither way answered: "no codes" would be a false all-clear
                    m.codes, m.codes_error = None, "; ".join(errors) or "no answer"
                    return
            codes = codes if got is None else got
        if codes or m.protocol:
            m.codes = codes
        else:
            m.codes_error = "; ".join(errors) or "no answer"

    def _obd_codes(self, m: Module, codes: list) -> list | None:
        """The emissions module's OBD-II codes (stored, pending, permanent), beside its UDS ones.
        None: it didn't answer, which isn't the same as no codes."""
        try:
            per = self.obd_client.read_dtcs_by_ecu().get(m.obd_ecu)
        except OSError:
            return None
        if per is None:
            return None
        have = {c.base for c in codes}
        states = {"stored": "Stored", "pending": "Pending", "permanent": "Permanent"}
        for kind, label in states.items():
            for code in per.get(kind, []):
                old = next((c for c in codes if c.base == code), None) if kind == "permanent" else None
                if old is not None:             # the same fault, which a clear can't erase: one entry
                    old.words = [*old.words, "permanent"]
                elif code not in have:
                    codes.append(Code(code, 0, label, [], self._text(code), f"OBD-II {kind}"))
                    have.add(code)
        return codes

    def _text(self, code: str) -> str:
        base = code.split("-")[0]
        if self.maker is not None and base in self.maker.codes:
            text = self.maker.codes[base]
            ftb = code.split("-")[1] if "-" in code else ""
            kind = uds.failure_type(int(ftb, 16)) if ftb else ""
            return f"{text}: {kind}" if kind and kind != "no sub-type" else text
        return uds.describe_code(code) if "-" in code else obd.describe_dtc(code)

    def _identify(self, m: Module, client):
        if self.old_line:
            return
        if m.protocol == "kwp":
            for opt, text in client.kwp_identification(KWP_IDENT):
                m.identity.append((kwp.option_name(opt), text))
                if opt == 0x97 and text and not m.name:
                    m.name = text
        elif m.protocol in ("uds", "obd", ""):
            for did, name, text in client.read_identification(UDS_IDENT):
                m.identity.append((name, text))
                if did == 0xF197 and text and not m.name:
                    m.name = text
            if self.maker is not None and self.maker.part_did:
                self._part_number(m, client)

    def _part_number(self, m: Module, client):
        """The part number the maker's modules give, and what that says the module is."""
        try:
            number = uds.did_text(client.read_data_by_identifier(self.maker.part_did)).strip()
        except (uds.UdsError, OSError):
            return
        if not number:
            return
        m.identity.append((f"{self.maker.make} part number", number))
        part = self.maker.part(number)
        if part:
            m.name = part.get("name") or m.name
            m.kind, m.kind_sure = part.get("kind", ""), bool(part.get("kind"))
            m.kind_why = f"its part number, {number}"

    def _guess_kind(self, m: Module):
        if m.kind_sure or m.kind_why.startswith("its part number"):
            return
        for label, text in [("", m.name)] + list(m.identity):
            kind, word = kind_from_text(text)
            if kind:
                m.kind, m.kind_why = kind, f"it calls itself '{text}' ('{word}')"
                m.kind_sure = bool(text) and (label == "" or label.startswith("System name"))
                return
        if m.kind:
            return                                  # the library's guess stands
        if m.target.address is None and not m.target.extended and m.target.request_id in STANDARD_PLACES:
            m.kind = STANDARD_PLACES[m.target.request_id]
            m.kind_why = f"the standard OBD-II {m.kind} address" + \
                ("" if m.place else f" ({m.target.request_id:03X})")
            return
        letters = {c.code[0] for c in m.codes or []}
        if letters == {"C"}:
            m.kind, m.kind_why = "abs", "its codes are all chassis (C) codes"
        elif letters == {"B"}:
            m.kind, m.kind_why = "body", "its codes are all body (B) codes"

    def use_extended(self, choice: str = "", unconfirmed: bool | None = None) -> str:
        """Pick the OBDb signalset for extended live data (``core.obdb``): the user's ``choice``,
        else the one installed for this make; ``unconfirmed``: also the values OBDb is still
        checking for this year, marked as such. Says what it picked and why, as a step."""
        if unconfirmed is not None:
            self.extended_unconfirmed = unconfirmed
        from . import obdb
        r = self.report
        make = r.vin_info.make if r.vin_info is not None else ""
        names = obdb.installed(self.obdb_dir)
        if choice == "-":
            name, why = "", "turned off by you"
        else:
            name, why = obdb.pick(make, names, choice)
        self.obdb, self.obdb_commands = None, []
        if name:
            try:
                year = r.vin_info.year if r.vin_info is not None else None
                self.obdb = obdb.load(obdb.path_of(name, self.obdb_dir), year)
                self.obdb_commands = self.obdb.pick_commands(year, self.extended_unconfirmed)
                sigs = [s for c in self.obdb_commands for s in c.signals if not s.hidden]
                sigs += self.obdb.synthetics_for(self.obdb_commands)
                unsure = sum(1 for s in sigs if s.unconfirmed)
                why += f"; {len(sigs) - unsure} values confirmed" + (f" for {year}" if year else "") + \
                    (" (by OBDb's tests or our own captures)" if self.obdb.ours else "") + \
                    f" ({os.path.basename(self.obdb.path)})"
                if unsure:
                    why += f", and {unsure} it's still checking, marked ?"
                else:
                    left = self.obdb.count(year, debug=True) - self.obdb.count(year)
                    if left:
                        why += f"; {left} more it's still checking" + (" for this year" if year else "") + \
                            " left out (they can be shown, marked ?)"
                if self.obdb.skipped:
                    why += f"; {len(self.obdb.skipped)} not asked ({self.obdb.skipped[0][1]}" + \
                        (", ..." if len(self.obdb.skipped) > 1 else "") + ")"
            except (OSError, ValueError) as e:
                name, why = "", f"{name} couldn't be read: {e}"
        r.extended, r.extended_why = name, why
        if name or names:
            self.step(NOTE, f"Extended live data: {name or 'none'}", f"{why}; {obdb.CREDIT}" if name else why)
        if name and self.obdb.ours:
            kinds = {}
            for _what, how in self.obdb.ours:
                k = how.split(" for ")[0].split(" on ")[0].split(":")[0]
                kinds[k] = kinds.get(k, 0) + 1
            self.step(NOTE, "Our own corrections to it: " + ", ".join(f"{n} {k}" for k, n in kinds.items()),
                      "; ".join(f"{what}: {how}" for what, how in self.obdb.ours))
        return name

    def obdb_decoder(self):
        """A passive decoder for the extended live data in use (values and synthetics), or None."""
        from . import obdb
        if not self.obdb_commands:
            return None
        return obdb.Decoder(self.obdb_commands, self.obdb.synthetics_for(self.obdb_commands) if self.obdb else [])

    # --- actions on a finished scan ---
    def read_snapshot(self, m: Module, code: str, system: str = units.METRIC) -> dict:
        """A code's snapshot records (UDS 19 04), with the values decoded where the identifier is
        known (the OBD-II PIDs as 0xF4xx, the vehicle library's ``dids``). From a module that only
        speaks OBD-II: its freeze frame (Mode 02)."""
        if m.protocol == "obd":
            from .obd import freeze_frame_lines
            lines = freeze_frame_lines(self.obd_client.read_freeze_frame().get(m.obd_ecu), code, system)
            m.snapshots[code] = lines
            return {"lines": lines}
        lengths = {did: int(v.get("len", 0)) for did, v in (self.maker.dids if self.maker else {}).items()
                   if v.get("len")}
        client = self._client(m.target)
        try:
            snap = client.read_snapshot(code, lengths)
        finally:
            client.close()
        snap["lines"] = uds.snapshot_lines(snap, self.maker.dids if self.maker else None)
        m.snapshots[code] = snap["lines"]
        return snap

    def clear(self, m: Module) -> tuple[bool, str]:
        """Clear one module's codes (UDS 14 FFFFFF / KWP2000 14 FF00 / OBD-II Mode 04 for an
        emissions module that only speaks OBD-II). Call only after the user confirmed
        (``CLEAR_WARNING``)."""
        if m.protocol == "obd":
            res = self.obd_client.clear_dtcs()
            ok, msg = res.get(m.obd_ecu, (False, "no answer"))
            return ok, msg
        client = self._client(m.target)
        try:
            if m.protocol == "kwp":
                client.kwp_clear_dtcs()
            else:
                client.clear_dtcs()
            return True, "cleared"
        except uds.UdsError as e:
            return False, str(e)
        finally:
            client.close()

    def reread(self, m: Module):
        """Read one module's codes again (after a clear)."""
        client = self._client(m.target)
        try:
            m.codes, m.codes_error = None, ""
            self._codes(m, client)
        finally:
            client.close()

    def clear_all(self) -> dict:
        """Every module found, then OBD-II Mode 04. Returns {module label: (ok, message)}."""
        out = {}
        for m in self.report.modules:
            if m.protocol in ("uds", "kwp"):
                out[m.where()] = self.clear(m)
        if self.obd_client is not None and self.obd_client.addressing is not None:
            for ecu, res in self.obd_client.clear_dtcs().items():
                out[f"OBD-II {self.obd_client.ecu_label(ecu)}"] = res
        for m in self.report.modules:
            self.reread(m)
        return out


def save_report(report: CarReport, folder: str | None = None) -> str:
    """Write the scan next to the captures (``car/YYYYmmdd_HHMMSS.txt``). Returns the path."""
    from . import config
    folder = folder or os.path.join(config.data_dir(), "car")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, time.strftime("%Y%m%d_%H%M%S", time.localtime(report.started or time.time())) + ".txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(report.lines()) + "\n")
    return path
