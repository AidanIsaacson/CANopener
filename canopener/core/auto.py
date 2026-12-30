"""Auto: work out the machine on the bus by itself, and show every step of it.

The headline of the Connect page. Auto-Connect has already found the bitrate by listening
(listen-only) and connected; ``AutoScan`` takes it from there, on the open ``Session``:

1. **Listen** a few seconds: who talks, how often, which protocol (J1939, CANopen, both, or 11-bit
   traffic of a machine's own).
2. **CANopen:** the nodes that confirm themselves (heartbeats), then, when the bus is CANopen and
   we may transmit, every node number asked once (standard SDO read of 0x1000), which finds the
   quiet ones. Each node is asked its identity (0x1000, 0x1008-0x100A, 0x1018, 0x1001, 0x1017),
   matched against the device library (``core.devices``), and asked for its PDO configuration,
   what it sends (0x1800 / 0x1A00) and what it receives (0x1400 / 0x1600), and its error
   history (0x1003). The PDO maps say exactly which bytes of which ID are which object, who
   sends each ID and who consumes it.
3. **J1939:** the modules heard, the standard requests for Address Claim, Component ID and
   Software ID, and their active codes (DM1).
4. **What's left:** 11-bit IDs nobody's PDO map accounts for get a best guess (the predefined
   CANopen meaning of the ID), marked as a guess.

Everything it does is a ``Step`` (``on_step`` gets each as it happens) and the result is a
``Machine``: the modules, who sends what, the values the PDO maps describe (as profile signal
entries, ``profile_doc``), and a plain-text report (``report_lines``) to keep with the job.

Reads only: SDO uploads and J1939 Requests, the same reads the Codes screen sends. Nothing is
written, no node is started or stopped, and in listen-only nothing is sent at all (Auto says
what it couldn't ask). CANopen questions are only put to a bus that has shown it's CANopen
(a node's heartbeat): plenty of machines use 11-bit IDs of their own that happen to fall in
CANopen's ranges, and an SDO request is a frame they never expected.

No Qt, no Pygame.
"""

import os
import re
import threading
import time
from dataclasses import dataclass, field

from .. import canopen as co
from ..canopen import cob, emcy, objects, pdo
from ..j1939.addresses import sa_name
from ..j1939.constants import (
    DM19,
    INFO_PGNS,
    PGN_ADDRESS_CLAIM,
    PGN_COMPONENT_ID,
    PGN_ECU_ID,
    PGN_ENGINE_HOURS,
    PGN_PROPA,
    PGN_SOFTWARE_ID,
    PGN_VIN,
)
from ..j1939.dtc import decode_dm19
from ..j1939.info import decode_ascii_fields
from ..j1939.info import describe as info_describe
from . import autoconnect, classify, devices, learn, observed, profiles, roles
from .canopen import CanopenClient, SdoAbort, SdoError, jam, node_concern, node_src, source_name
from .identity import traffic as identity_traffic
from .live import UNNAMED

ASK_ANYWAY_WARNING = ("Nothing on this bus sends a CANopen heartbeat, so Auto didn't ask it anything: its IDs "
                      "only look like CANopen, and a machine that isn't CANopen never expects the question.\n\n"
                      "This asks just the node numbers its IDs point to what they are (standard CANopen reads, "
                      "nothing is changed). On a CANopen machine whose nodes don't send heartbeats, that "
                      "identifies them. Key on, machine parked.")

# step kinds
LISTEN, ASK, FOUND, GUESS, NOTE, WARN, DONE = "listen", "ask", "found", "guess", "note", "warn", "done"

LISTEN_SECS = 3.0           # traffic to hear before deciding anything
SDO_TIMEOUT = 0.4           # per read: a node that's there answers in milliseconds
SWEEP_LISTEN = 0.8          # after asking every node number
J1939_LISTEN = 1.5          # after the J1939 requests (BAM answers take a moment)
PDO_LIMIT = 8
ROUNDS, ROUND_GAP = 3, 0.5  # measurements are asked for this often, this far apart, to compare with the broadcasts
NOT_ASKED = "11-bit traffic with no CANopen heartbeat: its senders weren't asked"
_NUMBER_ONLY = re.compile(r"(^|: )[0-9A-F]{4}:[0-9A-F]{2}$")     # "Node 01: 2001:01": mapped, not named
OBJECT_NUMBER = observed.OBJECT_NUMBER      # a value nothing names: "Node 20: 21FB:00"
NO_ANSWER = "didn't answer SDO reads"
NO_NAME = {"", "NA", "N/A", "-", "?", "NONE"}     # device names that say nothing (Zapi nodes answer "NA")


@dataclass
class Step:
    t: float
    kind: str
    text: str
    detail: str = ""

    def line(self) -> str:
        mark = {ASK: "->", FOUND: "OK", GUESS: "??", WARN: "!!", DONE: "=="}.get(self.kind, "  ")
        return f"{mark} {self.text}" + (f"  ({self.detail})" if self.detail else "")


@dataclass
class Module:
    kind: str                   # "canopen" / "j1939"
    address: int                # node ID or source address
    name: str = ""              # best plain name ("Curtis AC F4-A motor controller", "Engine #1")
    how: str = ""               # how we know it's there ("heartbeat", "answered when asked", ...)
    state: str = ""             # CANopen NMT state
    identity: list = field(default_factory=list)     # (label, text)
    vendor: int | None = None
    product: int | None = None
    device_name: str = ""
    hardware: str = ""          # 0x1009, upper case
    software: str = ""          # 0x100A
    device: devices.Device | None = None
    matched_by: str = ""
    answered: bool = False      # answered our questions (SDO / J1939 request)
    tpdos: list = field(default_factory=list)       # pdo.Pdo
    rpdos: list = field(default_factory=list)
    history: list = field(default_factory=list)     # error history, text, newest first
    codes: int = 0              # active codes (J1939 DM1 / CANopen active EMCY)
    notes: list = field(default_factory=list)
    values: list = field(default_factory=list)      # measurements it gave when asked, as text
    device_type: int | None = None
    what: classify.Kind | None = None   # what kind of module, when the library doesn't say (a guess)
    role: roles.Role = field(default_factory=roles.Role)    # the job it does (traction, hydraulics ...), and why
    ids: list = field(default_factory=list)     # "traffic" modules: the 11-bit IDs that make it up

    @property
    def key(self) -> str:
        if self.kind == "traffic":
            return "IDs " + " ".join(f"{i:03X}" for i in self.ids[:6]) + (" ..." if len(self.ids) > 6 else "")
        return f"Node {self.address:02X}" if self.kind == "canopen" else f"Address {self.address:02X}"

    @property
    def title(self) -> str:
        return f"{self.key} · {self.name}" if self.name else self.key

    @property
    def identified(self) -> bool:
        if self.kind == "j1939":
            return any(k in ("Make", "Model", "Part number") for k, _ in self.identity)
        if self.device is not None:
            return not self.device.fallback         # the maker's general entry names the maker, not the module
        return bool(self.name) and (bool(self.device_name) or self.vendor is not None)

    @property
    def attention(self) -> list[str]:
        """What's wrong with it, for the overview: errors it reports now, a missing half."""
        out = [f"{self.codes} active code(s)"] if self.codes else []
        return out + [n for n in self.notes if "wasn't on the bus" in n or n == NO_ANSWER]


@dataclass
class IdInfo:
    """One 11-bit ID: who sends it, who listens to it, and how sure that is."""
    can_id: int
    rate: float = 0.0           # frames a second, as heard
    sender: str = ""            # "Node 26" / "" (unknown)
    receivers: list = field(default_factory=list)
    what: str = ""              # "TPDO1 of node 26", "heartbeat", ...
    sure: bool = False          # from a PDO map or the protocol itself; False = a best guess


@dataclass
class Machine:
    bitrate: int = 0
    listen_only: bool = False
    protocol: str | None = None
    protocol_text: str = ""
    modules: list = field(default_factory=list)
    ids: dict = field(default_factory=dict)          # can_id -> IdInfo
    signals: list = field(default_factory=list)      # profile signal entries from the PDO maps
    reads: list = field(default_factory=list)        # profile "reads": values the modules give when asked
    steps: list = field(default_factory=list)
    started: float = 0.0
    finished: float = 0.0
    stopped: bool = False
    gaps: list = field(default_factory=list)         # what it couldn't find out, in words
    cautions: list = field(default_factory=list)     # found, but to keep in mind (profile checked on other
    #                                                  software, a node not operational or restarting)
    vin: str = ""

    def module(self, kind: str, address: int) -> Module | None:
        return next((m for m in self.modules if m.kind == kind and m.address == address), None)

    @property
    def not_asked(self) -> bool:
        """It held back on 11-bit traffic with no heartbeat (a front-end can offer to ask anyway)."""
        return NOT_ASKED in self.gaps

    @property
    def complete(self) -> bool:
        return not self.gaps and not self.stopped

    def short(self) -> str:
        """What Auto added, for one line beside the machine's name: identified, values, gaps."""
        bits = []
        if self.modules:
            known = sum(m.identified for m in self.modules)
            bits.append(f"{known}/{len(self.modules)} identified")
        mapped, guessed = self.value_counts()
        if mapped:
            named = self.named_count()
            bits.append(f"{mapped} values mapped" + ("" if named == mapped else ", none named" if not named
                                                      else f", {named} named"))
        if guessed:
            bits.append(f"{guessed} guessed")
        if self.reads:
            bits.append(f"{len(self.reads)} on request")
        sw = [c for c in self.cautions if "was checked on software" in c]
        if sw:
            bits.append("profile checked on other software (Details)")
        if len(self.cautions) > len(sw):        # a node not operational, or restarting
            n = len(self.cautions) - len(sw)
            bits.append(f"{n} node{'s' * (n != 1)} to look at (Details)")
        if self.complete:
            bits.append("complete")
        elif self.gaps == [NOT_ASKED]:          # held back on purpose: say so, Ask anyway is beside it
            bits.append("nodes not asked (no heartbeat)")
        else:
            bits.append(f"{len(self.gaps)} thing{'s' * (len(self.gaps) != 1)} not found out (Details)")
        return " · ".join(bits)

    def summary(self) -> str:
        bits = [self.protocol_text or "Nothing recognised"]
        if self.modules:
            known = sum(m.identified for m in self.modules)
            bits.append(f"{len(self.modules)} module{'s' * (len(self.modules) != 1)}"
                        + (f", {known} identified" if known else ""))
        mapped, guessed = self.value_counts()
        if mapped:
            bits.append(f"{mapped} value{'s' * (mapped != 1)} mapped")
        if guessed:
            bits.append(f"{guessed} guessed from the traffic")
        if self.reads:
            bits.append(f"{len(self.reads)} on request")
        return " · ".join(bits)

    def named_count(self) -> int:
        """Values with a name (the device library's, CiA 301's), not just an object number."""
        return sum(1 for s in self.signals if not _NUMBER_ONLY.search(s.get("name", "")))

    def value_counts(self) -> tuple[int, int]:
        """(values the nodes' maps or the device library lay out, values guessed from the traffic)."""
        guessed = sum(1 for s in self.signals if s.get("name", "").endswith("?") and s.get("guess"))
        return len(self.signals) - guessed, guessed

    def overview(self) -> list[str]:
        """A line per module, any with trouble first, then by job (traction, hydraulics ...): its job
        and name, what's wrong with it and the latest alarm in its own log."""
        out, jobs = [], list(roles.NAMES)
        for m in sorted(self.modules, key=lambda m: (not m.attention, jobs.index(m.role.role) if m.role.role in jobs
                                                       else len(jobs) + (not m.identified))):
            bits = [m.title if m.name else f"{m.key}: not identified"]
            bits += m.attention
            if m.history:
                log = "the machine's log, latest: " if m.device is not None and m.device.history == "machine" \
                    else "latest in its log: "
                bits.append(log + m.history[0].split(";")[0])
            out.append(" · ".join(bits))
        return out

    def roles_meta(self) -> list[dict]:
        """Which CANopen controller does which job, for a capture's ``meta["roles"]``: [{"src":
        node_src(node), "role": "traction", "sure": True, "why": ...}] (``capture_states``)."""
        return [{"src": node_src(m.address), "role": m.role.role, "sure": m.role.sure, "why": m.role.why}
                for m in self.modules if m.kind == "canopen" and m.role.role]

    def report_lines(self) -> list[str]:
        """Everything, in plain text: what's on the bus, then every step taken."""
        when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.started or time.time()))
        out = [f"CANopener Auto, {when}", "", self.summary()]
        out += [f"!! {c}" for c in self.cautions]
        if self.bitrate:
            out.append(f"Bitrate: {self.bitrate // 1000}k" + (" (listen-only)" if self.listen_only else ""))
        if self.vin:
            out.append(f"VIN / serial: {self.vin}")
        if self.modules:
            out += ["", "What's on this machine"] + [f"  {x}" for x in self.overview()]
        for m in self.modules:
            out += ["", m.title, f"  how: {m.how}"]
            if m.role.role:
                out.append(f"  job: {m.role.text} ({m.role.why})")
            if m.state:
                out.append(f"  state: {m.state}")
            if m.what is not None and m.device is None:
                out.append(f"  kind: {m.what.text} ({m.what.why})")
            if m.device is not None:
                lib = os.path.basename(m.device.file)
                out.append(f"  device: {m.device.name} (matched by {m.matched_by}; library {lib})")
            for label, text in m.identity:
                out.append(f"  {label}: {text}")
            for v in m.values:
                out.append(f"  when asked: {v}")
            for p in m.tpdos + m.rpdos:
                inside = ", ".join(_mapped_text(m, x) for x in p.mapped) or "nothing mapped"
                out.append(f"  {p.label} on {_cob_text(p)}: {inside}")
            for h in m.history:
                out.append(f"  stored error: {h}")
            for n in m.notes:
                out.append(f"  note: {n}")
        if self.ids:
            out += ["", "11-bit IDs"]
            for i in sorted(self.ids.values(), key=lambda x: x.can_id):
                who = i.sender or "unknown sender"
                out.append(f"  {i.can_id:03X} {i.rate:6.1f}/s  {i.what or '?'}  from {who}"
                           + (f" to {', '.join(i.receivers)}" if i.receivers else "")
                           + ("" if i.sure else "  (best guess)"))
        if self.gaps:
            out += ["", "Not found out"] + [f"  {g}" for g in self.gaps]
        out += ["", "Steps"] + [f"  {time.strftime('%H:%M:%S', time.localtime(s.t))} {s.line()}" for s in self.steps]
        return out

    def profile_doc(self, name: str = "") -> dict | None:
        """A profile document for what the PDO maps describe (``core.profiles`` format), or None
        when there's nothing to decode. Node names go in ``"nodes"``."""
        if not self.signals and not self.reads:
            return None
        proto = self.protocol if self.protocol in (profiles.CANOPEN, profiles.J1939_CANOPEN) else profiles.CANOPEN
        nodes = {f"0x{m.address:02X}": m.name for m in self.modules if m.kind == "canopen" and m.name}
        made = time.strftime("%Y-%m-%d %H:%M", time.localtime(self.started or time.time()))
        return {
            "name": name or f"Auto: {self.protocol_text} ({made})",
            "extends": profiles.GENERIC[proto],
            "protocol": proto,
            "description": f"Built by Auto on {made} from what the nodes reported about themselves: "
                           "identity and PDO mapping read over SDO, names from the device library "
                           "(core.devices) where it knows the device. Names ending in '?' are unconfirmed.",
            "nodes": nodes,
            "devices": {f"0x{m.address:02X}": m.device.id for m in self.modules
                        if m.kind == "canopen" and m.device is not None},
            "signals": list(self.signals),
            "reads": list(self.reads),
            "auto": {"modules": [m.title for m in self.modules]},
        }


def _cob_text(p: pdo.Pdo) -> str:
    if p.can_id is not None:
        return f"ID {p.can_id:03X}"
    return "off" if not p.enabled else f"ID {p.cob_id & 0x1FFFFFFF:X}"


def _object_name(m: Module, x: pdo.Mapped) -> tuple[str, dict]:
    """A mapped object's name and what's known about it: the device library, then the standard
    communication objects, then just its number."""
    info = m.device.object(x.index, x.sub) if m.device is not None else None
    if info and info.get("name"):
        return str(info["name"]), info
    if x.index < 0x2000:                # a communication object: CiA 301 names it
        return objects.name(x.index, x.sub), {}
    return f"{x.index:04X}:{x.sub:02X}", {}


def _mapped_text(m: Module, x: pdo.Mapped) -> str:
    if x.is_padding:
        return f"{x.bits} bits padding"
    return f"{_object_name(m, x)[0]} ({x.bits} bits)"


class AutoScan:
    """Run ``run()`` on a worker thread: it blocks for as long as the questions take (seconds on a
    small machine, up to a minute on a big one). ``stop()`` ends it early; what was found so far
    is kept, and the gap is said."""

    def __init__(self, session, *, bitrate: int = 0, library: devices.Library | None = None,
                 on_step=None, listen: float = LISTEN_SECS, sdo_timeout: float = SDO_TIMEOUT,
                 sweep: bool = True, ask_anyway: bool = False, sleep=time.sleep):
        self.session = session
        self.library = library if library is not None else devices.library(reload=True)
        self.on_step = on_step
        self.listen = listen
        self.answers: list = []         # learn.Answer: what the controllers gave when asked for a measurement
        self._asks: dict = {}           # (node, (index, sub)) -> (module, what the library says of it, its size)
        self.sdo_timeout = sdo_timeout
        self.sweep = sweep
        self.ask_anyway = ask_anyway        # ask the node numbers its 11-bit IDs imply, heartbeat or not (after a yes)
        self.sleep = sleep
        self.machine = Machine(bitrate=bitrate, listen_only=bool(session.listen_only))
        self._stop = threading.Event()

    # --- bookkeeping ---------------------------------------------------------------------------
    def step(self, kind: str, text: str, detail: str = "") -> Step:
        s = Step(time.time(), kind, text, detail)
        self.machine.steps.append(s)
        if self.on_step is not None:
            try:
                self.on_step(s)
            except Exception:           # a screen's trouble never stops the scan
                pass
        return s

    def stop(self):
        self._stop.set()

    @property
    def stopping(self) -> bool:
        return self._stop.is_set()

    def _wait(self, secs: float):
        end = time.time() + secs
        while not self.stopping and time.time() < end:
            self.sleep(min(0.05, max(0.0, end - time.time())))

    # --- the run -------------------------------------------------------------------------------
    def run(self) -> Machine:
        m = self.machine
        m.started = time.time()
        try:
            self._listen()
            if not self.stopping:
                self._canopen()
            if not self.stopping:
                self._j1939()
            if not self.stopping:
                self._ids()
                self._traffic_kinds()
                self._signals()
                self._software()
        except Exception as e:          # never leave the screen hanging: say what broke
            self.step(WARN, "Auto stopped on an error", f"{type(e).__name__}: {e}")
            m.gaps.append(f"stopped early on an error ({e})")
        if self.stopping:
            m.stopped = True
            self.step(WARN, "Stopped before it finished", "what was found so far is kept")
        if m.protocol == profiles.CANOPEN and any(x.kind == "canopen" for x in m.modules):
            m.protocol_text = "CANopen machine"     # "(1 node)" was only who had spoken up before we asked
        m.finished = time.time()
        self.step(DONE, m.summary(), "complete" if m.complete else f"{len(m.gaps)} thing(s) not found out")
        return m

    def _software(self):
        """The profile in use was checked on certain software: does this machine run it? (CANopen
        0x100A, J1939 software IDs and DM19 calibration IDs all count.)"""
        got = software_of(self.machine, profiles.active())
        if got is not None:
            how, text = got
            self.step(FOUND if how == "ok" else WARN if how == "other" else GUESS, text)
            if how == "other":
                self.machine.cautions.append(text)

    def _listen(self):
        s, m = self.session, self.machine
        heard = time.time() - s.started_at
        if heard < self.listen:
            self.step(LISTEN, f"Listening for {self.listen - heard:.0f} s", "nothing is sent while it listens")
            self._wait(self.listen - heard)
        ident = autoconnect.identify(s)
        m.protocol, m.protocol_text = ident.protocol, ident.text or "Nothing heard"
        with s.lock:
            std, ext = len(s.latest_std), len({k for k in s.latest})
        self.step(FOUND if ident.protocol else (GUESS if ident.std_only else WARN),
                  f"Heard: {m.protocol_text}",
                  f"{s.rx_count:,} frames, {std} 11-bit ID(s), {ext} J1939 message(s)")
        if s.rx_count == 0:
            m.gaps.append("nothing was heard on the bus")
        errs = s.health.rx_errors
        if errs and errs >= max(10, s.rx_count // 20):
            self.step(WARN, f"{errs:,} error frames heard on the bus",
                      "a module may be holding the bus or sending garbage (a failing tracker or telematics box has "
                      "done this), or the wiring / termination is off; Bus health on the Bus page shows when")
            m.gaps.append(f"the bus is unhealthy ({errs:,} error frames)")

    # --- CANopen -------------------------------------------------------------------------------
    def _canopen(self):
        s, m = self.session, self.machine
        heard = {n.node: n for n in s.canopen_nodes()}
        proof = s.canopen.proof
        if proof and not any(n.heartbeat.count or n.state is not None for n in heard.values()):
            self.step(FOUND, "No heartbeat, but this is a CANopen bus: " + proof, "heard, nothing sent")
        if not heard and not proof and self.ask_anyway and not s.listen_only:
            implied = self._implied_nodes()
            if implied:
                self.step(ASK, f"Asking node(s) {_nodes(implied)} anyway, as asked", "their IDs look like CANopen; "
                          "there's no heartbeat, so they may not answer")
                for n in implied:
                    m.modules.append(Module("canopen", n,
                                            how="its IDs look like CANopen (no heartbeat), asked anyway"))
                client = CanopenClient(s, timeout=self.sdo_timeout)
                try:
                    for mod in [x for x in m.modules if x.kind == "canopen"]:
                        if self.stopping:
                            return
                        self._ask_node(client, mod)
                finally:
                    client.close()
                m.modules = [x for x in m.modules if x.kind != "canopen" or x.answered]
                return
        if not heard and not proof:
            implied = self._implied_nodes()
            if implied:
                self.step(GUESS, f"11-bit IDs that would be CANopen node(s) {_nodes(implied)}, but no heartbeat",
                          "not asked: on a machine that isn't CANopen, a question it never expected could upset it")
                m.gaps.append(NOT_ASKED)
            return
        for n in heard.values():
            beats = n.heartbeat.count or n.state is not None
            m.modules.append(Module("canopen", n.node, state=n.state_text if beats else "",
                                    how="heartbeat" if beats else "heard reporting a fault (no heartbeat)"
                                    if n.alarms_only else "heard answering a read (no heartbeat)"))
        beating = [n.node for n in heard.values() if n.heartbeat.count or n.state is not None]
        if beating:
            self.step(FOUND, f"CANopen node(s) {_nodes(beating)} confirmed by their heartbeat")
        held = jam(s)
        if held:
            self.step(WARN, held, "from the orders heard on the bus; nothing was sent")
            m.cautions.append(held)
        for n in heard.values():            # a node that won't run the machine, or keeps restarting
            why = node_concern(n)
            if why:
                text = f"{source_name(node_src(n.node))}: {why}"
                self.step(WARN, text, "from its heartbeat and boot-up messages; nothing was sent to it")
                m.cautions.append(text)
        if len(beating) < len(heard):
            self.step(FOUND, f"CANopen node(s) {_nodes(set(heard) - set(beating))} heard answering a read",
                      "something on the machine asks them; they sent no heartbeat")
        if s.listen_only:
            self.step(WARN, "Listen-only: the nodes can't be asked what they are",
                      "connect without listen-only to read their identity and PDO maps")
            m.gaps.append("listen-only: no node was asked its identity or PDO map")
            self._passive_names()
            return
        client = CanopenClient(s, timeout=self.sdo_timeout)
        try:
            if self.sweep:
                self.step(ASK, "Asking every node number (1-127) whether it's there", "standard SDO read of 0x1000")
                try:
                    found = client.find_nodes(listen=SWEEP_LISTEN)
                except SdoError as e:
                    found = []
                    self.step(WARN, "Couldn't ask every node number", str(e))
                # an answer can get lost on a busy bus: the ones its IDs point to are asked once more
                for n in sorted(set(self._implied_nodes()) - set(found) - set(heard)):
                    if self.stopping:
                        return
                    try:
                        client.upload(n, objects.DEVICE_TYPE)
                    except SdoAbort:
                        pass
                    except SdoError:
                        continue
                    found.append(n)
                quiet = [n for n in found if n not in heard]
                for n in quiet:
                    m.modules.append(Module("canopen", n, how="answered when asked (sends no heartbeat)"))
                if quiet:
                    self.step(FOUND, f"Quiet node(s) {_nodes(quiet)} answered", "they send no heartbeat")
                elif found:
                    self.step(NOTE, "No other nodes answered")
            elif not heard:
                m.modules += [Module("canopen", n, how="its IDs point to it, on a CANopen bus")
                              for n in self._implied_nodes()]
            m.modules.sort(key=lambda x: (x.kind, x.address))
            for mod in [x for x in m.modules if x.kind == "canopen"]:
                if self.stopping:
                    return
                self._ask_node(client, mod)
        finally:
            client.close()
        self._missing_halves()
        self._roles()
        self._measurements()

    def _roles(self):
        """Which job each controller does, from everything heard and answered (``core.roles``)."""
        m = self.machine
        mods = [x for x in m.modules if x.kind == "canopen" and x.device is not None
                and (x.device.motor or x.device.role or x.device.needs)]
        if not any(x.device.motor for x in mods) and not any(x.device.role for x in mods):
            return
        with self.session.lock:
            frames = list(self.session.raw)
        streams: dict[int, list] = {}
        for fr in frames:
            if not fr.extended and not fr.error and not fr.tx and 0x180 < fr.can_id < 0x580:
                streams.setdefault(fr.can_id, []).append((fr.timestamp, fr.data))
        by_hw = {x.hardware: x for x in mods}
        asked = []
        for x in mods:
            d, first = x.device, None
            if d.needs and d.name.endswith("second processor") and d.needs in by_hw:
                first = by_hw[d.needs].address
            ids = tuple(i for i in streams if cob.classify(i)[1] == x.address
                        and (cob.classify(i)[0] or "").startswith("tpdo"))
            asked.append(roles.Controller(
                x.address, zapi=d.maker == "Zapi", motor=d.motor, role=d.role, said=x.hardware or x.device_name,
                partner=first, ids=ids, speed=roles.speed_of(streams, x.address, cob.TPDO) if d.motor else []))
        for node, role in roles.decide(asked).items():
            x = m.module("canopen", node)
            x.role = role
            if role.role and role.role not in (roles.IO, roles.DISPLAY):      # their names say it
                x.name = f"{role.text} · {x.device.name}"
                self.step(FOUND if role.sure else GUESS, f"{x.key}: {role.text.lower()}", role.why)
            elif x.device.motor:
                x.name = f"{x.device.name} (traction or hydraulics?)"
                self.step(NOTE, f"{x.key}: traction or hydraulics, not clear which",
                          "drive a little and lift a little, then run Auto again: how its motor turns tells them apart")

    def _measurements(self):
        """Ask each known module once for its measurements (the library's ``"live"`` objects). The ones
        that answer become values Live data asks for while it's open."""
        there = {x.hardware for x in self.machine.modules if x.hardware}
        client = CanopenClient(self.session, timeout=self.sdo_timeout)
        try:
            for mod in self.machine.modules:
                if mod.kind != "canopen" or not mod.answered or mod.device is None:
                    continue
                asks = mod.device.measurements(there)
                names = [info.get("name", "") for _, info in asks]
                got = []
                for (where, info), name in zip(asks, names):
                    if self.stopping:
                        return
                    try:
                        data = client.upload(mod.address, *where)
                    except SdoError:            # (a refusal too): this one hasn't got it
                        continue
                    if not info or not data:
                        continue
                    if names.count(name) > 1:
                        name = f"{name} ({where[0]:04X})"
                    size = info.get("length") or next(n for n in (4, 2, 1) if n <= len(data))
                    if size > len(data):
                        continue
                    entry = {"name": f"{mod.key}: {name}", "node": f"0x{mod.address:02X}",
                             "index": f"0x{where[0]:04X}", "sub": where[1], "length": size,
                             "decimals": info.get("decimals", 0 if info.get("scale", 1) == 1 else 1),
                             **{k: info[k] for k in ("unit", "scale", "signed", "offset") if k in info},
                             "group": mod.name or mod.key}
                    self.machine.reads.append(entry)
                    self._answered(mod, where, info, data[:size])
                    value = profiles.parse_read(entry).decode(data)
                    got.append(f"{name} {value:.{entry['decimals']}f} {info.get('unit', '')}".strip())
                if got:
                    mod.values = got
                    self.step(FOUND, f"{mod.key}: {len(got)} value(s) it gives when asked", ", ".join(got))
            self._ask_again(client)
        finally:
            client.close()

    def _answered(self, mod: Module, where: tuple, info: dict, data: bytes):
        raw = int.from_bytes(data, "little", signed=len(data) == 2 or bool(info.get("signed")))
        self.answers.append(learn.Answer(time.time(), mod.address, str(info.get("name", "")).rstrip("? "), raw,
                                         float(info.get("scale", 1)), float(info.get("offset", 0)),
                                         str(info.get("unit", ""))))
        self._asks[mod.address, where] = (mod, info, len(data))

    def _ask_again(self, client: CanopenClient):
        """The measurements that weren't 0, a few more times: one agreement could be luck, one that
        holds while the value moves isn't."""
        moving = {(a.node, a.name) for a in self.answers if a.raw}
        for _ in range(ROUNDS - 1):
            self._wait(ROUND_GAP)
            for (node, where), (mod, info, size) in list(self._asks.items()):
                if self.stopping:
                    return
                if (node, str(info.get("name", "")).rstrip("? ")) not in moving:
                    continue
                try:
                    data = client.upload(node, *where)
                except SdoError:
                    continue
                if len(data) >= size:
                    self._answered(mod, where, info, data[:size])

    def _broadcasts(self) -> dict:
        """{(node, TPDO number): [(time, payload)]} as heard, at the standard IDs."""
        out: dict = {}
        with self.session.lock:
            frames = list(self.session.raw)
        for fr in frames:
            if fr.extended or fr.error or fr.tx:
                continue
            kind, node = cob.classify(fr.can_id)
            if kind and kind.startswith("tpdo"):
                out.setdefault((node, int(kind[-1])), []).append((fr.timestamp, bytes(fr.data)))
        return out

    def _compared(self, out: list) -> list:
        """Measurements found in the broadcasts by comparing them with what the controllers answered
        (``core.learn``), and ones found that way on this kind of controller before."""
        mods = {x.address: x for x in self.machine.modules if x.kind == "canopen" and x.device is not None}
        streams = self._broadcasts()
        makers: dict = {}
        for a in self.answers:
            if a.node in mods:
                makers.setdefault(self.library.same_maker(mods[a.node].vendor), []).append(a)

        def put(mod: Module, sig: dict) -> bool:
            """Add it, over what only has an object number; False when those bytes have a name already."""
            nonlocal out
            mine = set(range(sig["start"], sig["start"] + sig["length"]))
            there = [s for s in out if s.get("id") == sig["id"] and mine & set(range(
                int(s.get("start", 0)), int(s.get("start", 0)) + max(1, int(s.get("length", 1)))))]
            if any(not OBJECT_NUMBER.search(s["name"]) for s in there):
                return False
            out = [s for s in out if s not in there]
            out.append({**sig, "name": f"{mod.key}: {sig['name']}", "group": mod.name or mod.key})
            return True

        for vendor, answers in makers.items():
            for f in learn.match(answers, streams):
                new = []
                for n in f.nodes:
                    mod = mods[n]
                    try:
                        days = learn.remember(f, vendor, mod.hardware, mod.software)
                    except OSError:
                        days = 1
                    if put(mod, f.signal(n, days)):
                        new.append(n)
                if new:
                    self.step(FOUND if f.sure else GUESS, f"{f.name} found in what node(s) {_nodes(new)} broadcast",
                              f"PDO{f.pdo}, byte {f.start + 1}: {f.why}")
        for n, mod in mods.items():
            for row in learn.known(self.library.same_maker(mod.vendor), mod.hardware, mod.software):
                can_id = 0x080 + 0x100 * row["pdo"] + n
                if (n, row["pdo"]) not in streams or any(
                        s.get("id") == f"0x{can_id:03X}" and s["name"].rstrip("?").endswith(": " + row["name"])
                        for s in out):
                    continue
                sig = {k: v for k, v in row.items() if k not in ("pdo", "days")}
                if any(len(d) < row["start"] + row["length"] for _t, d in streams[n, row["pdo"]][-20:]):
                    continue                        # another message altogether (a second processor's)
                if learn.fits(sig, n, row["pdo"], self.answers, streams) is False:
                    self.step(NOTE, f"{mod.key}: {row['name']} isn't where this kind of controller usually sends it",
                              "it disagrees with the controller's own answer, so it isn't used")
                    continue
                days = ", ".join(row["days"][-3:])
                put(mod, {**sig, "name": row["name"] + "?", "id": f"0x{can_id:03X}", "decimals": 0 if row["scale"] >= 1
                          else 1 if row["scale"] >= 0.1 else 2,
                          "note": f"found on this kind of controller before ({days}); not compared this time"})
        return out

    def _missing_halves(self):
        """A module with two processors, of which only one is on the bus (``"needs"``)."""
        m = self.machine
        there = {x.hardware for x in m.modules if x.hardware}
        for mod in m.modules:
            if mod.device is None or not mod.device.needs or mod.device.needs in there:
                continue
            text = f"{mod.key}: its other processor ({mod.device.needs}) isn't answering"
            self.step(WARN, text, "the two belong together: the module's plug, supply or CAN wiring, or the module")
            mod.notes.append(f"its other processor ({mod.device.needs}) wasn't on the bus")
            m.gaps.append(text[0].lower() + text[1:])

    def _implied_nodes(self) -> list[int]:
        with self.session.lock:
            ids = list(self.session.latest_std)
        out = set()
        for i in ids:
            kind, node = cob.classify(i)
            if kind in ("tpdo1", "tpdo2", "tpdo3", "tpdo4", "emcy", "heartbeat") and node:
                out.add(node)
        return sorted(out)

    def _passive_names(self):
        """Without asking: an identity another tool read over SDO while we listened."""
        for mod in self.machine.modules:
            if mod.kind != "canopen":
                continue
            with self.session.lock:
                info = self.session.canopen.nodes.get(mod.address)
                vals = dict(info.od) if info is not None else {}
            if vals:
                self._apply_identity(mod, vals)

    def _ask_node(self, client: CanopenClient, mod: Module):
        m, n = self.machine, mod.address
        self.step(ASK, f"Node {n:02X}: asking what it is")
        vals = {}
        for index, sub in CanopenClient.INFO:
            if self.stopping:
                return
            for _try in range(2):           # an answer can get lost on a busy bus: once more, then on
                try:
                    vals[(index, sub)] = client.read_identity(n, index, sub)
                    mod.answered = True
                    break
                except SdoAbort:
                    mod.answered = True
                    break
                except SdoError:
                    pass
            if not mod.answered:
                break
        if not mod.answered and self.ask_anyway and mod.how.endswith("asked anyway"):
            self.step(NOTE, f"Node {n:02X} didn't answer", "not a CANopen node, or it only answers its own master")
            return
        if not mod.answered:
            self.step(WARN, f"Node {n:02X} didn't answer",
                      "it may only talk to its own master; its traffic is still read")
            mod.notes.append(NO_ANSWER)
            m.gaps.append(f"node {n:02X} didn't answer, so it isn't identified")
            return
        self._apply_identity(mod, vals)
        if mod.device is None:
            self._clone_check(client, mod)
        if mod.device is not None:
            self.step(FOUND, f"Node {n:02X}: {mod.device.name}", f"matched by {mod.matched_by}")
        elif mod.vendor is not None or mod.device_name:
            self.step(GUESS, f"Node {n:02X}: {mod.name}",
                      "not in the device library yet: values are named by object number")
        else:
            self.step(NOTE, f"Node {n:02X} answered but gave no identity")
        # what it sends and receives
        try:
            mod.tpdos = client.read_pdos(n, transmit=True, limit=PDO_LIMIT)
            mod.rpdos = client.read_pdos(n, transmit=False, limit=PDO_LIMIT)
        except SdoError as e:
            self.step(WARN, f"Node {n:02X}: its PDO map couldn't be read", str(e))
            m.gaps.append(f"node {n:02X}'s PDO map wasn't read ({e})")
        sends = [p for p in mod.tpdos if p.can_id is not None]
        hears = [p for p in mod.rpdos if p.can_id is not None]
        if sends or hears:
            self.step(FOUND, f"Node {n:02X}: sends {len(sends)} PDO(s), receives {len(hears)}",
                      ", ".join(f"{p.label} {p.can_id:03X}" for p in sends + hears))
        elif mod.tpdos or mod.rpdos:
            self.step(NOTE, f"Node {n:02X}: its PDOs are switched off")
        else:
            self.step(NOTE, f"Node {n:02X}: no readable PDO map")
        # stored errors
        hist = []
        for _try in range(2):
            try:
                hist = client.error_history(n)
                break
            except SdoError:
                continue
        mod.history = [_history_text(mod, v) for v in hist if v]       # 0: an empty slot
        if mod.history:
            self.step(FOUND, f"Node {n:02X}: {len(mod.history)} stored error(s)", mod.history[0])

    def _clone_check(self, client: CanopenClient, mod: Module):
        """A node no entry names: does it answer at a known device's object numbers? Copies and
        rebadged controllers keep their original's object dictionary (two of its values, read)."""
        for d in self.library.devices:
            if not d.copied:
                continue
            probes = [k for k, v in d.objects.items() if v.get("unit") in ("rpm", "V") and k[1] >= 0][:2]
            if len(probes) < 2:
                continue
            try:
                got = [client.upload(mod.address, i, s) for i, s in probes]
            except SdoError:            # (an abort too: it hasn't got that object)
                continue
            if all(1 <= len(v) <= 4 for v in got):
                mod.device, mod.matched_by = d, "answers at its object numbers (a copy or a rebadged one?)"
                mod.name = f"{d.name}?"
                devices.assign(mod.address, d)
                mod.notes.append(f"its identity doesn't say {d.maker}, but it answers {d.name}'s objects "
                                 + ", ".join(f"{i:04X}:{s}" for i, s in probes))
                self.step(GUESS, f"Node {mod.address:02X} behaves like a {d.name}",
                          "its identity doesn't say so: a compatible or copied controller? Its codes and values "
                          "are read the same way, marked as a guess")
                return

    def _apply_identity(self, mod: Module, vals: dict):
        def u(index, sub=0):
            v = vals.get((index, sub))
            return objects.as_uint(v) if v else None
        mod.device_type = u(objects.DEVICE_TYPE)
        mod.vendor = u(objects.IDENTITY, 1)
        mod.product = u(objects.IDENTITY, 2)
        name = vals.get((objects.DEVICE_NAME, 0))
        mod.device_name = objects.as_text(name).strip() if name else ""
        said = mod.device_name
        if mod.device_name.upper() in NO_NAME:
            mod.device_name = ""
        hw = vals.get((objects.HARDWARE_VERSION, 0))
        hardware = mod.hardware = objects.as_text(hw).strip().upper() if hw else ""
        sw = vals.get((objects.SOFTWARE_VERSION, 0))
        mod.software = objects.as_text(sw).strip() if sw else ""
        mod.identity = [(objects.name(i, s), text) for (i, s), v in vals.items()
                        if v and (text := objects.show(i, s, v).strip())]
        if mod.vendor == 0:
            mod.vendor = None               # 0: no vendor ID assigned (simulators, some small makers)
        mod.device, mod.matched_by = self.library.match(mod.vendor, mod.product, said, hardware)
        devices.assign(mod.address, mod.device)     # the Codes screen describes its codes from now on
        maker = self.library.maker(mod.vendor)
        if mod.device is not None:
            mod.name = mod.device.name
        elif mod.device_name or maker:
            mod.name = " ".join(x for x in (maker or (f"vendor {mod.vendor:08X}" if mod.vendor is not None else ""),
                                             mod.device_name or (f"product {mod.product:08X}" if mod.product else ""))
                                if x)
        if mod.device is None:
            mod.what = classify.from_identity(mod.device_type, maker, mod.device_name)
        if not mod.name:
            mod.name = co.NODE_OVERRIDES.get(mod.address, "")
        if not mod.name and mod.what is not None:
            mod.name = mod.what.text

    # --- J1939 ---------------------------------------------------------------------------------
    def _j1939(self):
        s, m = self.session, self.machine
        if not s.has_j1939 or m.protocol not in (profiles.J1939, profiles.J1939_CANOPEN):
            return
        with s.lock:
            talking = {sa for sa, e in s.ecus.items() if e.frames}       # before we ask anything
        if not s.listen_only:
            want = [PGN_ADDRESS_CLAIM] + list(INFO_PGNS)
            self.step(ASK, "Asking every J1939 module who it is",
                      "standard Requests: address claim, component ID, software ID, ECU ID, VIN, "
                      "calibration IDs (DM19), engine hours")
            for pgn in want:
                s.request(pgn)
                self._wait(0.15)
            self._wait(J1939_LISTEN)
            # a module that ignored the global question may answer one put to it alone
            quiet = [sa for sa in sorted(self._j1939_sas()) if not self._has_id(sa)][:16]
            if quiet:
                self.step(ASK, f"Asking {len(quiet)} module(s) directly for their IDs",
                          ", ".join(sa_name(sa, with_hex=True) for sa in quiet))
                for sa in quiet:
                    for pgn in (PGN_COMPONENT_ID, PGN_SOFTWARE_ID, PGN_ECU_ID):
                        s.request(pgn, sa)
                        self._wait(0.06)
                self._wait(J1939_LISTEN)
        else:
            m.gaps.append("listen-only: J1939 modules weren't asked for their IDs")
        lamps = s.current_lamps()
        with s.lock:
            ecus = [e for e in s.ecus.values() if e.sa < 0xF8 and e.sa != s.tool_sa]
            latest = dict(s.latest)
            nacked = {a.sa for a in s.acks if a.control == 1}       # 1 = NACK: "I don't do that"
        rows = {}
        for r in identity_traffic(s):
            if r.kind == "j1939" and r.sa is not None:
                rows.setdefault(r.sa, []).append(r)
        for e in sorted(ecus, key=lambda e: e.sa):
            mod = Module("j1939", e.sa, name=sa_name(e.sa, with_hex=False), answered=self._has_id(e.sa))
            mod.how = (f"heard ({e.frames:,} frames)" if e.sa in talking
                       else "answered when asked (sends nothing by itself)")
            if e.sa not in talking:
                self.step(FOUND, f"{sa_name(e.sa, with_hex=True)} answered but sends nothing by itself",
                          "a module that only talks when asked: listening alone would have missed it")
            if e.name is not None:
                mod.identity.append(("Address claim", e.name.summary()))
            ids = self._ids_of(e.sa, latest)
            mod.identity += ids
            make = next((v for k, v in ids if k == "Make"), "")
            if make and make.lower() not in mod.name.lower():
                mod.name = f"{mod.name} ({make})"
            mine = rows.get(e.sa, [])
            std = sum(1 for r in mine if r.decoded)
            own = sum(1 for r in mine if not r.decoded and (r.key >= 0xFF00 or r.key == PGN_PROPA))
            other = len(mine) - std - own
            if mine:
                mod.notes.append(f"sends {std} message(s) Live data reads, {own} of the maker's own"
                                 + (f", {other} standard ones not decoded here" if other else ""))
            with s.lock:
                sent = {pgn for (sa, pgn) in s.stats if sa == e.sa}
            mod.what = classify.from_j1939(e.sa, mod.name, e.name.function_text if e.name is not None else "", sent)
            if mod.what is not None:
                self.step(GUESS, f"Address {e.sa:02X}: {mod.what.text}", mod.what.why)
            if e.sa in nacked:
                mod.notes.append("said it doesn't support some of the questions (NACK)")
            if lamps.get(e.sa) is not None:
                with s.lock:
                    mod.codes = sum(1 for (_pgn, sa, _spn, _fmi) in s.dtc_hist if sa == e.sa)
            m.modules.append(mod)
        if ecus:
            named = sum(1 for e in ecus if self._has_id(e.sa))
            self.step(FOUND, f"J1939: {len(ecus)} module(s), {named} gave their IDs",
                      ", ".join(sa_name(e.sa, with_hex=True) for e in ecus[:6]) + (" ..." if len(ecus) > 6 else ""))
        vin = next((decode_ascii_fields(d)[0] for (pgn, _sa), (_t, d) in latest.items()
                    if pgn == PGN_VIN and decode_ascii_fields(d)), "")
        if vin:
            self.step(FOUND, f"VIN / serial: {vin}")
            m.vin = vin

    def _j1939_sas(self) -> set[int]:
        with self.session.lock:
            return {sa for sa in self.session.ecus if sa < 0xF8 and sa != self.session.tool_sa}

    def _has_id(self, sa: int) -> bool:
        with self.session.lock:
            return any((pgn, sa) in self.session.latest for pgn in (PGN_COMPONENT_ID, PGN_SOFTWARE_ID, PGN_ECU_ID))

    @staticmethod
    def _ids_of(sa: int, latest: dict) -> list[tuple[str, str]]:
        """A module's own IDs in words: component ID (make, model, serial, unit), software versions,
        ECU ID (part number, serial, location, type, maker), DM19 calibration IDs, engine hours."""
        out = []
        comp = latest.get((PGN_COMPONENT_ID, sa))
        if comp:
            parts = decode_ascii_fields(comp[1])
            for label, v in zip(("Make", "Model", "Serial", "Unit number"), parts):
                if v:
                    out.append((label, v))
        sw = latest.get((PGN_SOFTWARE_ID, sa))
        if sw:
            parts = decode_ascii_fields(sw[1], skip_first=True)
            if parts:
                out.append(("Software", " / ".join(parts)))
        ecu = latest.get((PGN_ECU_ID, sa))
        if ecu:
            parts = decode_ascii_fields(ecu[1])
            for label, v in zip(("Part number", "ECU serial", "Location", "ECU type", "ECU maker"), parts):
                if v:
                    out.append((label, v))
        cals = latest.get((DM19, sa))
        if cals:
            for c in decode_dm19(cals[1]):
                if c.cal_id:                    # (a CVN alone names no software)
                    out.append(("Calibration ID", c.cal_id))
        hours = latest.get((PGN_ENGINE_HOURS, sa))
        if hours:
            text = info_describe(PGN_ENGINE_HOURS, hours[1])
            if text:
                out.append(("Engine hours", text))
        return out

    # --- who sends what ------------------------------------------------------------------------
    def _ids(self):
        s, m = self.session, self.machine
        stats = s.std_stats_copy()
        senders, receivers = {}, {}
        for mod in m.modules:
            if mod.kind != "canopen":
                continue
            for p in mod.tpdos:
                if p.can_id is not None:
                    senders[p.can_id] = (mod, p)
            for p in mod.rpdos:
                if p.can_id is not None:
                    receivers.setdefault(p.can_id, []).append(mod.key)
        confirmed = {mod.address for mod in m.modules if mod.kind == "canopen"}
        guessed = 0
        for can_id, st in stats.items():
            span = max(st.last - st.first, 1e-6)
            info = IdInfo(can_id, rate=(st.count - 1) / span if st.count > 1 else 0.0,
                          receivers=receivers.get(can_id, []))
            if can_id in senders:
                mod, p = senders[can_id]
                info.sender, info.what, info.sure = mod.key, f"{p.label} of {mod.key.lower()}", True
            else:
                kind, node = cob.classify(can_id)
                if kind in ("heartbeat", "emcy", "sdo_tx") and node in confirmed:
                    info.sender, info.what, info.sure = f"Node {node:02X}", cob.KIND_LABELS[kind], True
                elif kind in ("nmt", "sync", "time", "sdo_rx", "lss"):
                    info.what, info.sure = cob.KIND_LABELS[kind], True
                elif kind is not None and node:
                    info.sender, info.what = f"Node {node:02X}", f"{cob.KIND_LABELS[kind]}?"
                    guessed += 1
                else:
                    info.what = "a message of the machine's own"
                    guessed += 1
            m.ids[can_id] = info
        if guessed:
            self.step(GUESS, f"{guessed} 11-bit ID(s) no PDO map accounts for",
                      "their sender is a best guess from the ID; the Bus page shows them")

    def _traffic_kinds(self):
        """IDs nobody's PDO map accounts for: what kind of module sends them, from the data's shape
        (a lithium BMS's cell voltages, its pack voltage, temperatures). Grouped into one guessed
        module per kind, with values named as guesses."""
        m = self.machine
        loose = {i for i, info in m.ids.items() if not info.sure}
        if not loose:
            return
        streams: dict[int, list[bytes]] = {}
        with self.session.lock:
            frames = list(self.session.raw)[-20000:]
        for fr in frames:
            if not fr.extended and not fr.error and not fr.tx and fr.can_id in loose:
                streams.setdefault(fr.can_id, []).append(bytes(fr.data))
        kinds = classify.from_traffic({i: f[-50:] for i, f in streams.items()})
        groups: dict[str, list[int]] = {}
        for i, k in kinds.items():
            groups.setdefault(k.kind, []).append(i)
            m.ids[i].what = f"{k.kind}? ({k.why})"
        self._traffic_signals = []
        for kind, ids in groups.items():
            ids.sort()
            first = kinds[ids[0]]
            mod = Module("traffic", ids[0], name=f"{kind}?", how="found from its traffic (nothing was asked)", ids=ids,
                         what=classify.Kind(kind, first.why))
            m.modules.append(mod)
            cell = 1
            for i in ids:
                sigs = [{**x, "guess": True} for x in classify.cell_signals(i, kinds[i], first_cell=cell,
                                                                            group=f"{kind}?")]
                cell += len(kinds[i].details.get("cells", []))
                self._traffic_signals += sigs
            self.step(GUESS, f"{kind}? on ID(s) {' '.join(f'{i:03X}' for i in ids)}", first.why)
            if cell > 1:
                self.step(GUESS, f"{cell - 1} cell voltage(s) found", "named as guesses ('?') in Live data")

    def _signals(self):
        m = self.machine
        out = list(getattr(self, "_traffic_signals", []))
        for mod in m.modules:
            if mod.kind != "canopen" or self._says_the_same(mod):
                continue
            for p in mod.tpdos:
                def namer(index, sub, mod=mod):
                    return f"{mod.key}: {_object_name(mod, pdo.Mapped(index, sub, 0))[0]}"

                def describe(index, sub, mod=mod):
                    info = mod.device.object(index, sub) if mod.device is not None else None
                    return {k: info[k] for k in ("unit", "scale", "signed", "offset") if info and k in info}
                found = pdo.signals(p, namer=namer, group=mod.name or mod.key, describe=describe)
                for e in found:             # an object number isn't a name: kept, but out of the way
                    if OBJECT_NUMBER.search(e["name"]):
                        e["group"] = f"{UNNAMED} ({mod.key.lower()})"
                out += found
        out = self._layouts(out)
        out = self._compared(out)
        m.signals = out
        mapped = [e for e in out if not e.get("guess")]
        if mapped:
            named = sum(1 for e in mapped if not OBJECT_NUMBER.search(e["name"]))
            self.step(FOUND, f"{len(mapped)} value(s) laid out by the nodes' own PDO maps",
                      f"{named} named from the device library, the rest by object number")

    def _says_the_same(self, mod: Module) -> bool:
        """A second processor that sends the same objects as the first: its copy is for the
        controller's own cross-check, and the values would only show twice."""
        if mod.device is None or not mod.device.name.endswith("second processor"):
            return False
        first = next((x for x in self.machine.modules if x.hardware and x.hardware == mod.device.needs), None)
        return first is not None and bool(mod.tpdos) and \
            [p.mapped for p in mod.tpdos] == [p.mapped for p in first.tpdos]

    def _layouts(self, out: list) -> list:
        """What the device library knows a device sends or is sent, byte by byte (a display's text, from
        its manual), on the ID that carries that PDO: from the node's own map, else the standard ID if
        it's on the bus. It replaces what the map alone said about that ID."""
        m = self.machine
        heard = set(self.session.std_stats_copy())
        streams = self._broadcasts() if self.answers else {}
        for mod in m.modules:
            d = mod.device
            if mod.kind != "canopen" or d is None or not (d.receives or d.sends):
                continue
            for layouts, mapped, base, what in ((d.receives, mod.rpdos, cob.RPDO, "sent to"),
                                                (d.sends, mod.tpdos, cob.TPDO, "sent by")):
                for n, templates in layouts.items():
                    p = next((x for x in mapped if x.number == n and x.can_id is not None), None)
                    can_id = p.can_id if p is not None else (base[n - 1] + mod.address if 1 <= n <= 4 else None)
                    if can_id is None or (p is None and can_id not in heard):
                        continue
                    templates = [{k: v for k, v in t.items() if k != "role"} for t in templates
                                 if t.get("role") in (None, mod.role.role)]
                    if layouts is d.sends:
                        wrong = [t["name"] for t in templates
                                 if learn.fits(t, mod.address, n, self.answers, streams) is False]
                        if wrong:           # another model, or its other processor: none of it can be trusted
                            self.step(NOTE, f"{mod.key}: ID {can_id:03X} isn't laid out like the {d.name} we know",
                                      f"{', '.join(wrong)}: what's broadcast there disagrees with the controller's "
                                      "own answer, so that layout isn't used")
                            continue
                    if not templates:
                        continue
                    out = [s for s in out if s.get("id") != f"0x{can_id:03X}"]
                    out += [{**t, "name": f"{mod.key}: {t['name']}", "id": f"0x{can_id:03X}",
                             "group": mod.name or mod.key} for t in templates]
                    info = m.ids.get(can_id)
                    guess = all(t.get("guess") for t in templates)
                    if info is not None and not info.sure and not guess:
                        info.what, info.sure = f"PDO{n} {what} {mod.key.lower()} ({d.name})", True
                        if what == "sent to":
                            info.receivers = sorted(set(info.receivers) | {mod.key})
                    if guess:
                        self.step(GUESS, f"{mod.key}: ID {can_id:03X} read the way other {d.maker} controllers send it",
                                  ", ".join(t["name"] for t in templates))
                    else:
                        self.step(FOUND, f"{mod.key}: ID {can_id:03X} decoded from the {d.name} layout",
                                  f"PDO{n} {what} it, {len(templates)} value(s)")
        return out


def _nodes(ns) -> str:
    return ", ".join(f"{n:02X}" for n in sorted(ns))


def software_of(machine, profile) -> tuple[str, str] | None:
    """``profiles.software_check`` of ``profile`` against what this machine's modules gave."""
    return profiles.software_check(profile, [text for mod in machine.modules for label, text in mod.identity
                                             if "software" in label.lower() or label == "Calibration ID"])


def keep_devices(machine):
    """A profile put to use after Auto names only its own nodes' devices (``devices.assign_all``): the other
    modules stay what Auto found them to be, so their codes keep their names and are read where they are."""
    for mod in machine.modules:
        if mod.kind == "canopen" and mod.device is not None and devices.assigned(mod.address) is None:
            devices.assign(mod.address, mod.device)


def _history_text(mod: Module, value: int) -> str:
    code, extra, d = value & 0xFFFF, value >> 16, mod.device
    if d is None or not d.history:
        detail = d.fault_detail(code) if d is not None else ""
        flash = (d.fault(code) or {}).get("flash") if d is not None else None
        text = f"{code:04X} " + (detail or emcy.describe(code)) + (f" (flash code {flash})" if flash else "")
        return text + (f", extra {extra:04X}" if extra else "")
    times = f" ({d.times(extra)}x)" if d.times(extra) else ""
    if d.history == "machine":
        if d.code_label:
            name = (d.fault(code) or {}).get("name")
            return d.label(code) + (f": {name}" if name else "") + times
        return f"{emcy.describe(code)}, from {extra & 0xFF}{times}"
    text = d.fault_detail(code, extra) or emcy.describe(code)
    label = d.label(code, extra)
    return (text if d.fault(code, extra) is None and d.alarm_number(extra) else f"{label}: {text}") + times


def save_report(machine: Machine, folder: str | None = None) -> str:
    """Write the report next to the captures (``auto/YYYYmmdd_HHMMSS.txt``). Returns the path."""
    from . import config
    folder = folder or os.path.join(config.data_dir(), "auto")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, time.strftime("%Y%m%d_%H%M%S", time.localtime(machine.started or time.time())) + ".txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(machine.report_lines()) + "\n")
    return path
