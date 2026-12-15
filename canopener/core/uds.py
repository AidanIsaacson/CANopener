"""Drive a diagnostic session with one module over a CANopener ``Session``: UDS (ISO 14229), and
KWP2000 over CAN (ISO 14230-3 on ISO 15765), which share the transport and the answer format.

Sends a request to a module (``uds.target.Target``: 11-bit, 29-bit or extended addressing) and
reassembles the ISO-TP answer. Reads (codes with status, data identifiers, snapshots,
identification), the standard commands (clear diagnostic information, ECU reset) and a generic
``request`` for any service the caller composes, single- or multi-frame. Needs to transmit, so
it's unavailable in listen-only. Front-ends confirm with the user before anything that changes a
module.
"""

import queue
import threading
import time

from .. import uds
from ..can.frame import CanFrame
from ..obd.isotp import IsoTpReassembler, flow_control_frame, parse_flow_control, segment
from ..uds import kwp
from ..uds.target import Target

DEFAULT_REQUEST_ID = 0x7E0
RESPONSE_OFFSET = 0x08


NO_ANSWER_GRACE = 0.05     # after an OBD adapter's NO DATA: frames already on their way still land


class UdsClient:
    def __init__(self, session, request_id: int = DEFAULT_REQUEST_ID, response_id: int | None = None,
                 timeout: float = 1.5, target: Target | None = None):
        self.session = session
        if target is None:
            target = Target(request_id, response_id if response_id is not None else request_id + RESPONSE_OFFSET)
        self.target = target
        self.timeout = timeout
        self._lock = threading.Lock()
        self._rx: queue.Queue = queue.Queue()
        self._active = False
        session.add_listener(self._on_frame)

    # the old names, still used by front-ends and tests
    @property
    def request_id(self) -> int:
        return self.target.request_id

    @property
    def response_id(self) -> int:
        return self.target.response_id

    def close(self):
        self.session.remove_listener(self._on_frame)

    @property
    def available(self) -> bool:
        return self.session is not None and not self.session.listen_only

    def _on_frame(self, fr: CanFrame):
        t = self.target
        if not self._active or fr.extended != t.extended or fr.can_id != t.response_id:
            return
        data = bytes(fr.data)
        if t.address is not None:
            if not data or data[0] != t.rx_address:
                return
            data = data[1:]
        self._rx.put(data)

    def _frame(self, data: bytes) -> CanFrame:
        t = self.target
        if t.address is not None:
            data = bytes([t.address]) + data[:7]
        return CanFrame(t.request_id, data, extended=t.extended)

    def _send_frames(self, frames: list[bytes]):
        """Send an ISO-TP message: the first frame, then (multi-frame) the consecutive frames as the
        module's flow control allows (block size, separation time, wait)."""
        if not self.session.send_frame(self._frame(frames[0])):
            raise uds.UdsError("could not send (listen-only, or the bus refused it)")
        rest = frames[1:]
        while rest:
            fc = None
            deadline = time.time() + self.timeout
            while fc is None and time.time() < deadline:
                try:
                    fc = parse_flow_control(self._rx.get(timeout=max(0.0, deadline - time.time())))
                except queue.Empty:
                    break
            if fc is None:
                raise uds.UdsError(f"module {self.target.label()} didn't send flow control")
            flag, block, sep = fc
            if flag == 1:                   # wait: another flow control follows
                continue
            if flag != 0:
                raise uds.UdsError("module refused the request (ISO-TP overflow)")
            n = block or len(rest)
            for fr in rest[:n]:
                if sep:
                    time.sleep(sep)
                self.session.send_frame(self._frame(fr))
            rest = rest[n:]

    def _expect(self):
        """Tell an OBD adapter which ID the answer comes on (it filters what it passes on)."""
        expect = getattr(getattr(self.session, "backend", None), "expect_response", None)
        if expect is not None:
            expect(self.target)

    def request(self, payload: bytes) -> bytes:
        """Send one request and return the reassembled answer bytes.

        Follows ISO-TP both ways: a long request goes out as First + Consecutive frames paced by
        the module's flow control, and a multi-frame reply gets our flow control. Keeps waiting
        through a 0x78 "response pending" negative response. Raises ``uds.UdsError`` on timeout;
        a refusal comes back as the answer (``7F ...``) for the caller's parser to judge.
        """
        with self._lock:
            if not self.available:
                raise uds.UdsError("UDS needs to transmit; not available in listen-only")
            self._expect()
            reasm = IsoTpReassembler()
            while not self._rx.empty():
                self._rx.get_nowait()
            self._active = True
            try:
                self._send_frames(segment(bytes(payload), pad=0x00, room=self.target.room))
                deadline = time.time() + self.timeout
                if getattr(getattr(self.session, "backend", None), "no_answer", False):
                    # An OBD adapter answers in step and already said nothing came back: a full
                    # scan's silent addresses took 0.84 s each, 0.6 s of it waiting here for nothing.
                    deadline = min(deadline, time.time() + NO_ANSWER_GRACE)
                while time.time() < deadline:
                    try:
                        data = self._rx.get(timeout=max(0.0, deadline - time.time()))
                    except queue.Empty:
                        break
                    done = reasm.feed(self.target.response_id, data)
                    if reasm.needs_flow_control:
                        self.session.send_frame(self._frame(flow_control_frame()[:self.target.room + 1]))
                        reasm.needs_flow_control.clear()
                    if done is None:
                        continue
                    msg = done[1]
                    if msg and msg[0] == 0x7F and len(msg) > 2 and msg[2] == 0x78:
                        deadline = time.time() + max(self.timeout, 5.0)     # response pending: keep waiting
                        continue
                    return msg
                raise uds.UdsError(f"no answer from module {self.target.label()}")
            finally:
                self._active = False

    # --- UDS reads ---
    def read_dtcs(self, status_mask: int = 0xFF) -> list[tuple[str, int, list[str]]]:
        return uds.read_dtcs(self.request(uds.read_dtc_by_status_mask(status_mask)))

    def clear_dtcs(self, group: int = uds.ALL_DTC_GROUPS) -> None:
        """ClearDiagnosticInformation (0x14): clear the module's codes (all groups by default)."""
        uds.parse_response(0x14, self.request(uds.clear_diagnostic_information(group)))

    def ecu_reset(self, kind: int = uds.RESET_HARD) -> None:
        """ECUReset (0x11): restart the module (0x01 hard, 0x02 key off/on, 0x03 soft)."""
        uds.parse_response(0x11, self.request(uds.ecu_reset(kind)))

    def read_data_by_identifier(self, did: int) -> bytes:
        payload = uds.parse_response(0x22, self.request(uds.read_data_by_identifier(did)))
        return payload[2:] if len(payload) >= 2 else payload   # drop the echoed DID

    def read_supported_dtcs(self) -> list[tuple[str, int, list[str]]]:
        """Every code the module knows how to set, with each one's status now."""
        return uds.read_dtcs(self.request(uds.read_supported_dtcs()))

    def read_snapshot(self, code: str, lengths: dict[int, int] | None = None) -> dict:
        """A code's snapshot (freeze frame) records, 0x19 0x04 (``uds.dtc.parse_snapshot``)."""
        from ..uds.dtc import parse_snapshot, read_snapshot
        return parse_snapshot(self.request(read_snapshot(code)), lengths)

    def read_identification(self, dids=uds.IDENTIFICATION_DIDS) -> list[tuple[int, str, str]]:
        """Ask for the standard identification data (VIN, part and serial numbers, software
        versions): ``(did, name, value)`` for each one the module answers. Reads only; a module
        that stops answering altogether ends the list early."""
        out = []
        for did in dids:
            try:
                out.append((did, uds.did_name(did), uds.did_text(self.read_data_by_identifier(did))))
            except uds.UdsError as e:
                if e.nrc is None and "no answer" in str(e):     # silence: no point asking for the rest
                    break
        return out

    # --- KWP2000 over CAN ---
    def kwp_read_dtcs(self) -> list[tuple[str, int, list[str]]]:
        """KWP2000 ReadDiagnosticTroubleCodesByStatus (0x18): every stored code, else the ones
        present now (modules differ in which form they take)."""
        last = None
        for status in (0x02, 0x00):
            reply = self.request(kwp.read_dtcs_by_status(status))
            if reply and reply[0] == 0x58:
                return kwp.parse_dtcs(reply)
            last = reply
        nrc = last[2] if last and len(last) > 2 and last[0] == 0x7F else None
        raise uds.UdsError(f"refused: {kwp_nrc(nrc)}", nrc)

    def kwp_clear_dtcs(self) -> None:
        reply = self.request(kwp.clear_dtcs())
        if not reply or reply[0] != 0x54:
            nrc = reply[2] if reply and len(reply) > 2 else None
            raise uds.UdsError(f"refused: {kwp_nrc(nrc)}", nrc)

    def kwp_identification(self, options=range(0x80, 0xA0)) -> list[tuple[int, str]]:
        """KWP2000 ReadEcuIdentification (0x1A) over the standard option range: (option, text)
        for each one answered. A module that goes silent ends the list early."""
        out = []
        for opt in options:
            try:
                got = kwp.identification_text(self.request(kwp.read_identification(opt)))
            except uds.UdsError:
                break
            if got:
                out.append(got)
        return out


def kwp_nrc(nrc: int | None) -> str:
    if nrc is None:
        return "no reason given"
    return uds.NRC.get(nrc, f"code 0x{nrc:02X}")


FIND_IDS = range(0x700, 0x800)


def probe(session, target: Target, timeout: float = 0.25) -> bytes:
    """Is a module there? TesterPresent (0x3E 00, a standard 'are you there' that changes nothing).
    Returns its answer (a refusal counts: something is there), b"" for silence."""
    client = UdsClient(session, target=target, timeout=timeout)
    try:
        return client.request(bytes([0x3E, 0x00]))
    except uds.UdsError as e:
        return b"" if "no answer" in str(e) or "could not send" in str(e) else bytes([0x7F, 0x3E])
    finally:
        client.close()


PROBE_GAP = 0.004          # between burst probes: about 250 frames a second, a sliver of a 500k bus
PROBE_WAIT = 0.3           # after the last probe, how long answers may still come


def _probe_answer(data: bytes) -> bool:
    """A TesterPresent answer (7E 00) or refusal (7F 3E xx) as a single frame? Not our own
    request, or other traffic, on the same ID."""
    if len(data) < 3 or data[0] >> 4 != 0:
        return False
    return data[1] == 0x7E or (data[1] == 0x7F and data[2] == 0x3E)


def probe_many(session, targets: list[Target], gap: float = PROBE_GAP, wait: float = PROBE_WAIT,
               stop=None, progress=None) -> dict[int, bytes]:
    """``probe`` for many addresses at once, for a CAN adapter that hears every frame (not an OBD
    adapter, which filters to one answer ID: use ``probe`` one by one there). Sends TesterPresent
    to each target ``gap`` seconds apart and collects the answers as they come. Returns {index in
    ``targets``: answer}. Two targets answering on the same ID can't be told apart by the
    answer: both get it here, and the caller asks them again one at a time. ``stop()`` true ends
    early; ``progress(i)`` is called before each send."""
    by_answer: dict[tuple, list[int]] = {}
    for i, t in enumerate(targets):
        by_answer.setdefault((t.response_id, t.extended, t.rx_address), []).append(i)
    got: dict[int, bytes] = {}
    lock = threading.Lock()

    def hear(fr: CanFrame):
        data = bytes(fr.data)
        rx = None
        idx = by_answer.get((fr.can_id, fr.extended, None))
        if idx is None and data:
            rx, data = data[0], data[1:]
            idx = by_answer.get((fr.can_id, fr.extended, rx))
        if idx is None or not _probe_answer(data):
            return
        with lock:
            for i in idx:
                got.setdefault(i, data[1:1 + (data[0] & 0x0F)])

    session.add_listener(hear)
    try:
        for i, t in enumerate(targets):
            if stop is not None and stop():
                break
            if progress is not None:
                progress(i)
            payload = bytes([0x02, 0x3E, 0x00]) + b"\x55" * 5
            if t.address is not None:
                payload = bytes([t.address]) + payload[:7]
            if not session.send_frame(CanFrame(t.request_id, payload, extended=t.extended)):
                raise OSError("could not send (listen-only, or the bus refused it)")
            time.sleep(gap)
        end = time.time() + wait
        while time.time() < end and not (stop is not None and stop()):
            time.sleep(0.02)
    finally:
        session.remove_listener(hear)
    with lock:
        return dict(got)


def find_modules(session, ids=FIND_IDS, timeout: float = 0.25, progress=None) -> list[tuple[int, bytes]]:
    """Which 11-bit request IDs have a module behind them (answering on ID + 8)? Sends
    TesterPresent to each and keeps the ones that answer, with their answer. The functional ID
    0x7DF and the answer IDs 0x7E8-0x7EF are skipped. Takes about ``len(ids) * timeout`` seconds
    when nothing answers. ``core.carscan`` does the whole job (29-bit, names, codes)."""
    found = []
    for rid in ids:
        if rid == 0x7DF or rid in range(0x7E8, 0x7F0) or rid + RESPONSE_OFFSET > 0x7FF:
            continue
        if progress:
            progress(rid)
        reply = probe(session, Target(rid, rid + RESPONSE_OFFSET), timeout)
        if reply:
            found.append((rid, reply))
    return found
