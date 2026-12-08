"""Follow a diagnostic conversation on the bus, whoever holds it: another scan tool (a TOPDON, an
Autel, a dealer tool) or this one. Every request a tester sends a module and the module's answer
become one ``Exchange`` in plain words: "ABS? 7B0: RoutineControl start 0x0204 -> done".

This is how a technician learns what a tool did for a special function (a bleed, a relearn, a
reset) on a car and a tool they own: record the bus while the tool does it, then read the
exchanges. The decoding covers the standard services (UDS ISO 14229, KWP2000 ISO 14230-3, and
OBD-II modes by number); what a maker's routine or identifier *means* isn't here.

Works on frames alone (no knowledge of which IDs pair up): a message that starts with a request
service byte opens an exchange on its ID; the next message from any ID that starts with that
service + 0x40, or ``7F <service>``, answers it, and that pairing is remembered. Pure: no app
imports.
"""

from dataclasses import dataclass, field

from ..obd.isotp import IsoTpReassembler
from . import kwp
from .services import DID_NAMES, NRC, RDTC_SUBFUNCTIONS, SERVICES, did_name

OBD_MODES = {0x01: "OBD-II live data", 0x02: "OBD-II freeze frame", 0x03: "OBD-II stored codes",
             0x04: "OBD-II clear codes", 0x05: "OBD-II O2 sensor tests", 0x06: "OBD-II test results",
             0x07: "OBD-II pending codes", 0x08: "OBD-II on-board test", 0x09: "OBD-II vehicle info",
             0x0A: "OBD-II permanent codes"}
SESSIONS = {0x01: "default", 0x02: "programming", 0x03: "extended", 0x04: "safety system",
            0x81: "default (KWP)", 0x85: "programming (KWP)", 0x89: "extended (KWP)", 0x92: "extended (KWP)"}
ROUTINE_TYPES = {0x01: "start", 0x02: "stop", 0x03: "results of"}
IO_CONTROL = {0x00: "give control back to the module", 0x01: "reset to default", 0x02: "freeze current state",
              0x03: "set (short-term adjustment)"}
# What changes the vehicle, for marking the timeline (reads are everything else).
CHANGES = {0x04, 0x08, 0x11, 0x14, 0x28, 0x2E, 0x2F, 0x30, 0x31, 0x34, 0x36, 0x3B, 0x3D, 0x85}
REQUEST_SIDS = set(OBD_MODES) | set(SERVICES) | set(kwp.SERVICES) | {0x3E}
STALE = 5.0                 # an exchange still unanswered after this long is given up as unanswered


@dataclass
class Exchange:
    time: float
    request_id: int
    extended: bool
    request: bytes
    response_id: int | None = None
    response: bytes = b""
    answered: float | None = None
    pending: int = 0                    # 'response pending' answers before the real one

    @property
    def service(self) -> int:
        return self.request[0] if self.request else 0

    @property
    def changes(self) -> bool:
        return self.service in CHANGES

    @property
    def ok(self) -> bool | None:
        if not self.response:
            return None
        return self.response[0] == (self.service + 0x40) & 0xFF

    def where(self) -> str:
        return f"{self.request_id:08X}" if self.extended else f"{self.request_id:03X}"

    def text(self) -> str:
        """'7B0: ReadDTCInformation reportDTCByStatusMask (mask FF) -> answered, 2 codes'."""
        return f"{self.where()}: {describe_request(self.request)} -> {describe_response(self.request, self.response)}"


def _hex(b: bytes) -> str:
    return b.hex(" ").upper()


def describe_request(req: bytes) -> str:
    if not req:
        return "(empty)"
    sid, rest = req[0], req[1:]
    if sid in OBD_MODES:
        return OBD_MODES[sid] + (f" PID {rest[0]:02X}" if rest and sid in (0x01, 0x02, 0x09) else "")
    name = SERVICES.get(sid) or kwp.SERVICES.get(sid) or f"service 0x{sid:02X}"
    if sid == 0x10 and rest:
        return f"{name}: {SESSIONS.get(rest[0], f'session 0x{rest[0]:02X}')}"
    if sid == 0x19 and rest:
        sub = RDTC_SUBFUNCTIONS.get(rest[0], f"sub-function 0x{rest[0]:02X}")
        return f"{name} {sub}" + (f" ({_hex(rest[1:])})" if rest[1:] else "")
    if sid in (0x22, 0x2E) and len(rest) >= 2:
        dids = [(rest[i] << 8) | rest[i + 1] for i in range(0, len(rest) - 1, 2)] if sid == 0x22 else \
            [(rest[0] << 8) | rest[1]]
        names = ", ".join(f"0x{d:04X}" + (f" ({did_name(d)})" if did_name(d) else "") for d in dids)
        return f"{name} {names}" + (f" = {_hex(rest[2:])}" if sid == 0x2E else "")
    if sid == 0x2F and len(rest) >= 3:
        did = (rest[0] << 8) | rest[1]
        return f"{name} 0x{did:04X}: {IO_CONTROL.get(rest[2], f'0x{rest[2]:02X}')}" + \
            (f" {_hex(rest[3:])}" if rest[3:] else "")
    if sid == 0x31 and len(rest) >= 3:
        rid = (rest[1] << 8) | rest[2]
        return f"{name} {ROUTINE_TYPES.get(rest[0], f'0x{rest[0]:02X}')} routine 0x{rid:04X}" + \
            (f" ({_hex(rest[3:])})" if rest[3:] else "")
    if sid == 0x27 and rest:
        return f"{name} {'request seed' if rest[0] % 2 else 'send key'} (level {(rest[0] + 1) // 2})"
    if sid == 0x14:
        return f"{name} group {_hex(rest) or 'all'}"
    if sid == 0x3E:
        return "TesterPresent (keep-alive)"
    return name + (f" {_hex(rest)}" if rest else "")


def describe_response(req: bytes, resp: bytes) -> str:
    if not resp:
        return "no answer"
    if resp[0] == 0x7F:
        code = resp[2] if len(resp) > 2 else 0
        return f"refused: {NRC.get(code, f'code 0x{code:02X}')}"
    sid = req[0] if req else 0
    body = resp[1:]
    if sid == 0x19 and len(body) >= 2 and body[0] in (0x02, 0x0A):
        return f"answered, {max(0, (len(body) - 2) // 4)} code(s)"
    if sid == 0x18 and body:
        return f"answered, {body[0]} code(s)"
    if sid == 0x22 and len(body) >= 2:
        did = (body[0] << 8) | body[1]
        data = bytes(body[2:])
        txt = data.strip(b"\x00\xff ")
        val = txt.decode("ascii") if txt and all(0x20 <= b < 0x7F for b in txt) else _hex(data)
        return f"{DID_NAMES.get(did, f'0x{did:04X}')} = {val}"
    if sid == 0x31 and len(body) >= 3:
        return "done" + (f" ({_hex(body[3:])})" if body[3:] else "")
    return "done" + (f" ({_hex(body)})" if body else "")


@dataclass
class ToolWatch:
    """Feed it every frame (``feed``); ``exchanges`` grows as requests are answered (or given up)."""

    exchanges: list[Exchange] = field(default_factory=list)
    pairs: dict[int, int] = field(default_factory=dict)        # response id -> request id, as learnt
    _reasm: IsoTpReassembler = field(default_factory=IsoTpReassembler)
    _open: dict[tuple, Exchange] = field(default_factory=dict)  # (request id, extended) -> unanswered

    def feed(self, can_id: int, data: bytes, extended: bool = False, t: float = 0.0) -> Exchange | None:
        """Returns the exchange a frame completed, if any."""
        if not (0x600 <= can_id <= 0x7FF or (extended and (can_id & 0x1FFF0000) in (0x18DA0000, 0x18DB0000))):
            return None                 # diagnostic IDs only (not J1939 broadcasts, not other traffic)
        done = self._reasm.feed((can_id, extended), bytes(data))
        self._reasm.needs_flow_control.clear()
        if done is None or not done[1]:
            return None
        msg = done[1]
        self._expire(t)
        first = msg[0]
        answer = (first == 0x7F and len(msg) >= 3) or (first >= 0x40 and (first - 0x40) in REQUEST_SIDS
                                                         and (can_id, extended) not in self._open)
        if answer:
            sid = msg[1] if first == 0x7F else first - 0x40
            ex = self._match(can_id, extended, sid)
            if ex is None:
                return None
            if first == 0x7F and msg[2] == 0x78:
                ex.pending += 1
                return None
            ex.response, ex.response_id, ex.answered = bytes(msg), can_id, t
            self.pairs[can_id] = ex.request_id
            self._open.pop((ex.request_id, ex.extended), None)
            return ex
        if first in REQUEST_SIDS:
            self._open.pop((can_id, extended), None)       # a new request: the old one went unanswered
            ex = Exchange(t, can_id, extended, bytes(msg))
            self._open[(can_id, extended)] = ex
            self.exchanges.append(ex)
        return None

    def _match(self, can_id: int, extended: bool, sid: int) -> Exchange | None:
        want = self.pairs.get(can_id)
        if want is not None and (want, extended) in self._open and self._open[(want, extended)].service == sid:
            return self._open[(want, extended)]
        for ex in sorted(self._open.values(), key=lambda e: -e.time):
            if ex.service == sid and ex.extended == extended and ex.request_id != can_id:
                return ex
        return None

    def _expire(self, t: float):
        for key, ex in list(self._open.items()):
            if t - ex.time > STALE:
                self._open.pop(key)

    def lines(self, include_keepalive: bool = False, skip=(), t0: float | None = None) -> list[str]:
        """The timeline as text, with what changed the vehicle marked. ``skip``: services left out
        (0x01, live data, say); ``t0``: the time the seconds count from (default: the first)."""
        if t0 is None:
            t0 = self.exchanges[0].time if self.exchanges else 0.0
        out = []
        for ex in self.exchanges:
            if (ex.service == 0x3E and not include_keepalive) or ex.service in skip:
                continue
            mark = "!" if ex.changes else " "
            out.append(f"{ex.time - t0:8.2f} s {mark} {ex.text()}")
        return out
