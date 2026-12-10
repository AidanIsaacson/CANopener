"""Drive an OBD-II (SAE J1979) session over a CANopener ``Session``: a generic scan tool.

The active counterpart to ``scan.py`` for J1939. It *sends* standard OBD requests and reassembles
the ECU replies:

* reads: live data (Mode 01), freeze frame (02), stored / pending / permanent codes (03/07/0A),
  readiness monitors (01 PID 01/41), on-board test results (06), vehicle info (09);
* commands: **clear codes** (Mode 04: clears codes, freeze frame and readiness, turns the MIL
  off) and **on-board tests** (Mode 08, e.g. the EVAP leak test). These change the vehicle's
  state, so front-ends confirm with the user before calling them.

A functional request is answered by every emissions ECU (engine, transmission, hybrid ...), so
reads return one answer per ECU, keyed by its response CAN ID. Live data is polled with physical
(single-ECU) requests, which return as soon as the ECU answers. 11-bit and 29-bit addressing are
both supported and picked automatically. Nothing works in listen-only mode.

The protocol decoding lives in the pure ``canopener.obd`` package; this module is the glue that
puts request frames on a live bus and collects the answers off the receive thread.
"""

import queue
import threading
import time

from .. import obd
from ..can.frame import CanFrame
from . import units
from .live import ObdSignal

DEFAULT_TIMEOUT = 0.5         # no answer by then: none coming (J1979 P2CAN is 50 ms)
SETTLE = 0.15               # after an answer, how long to wait for other ECUs before returning
PENDING_TIMEOUT = 5.0       # a 'response pending' ECU gets this long (P2* in ISO 15765-4)
# Live PIDs in a sensible display order for a quick read; the rest of the supported ones follow.
LIVE_PID_ORDER = [0x05, 0x0C, 0x0D, 0x11, 0x04, 0x0F, 0x10, 0x0B, 0x33, 0x2F, 0x46, 0x5C, 0x42, 0x5E, 0x1F]
DTC_MODES = (("stored", obd.MODE_STORED_DTCS), ("pending", obd.MODE_PENDING_DTCS),
             ("permanent", obd.MODE_PERMANENT_DTCS))
# Mode 01 PIDs that aren't live values (support masks, monitor status, freeze DTC).
NOT_LIVE = set(obd.SUPPORT_PIDS) | {0x01, 0x02, 0x41}
# "Try anyway": common live values to ask for when a vehicle lists none. Some older computers answer
# PIDs their support mask leaves out; asking is a read like any other.
TRY_ANYWAY_PIDS = [0x0C, 0x05, 0x0D, 0x11, 0x04, 0x0F, 0x0B, 0x10, 0x0E, 0x06, 0x07, 0x42, 0x2F, 0x1F]

# What front-ends show before clear_dtcs(), so every one warns the same way.
# For a module that lists no live values at all (``ObdClient.thin_ecus``). Seen on a real machine:
# no codes over OBD-II with the lamp on and a code stored (docs/BLUETOOTH-OBD.md, "Thin K-line computers").
THIN_SHORT = "It lists no live data at all: 'no codes' may not be the whole story"
THIN_NOTE = ("This module answers the scan-tool questions but lists no live data at all. Some engine computers "
             "(off-road and industrial ones especially) answer OBD-II only as a formality and keep their real "
             "fault codes elsewhere, so 'no codes' here may not mean there are none. If the engine light is on: "
             "read the light's own blink code if the machine has one, and on an older K-line machine run the "
             "deep probe (handheld: Codes > More...; computer: canopener-cli bluetooth kline) to see what else "
             "the computer answers.")
CLEAR_WARNING = (
    "Clear trouble codes on every module (OBD-II Mode 04)?\n\n"
    "This also:\n"
    "  • erases the freeze frame and the on-board test results,\n"
    "  • resets every readiness monitor to incomplete: the vehicle will fail an emissions\n"
    "    inspection until it has been driven enough for them to run again,\n"
    "  • turns the check-engine light (MIL) off. It comes back if the fault is still there.\n\n"
    "Permanent codes stay until the module sees the fault is fixed.\n"
    "Do it with the engine off and the key on.")


def fold_codes(by_ecu: dict | None) -> list[tuple[int, str, tuple]]:
    """``read_dtcs_by_ecu``'s answer as one entry per code: (module, code, its kinds). A module lists
    the same fault as stored, pending and permanent at once; that's one code to fix, not three."""
    out: dict[tuple, list] = {}
    for ecu, kinds in (by_ecu or {}).items():
        for kind, codes in kinds.items():
            for code in codes:
                out.setdefault((ecu, code), []).append(kind)
    return [(ecu, code, tuple(kinds)) for (ecu, code), kinds in out.items()]


def freeze_frame_lines(rows: list | None, code: str = "", system: str = units.METRIC) -> list[str]:
    """One module's freeze frame (``ObdClient.read_freeze_frame``) in words. A module keeps one, for
    the code it thinks matters most, so it says so when that isn't ``code``."""
    if not rows:
        return ["This module keeps no snapshot now. One is saved when a code is stored and the check-engine light "
                "comes on; a pending code often has none yet, and clearing the codes erases it."]
    cause = next((r.text for r in rows if r.pid == 0x02 and r.text), "")
    out = [f"When {cause} was set:" if cause else "When the code was set:"]
    if code and cause and cause != code:
        out.insert(0, f"The one snapshot this module keeps is from {cause}, not {code}.")
    for r in rows:
        for name, value, unit in ([] if r.pid == 0x02 else r.values or [(r.name, r.text, "")]):
            if isinstance(value, str):
                out.append(f"  {name}: {value}")
                continue
            decimals = ObdSignal(r.pid, name, unit, "", []).decimals      # as Live data shows it
            out.append(f"  {name}: {units.fmt(value, unit, decimals, system)}")
    return out


class ObdClient:
    """One request at a time; answers collected from a Session listener."""

    def __init__(self, session, timeout: float = DEFAULT_TIMEOUT, addressing: obd.Addressing | None = None):
        self.session = session
        self.timeout = timeout
        self.addressing = addressing            # None: detect on first use
        self.on_uds = False                     # SAE J1979-2: OBD asked with UDS services (obd.onuds)
        self.ecu_names: dict[int, str] = {}     # response id -> "ECM" etc., from Mode 09 PID 0A
        self.known_ecus: set[int] = set()       # every ECU that has answered a functional request
        self._lock = threading.RLock()
        self._rx: queue.Queue = queue.Queue()
        self._active = False
        session.add_listener(self._on_frame)

    def close(self):
        self.session.remove_listener(self._on_frame)

    # receive thread: keep anything that could be an OBD answer, the transaction filters it
    def _on_frame(self, fr: CanFrame):
        if self._active and (fr.extended or obd.is_response_id(fr.can_id)):
            self._rx.put((fr.can_id, fr.extended, bytes(fr.data)))

    @property
    def available(self) -> bool:
        return self.session is not None and not self.session.listen_only

    # ------------------------------------------------------------------
    # transactions
    # ------------------------------------------------------------------
    def _send(self, can_id: int, extended: bool, data: bytes) -> bool:
        return self.session.send_frame(CanFrame(can_id, data, extended=extended))

    def _transact(self, addr: obd.Addressing, target: int | None, mode: int, pid: int | None, extra: bytes,
                  timeout: float, first_only: bool) -> dict[int, obd.ObdResponse]:
        """Send one request (functional, or physical to ``target``) and collect the answers."""
        with self._lock:
            reasm = obd.IsoTpReassembler()
            while not self._rx.empty():
                self._rx.get_nowait()
            self._active = True
            out: dict[int, obd.ObdResponse] = {}
            pending: set[int] = set()
            try:
                req_id = addr.functional_id if target is None else target
                if self.on_uds:
                    body = obd.onuds.request(mode, pid, extra)
                    if body is None:
                        return out          # nothing to ask on a J1979-2 vehicle (freeze frame)
                    frame = obd.request_frame(body[0], None, extra=body[1:])
                else:
                    frame = obd.request_frame(mode, pid, extra=extra)
                if not self._send(req_id, addr.extended, frame):
                    return out
                last = time.time()          # when the last answer frame arrived
                deadline = last + timeout
                while True:
                    now = time.time()
                    if out and not pending:
                        deadline = min(deadline, last + SETTLE)
                    if now >= deadline:
                        break
                    try:
                        can_id, ext, data = self._rx.get(timeout=deadline - now)
                    except queue.Empty:
                        break
                    if not addr.is_response(can_id, ext):
                        continue
                    last = time.time()
                    done = reasm.feed(can_id, data)
                    for rx_id in reasm.needs_flow_control:
                        self._send(addr.request_id(rx_id), addr.extended, obd.flow_control_frame())
                    reasm.needs_flow_control.clear()
                    if done is None:
                        continue
                    msg = obd.onuds.response(mode, pid, done[1]) if self.on_uds else done[1]
                    resp = obd.decode(msg)
                    if resp is None or resp.mode != mode:
                        continue
                    if resp.pending:                    # the real answer follows
                        pending.add(can_id)
                        deadline = max(deadline, time.time() + PENDING_TIMEOUT)
                        continue
                    if resp.ok and pid is not None and resp.pid not in (None, pid):
                        continue
                    pending.discard(can_id)
                    out[can_id] = resp
                    if first_only or (target is None and not pending and self.known_ecus
                                      and self.known_ecus <= out.keys()):
                        break               # everyone we know of has answered: no need to settle
                if target is None:
                    self.known_ecus |= out.keys()
                return out
            finally:
                self._active = False

    def _addr(self) -> obd.Addressing:
        if self.addressing is None:
            self.detect_addressing()
        return self.addressing or obd.ELEVEN_BIT

    def detect_addressing(self) -> obd.Addressing | None:
        """Try 11-bit, then 29-bit, with the 'supported PIDs' request every OBD-II ECU answers; then
        the same in its OBD-on-UDS form (SAE J1979-2: ``22 F4 00``), for the vehicles that no longer
        answer the classic one. An OBD adapter (``can.elm327``) that has already found the
        vehicle's protocol says which width."""
        order = (obd.ELEVEN_BIT, obd.TWENTY_NINE_BIT)
        backend = getattr(self.session, "backend", None)
        if getattr(backend, "answers_only", False) and getattr(backend, "protocol", ""):
            order = (obd.TWENTY_NINE_BIT,) if backend.extended else (obd.ELEVEN_BIT,)
        for on_uds in (False, True):        # classic OBD-II first, then OBD on UDS (SAE J1979-2)
            self.on_uds = on_uds
            for addr in order:
                if self._transact(addr, None, 0x01, 0x00, b"", self.timeout, False):
                    self.addressing = addr
                    self.read_ecu_names()
                    return addr
        self.on_uds = False
        return None

    def read_ecu_names(self) -> dict[int, str]:
        """Mode 09 PID 0A: 'ECM', 'TCM' ... for the modules that report a name (labels only)."""
        for ecu, r in self.query_all(obd.MODE_VEHICLE_INFO, 0x0A).items():
            if r.ok and r.text:
                self.ecu_names[ecu] = r.text.split("-")[0].strip() or r.text
        return dict(self.ecu_names)

    def query_all(self, mode: int, pid: int | None = None, extra: bytes = b"",
                  timeout: float | None = None) -> dict[int, obd.ObdResponse]:
        """Functional request: every ECU's answer, keyed by its response CAN ID."""
        return self._transact(self._addr(), None, mode, pid, extra, timeout or self.timeout, False)

    def query(self, mode: int, pid: int | None = None, extra: bytes = b"") -> obd.ObdResponse | None:
        """The first ECU's positive answer (lowest response ID), else its negative one, else None."""
        answers = self.query_all(mode, pid, extra)
        ok = [answers[k] for k in sorted(answers) if answers[k].ok]
        return ok[0] if ok else next((answers[k] for k in sorted(answers)), None)

    def query_ecu(self, ecu: int, mode: int, pid: int | None = None, extra: bytes = b"") -> obd.ObdResponse | None:
        """Physical request to one ECU (by its response ID); returns as soon as it answers."""
        addr = self._addr()
        got = self._transact(addr, addr.request_id(ecu), mode, pid, extra, self.timeout, True)
        return got.get(ecu)

    def ecu_label(self, ecu: int) -> str:
        name = self.ecu_names.get(ecu)
        addr = self.addressing or obd.ELEVEN_BIT
        # On a non-CAN car (through an OBD adapter) the ID is a stand-in: name the real module.
        hint = getattr(getattr(self.session, "backend", None), "module_label", lambda _e: "")(ecu)
        where = hint or addr.label(ecu)
        return f"{name} ({where})" if name else hint or f"ECU {where}"

    # ------------------------------------------------------------------
    # support masks
    # ------------------------------------------------------------------
    def supported_by_ecu(self, mode: int = obd.MODE_CURRENT_DATA, extra: bytes = b"") -> dict[int, list[int]]:
        """Walk the 0x00 / 0x20 / 0x40 ... bitmasks: what each ECU supports in ``mode``."""
        found: dict[int, set[int]] = {}
        base = 0x00
        while base <= 0xE0:
            answers = self.query_all(mode, base, extra)
            more = False
            for ecu, r in answers.items():
                if r.ok and r.supported:
                    found.setdefault(ecu, set()).update(p for p in r.supported if p % 0x20)
                    more |= base + 0x20 in r.supported
            if not more:
                break
            base += 0x20
        return {ecu: sorted(p) for ecu, p in sorted(found.items())}

    def thin_ecus(self) -> list[int]:
        """Modules that answer 'which live values do you support' with none at all. Such a module
        answers OBD-II as a formality: its empty code list can't be trusted (THIN_NOTE)."""
        answers = self.query_all(obd.MODE_CURRENT_DATA, 0x00)
        return sorted(ecu for ecu, r in answers.items() if r.ok and not [p for p in r.supported if p % 0x20])

    def supported_pids(self) -> list[int]:
        """Every Mode 01 PID any ECU reports."""
        return sorted({p for pids in self.supported_by_ecu().values() for p in pids})

    # ------------------------------------------------------------------
    # reads
    # ------------------------------------------------------------------
    def live_pids(self) -> list[tuple[int, int]]:
        """(ecu, pid) for every live value the vehicle offers, display order first."""
        out = []
        for ecu, pids in self.supported_by_ecu().items():
            pids = [p for p in pids if p not in NOT_LIVE]
            pids.sort(key=lambda p: (LIVE_PID_ORDER.index(p) if p in LIVE_PID_ORDER else 99, p))
            out += [(ecu, p) for p in pids]
        return out

    def try_unlisted(self, pids: list[int] | None = None) -> list[tuple[int, int]]:
        """Ask for common live values whether the vehicle lists them or not (``TRY_ANYWAY_PIDS``):
        (ecu, pid) for each that answered with a value. Reads only (Mode 01); a PID nobody answers
        costs the adapter's or the bus's timeout."""
        out = []
        for pid in TRY_ANYWAY_PIDS if pids is None else pids:
            for ecu, r in sorted(self.query_all(obd.MODE_CURRENT_DATA, pid).items()):
                if r.ok and r.values:
                    out.append((ecu, pid))
        return out

    def read_pid(self, ecu: int, pid: int) -> obd.ObdResponse | None:
        r = self.query_ecu(ecu, obd.MODE_CURRENT_DATA, pid)
        return r if r is not None and r.ok else None

    def read_live(self, pids: list[int] | None = None) -> list[obd.ObdResponse]:
        """One reading of each live PID (from the first ECU that has it)."""
        if pids is None:
            seen, todo = set(), []
            for ecu, pid in self.live_pids():
                if pid not in seen and pid in LIVE_PID_ORDER:
                    seen.add(pid)
                    todo.append((ecu, pid))
        else:
            todo = [(None, p) for p in pids]
        out = []
        for ecu, pid in todo:
            r = self.read_pid(ecu, pid) if ecu is not None else self.query(obd.MODE_CURRENT_DATA, pid)
            if r is not None and r.ok and r.values:
                out.append(r)
        return out

    def read_dtcs_by_ecu(self) -> dict[int, dict[str, list[str]]]:
        """Stored (Mode 03), pending (07) and permanent (0A) codes, per ECU that answered."""
        out: dict[int, dict[str, list[str]]] = {}
        for label, mode in DTC_MODES:
            for ecu, r in self.query_all(mode).items():
                out.setdefault(ecu, {k: [] for k, _ in DTC_MODES})[label] = r.dtcs if r.ok else []
        return dict(sorted(out.items()))

    def read_dtcs(self) -> dict[str, list[str]]:
        """Stored / pending / permanent codes from every ECU together."""
        out = {label: [] for label, _ in DTC_MODES}
        for per in self.read_dtcs_by_ecu().values():
            for label, codes in per.items():
                out[label] += [c for c in codes if c not in out[label]]
        return out

    def read_readiness(self, this_cycle: bool = False) -> dict[int, obd.MonitorStatus]:
        """Monitor status per ECU: since codes were cleared (PID 01) or this drive cycle (41)."""
        out = {}
        for ecu, r in self.query_all(obd.MODE_CURRENT_DATA, 0x41 if this_cycle else 0x01).items():
            if r.ok and len(r.raw) >= 6:
                out[ecu] = obd.decode_monitor_status(r.raw[2:6])
        return dict(sorted(out.items()))

    def read_freeze_frame(self, frame: int = 0) -> dict[int, list[obd.ObdResponse]]:
        """Freeze frame ``frame`` per ECU: the code that caused it, then every stored PID."""
        out = {}
        for ecu, pids in self.supported_by_ecu(obd.MODE_FREEZE_FRAME, bytes([frame])).items():
            rows = []
            for pid in [0x02] + [p for p in pids if p not in NOT_LIVE]:
                if pid == 0x02 and pid not in pids:
                    continue
                r = self.query_ecu(ecu, obd.MODE_FREEZE_FRAME, pid, bytes([frame]))
                if r is not None and r.ok and (r.values or r.text):
                    rows.append(r)
            if rows:
                out[ecu] = rows
        return out

    def read_test_results(self) -> list[tuple[int, obd.TestResult]]:
        """Mode 06 on-board monitor test results from every ECU: (ecu, result). On a non-CAN car
        (through an OBD adapter) they come in the older layout: raw numbers, the maker's test IDs."""
        backend = getattr(self.session, "backend", None)
        if getattr(backend, "noncan", False) and hasattr(backend, "legacy_test_results"):
            return [(ecu, t) for ecu, tests in sorted(backend.legacy_test_results().items()) for t in tests]
        out = []
        for ecu, mids in self.supported_by_ecu(obd.MODE_TEST_RESULTS).items():
            for mid in mids:
                r = self.query_ecu(ecu, obd.MODE_TEST_RESULTS, mid)
                if r is not None and r.ok:
                    out += [(ecu, t) for t in r.results]
        return out

    def read_info_by_ecu(self) -> dict[int, list[tuple[str, str]]]:
        """Mode 09 vehicle info per ECU: VIN, calibration IDs, CVNs, ECU name, in-use counters ..."""
        out: dict[int, list[tuple[str, str]]] = {}
        for pid in (0x02, 0x04, 0x06, 0x0A, 0x0D, 0x0F, 0x08, 0x0B):
            for ecu, r in self.query_all(obd.MODE_VEHICLE_INFO, pid).items():
                if not r.ok:
                    continue
                if pid == 0x0A and r.text:
                    self.ecu_names[ecu] = r.text.split("-")[0].strip() or r.text
                if r.values:
                    out.setdefault(ecu, []).extend((f"{r.name}: {n}", f"{v:g}") for n, v, _ in r.values)
                elif r.text:
                    out.setdefault(ecu, []).append((r.name, r.text))
        return dict(sorted(out.items()))

    def read_info(self) -> list[tuple[str, str]]:
        """Mode 09 vehicle info: VIN, calibration ID, CVN and ECU name (those the ECU answers)."""
        out = []
        for pid in (0x02, 0x04, 0x06, 0x0A):
            resp = self.query(obd.MODE_VEHICLE_INFO, pid)
            if resp is not None and resp.ok and resp.text:
                out.append((resp.name, resp.text))
        return out

    def read_vin(self) -> str | None:
        resp = self.query(obd.MODE_VEHICLE_INFO, 0x02)
        return resp.text if resp is not None and resp.ok and resp.text else None

    # ------------------------------------------------------------------
    # commands (change the vehicle's state: confirm with the user first)
    # ------------------------------------------------------------------
    def clear_dtcs(self) -> dict[int, tuple[bool, str]]:
        """Mode 04: clear stored / pending codes, freeze frame and Mode 06 results, reset the
        readiness monitors and turn the MIL off, on every ECU. Permanent codes stay until the
        ECU sees the fault is gone. Usually needs engine off, key on. Returns (ok, message) per ECU."""
        answers = self.query_all(obd.MODE_CLEAR_DTCS, timeout=max(self.timeout, 2.0))
        return {ecu: (r.ok, "cleared" if r.ok else r.error) for ecu, r in sorted(answers.items())}

    def control_tests(self) -> dict[int, list[int]]:
        """Mode 08 test IDs each ECU supports."""
        return self.supported_by_ecu(obd.MODE_CONTROL)

    def run_control_test(self, tid: int, data: bytes = b"") -> dict[int, tuple[bool, str]]:
        """Mode 08: start an on-board test (TID 0x01 = EVAP leak test). Returns (ok, message) per ECU."""
        answers = self.query_all(obd.MODE_CONTROL, tid, data, timeout=max(self.timeout, 2.0))
        return {ecu: (r.ok, "started" if r.ok else r.error) for ecu, r in sorted(answers.items())}
