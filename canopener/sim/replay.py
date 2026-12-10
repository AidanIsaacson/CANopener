"""A recorded machine that answers back: replay a capture, and answer SDO reads with what the real
nodes answered in it.

For testing Auto (``core.auto``) against machines we've actually been on, without the machine.
``ReplayMachine(frames)`` takes a capture's frames (``can.logfile.read_log``); ``feed_into(session,
secs)`` puts the first seconds of the traffic into a ``Session`` the way it would have been heard,
and the backend (``backend()``, a ``CanBackend``) answers what's sent to it:

* an SDO read of an object a node answered in the capture gets that answer (the value is taken
  from the capture's own SDO exchanges, so only a capture with an SDO session has any);
* a read a node refused in the capture gets the same refusal (its abort code);
* any other read, to a node that answered *something* in the capture, gets "object does not exist"
  (abort 0x06020000). That's a stand-in: the real node may well have the object;
* a node that never answered anything stays silent, as do the J1939 requests.

Nothing is made up beyond that stand-in, and the docstrings of tests that use it say which capture
they replay.
"""

import queue
import threading
import time

from ..can.backends import CanBackend
from ..can.frame import CanFrame
from ..canopen import cob, sdo
from ..canopen.sniffer import CanopenSniffer

NOT_THERE = 0x06020000


class ReplayMachine:
    def __init__(self, frames: list[CanFrame]):
        self.frames = [f for f in frames if not f.error]
        sniff = CanopenSniffer()
        answering = {f.can_id - cob.SDO_TX for f in self.frames
                     if not f.extended and cob.classify(f.can_id)[0] == "sdo_tx"}
        for n in answering:     # the sniffer keeps a node's SDO values only once the node is confirmed
            sniff.feed(cob.HEARTBEAT + n, b"\x05", self.frames[0].timestamp if self.frames else 0.0)
        for f in self.frames:
            if not f.extended:
                sniff.feed(f.can_id, bytes(f.data), f.timestamp)
        # node -> {(index, sub): value} for every object it answered in the capture
        self.answers: dict[int, dict[tuple[int, int], bytes]] = {
            n: dict(info.od) for n, info in sniff.nodes.items() if info.od}
        # node -> {(index, sub): abort code} for every read it refused
        self.refusals: dict[int, dict[tuple[int, int], int]] = {
            n: dict(info.aborts) for n, info in sniff.nodes.items()}

    def feed_into(self, session, secs: float = 5.0, answers: bool = False) -> int:
        """The first ``secs`` seconds of the capture's own traffic (not its SDO exchanges), fed to
        ``session`` as if just heard. ``answers``: its nodes' SDO answers too, for a machine with no
        heartbeats, where its own display reading a node is what shows it's CANopen. Returns the
        frames fed."""
        if not self.frames:
            return 0
        t0, now, n = self.frames[0].timestamp, time.time(), 0
        for f in self.frames:
            if f.timestamp - t0 > secs:
                break
            kind, _node = cob.classify(f.can_id) if not f.extended else (None, 0)
            if kind == "sdo_rx" or kind == "sdo_tx" and not answers:
                continue
            session.feed(CanFrame(f.can_id, bytes(f.data), extended=f.extended,
                                  timestamp=now - secs + (f.timestamp - t0)))
            n += 1
        return n

    def backend(self) -> "ReplayBackend":
        return ReplayBackend(self)


class ReplayBackend(CanBackend):
    kind = "replay"
    can_transmit = True

    def __init__(self, machine: ReplayMachine, channel: str = "replay"):
        super().__init__(channel)
        self.machine = machine
        self.sent: list[CanFrame] = []
        self._q: queue.Queue = queue.Queue()
        self._uploads: dict[int, list[bytes]] = {}
        self._lock = threading.Lock()

    def open(self):
        pass

    def close(self):
        pass

    def recv(self) -> CanFrame | None:
        try:
            return self._q.get(timeout=0.05)
        except queue.Empty:
            return None

    def send(self, frame: CanFrame):
        with self._lock:
            self.sent.append(frame)
        if frame.extended:
            return
        kind, node = cob.classify(frame.can_id)
        if kind != "sdo_rx" or node not in self.machine.answers:
            return
        f = sdo.parse(bytes(frame.data), from_node=False)
        if f is None:
            return
        reply = lambda d: self._q.put(CanFrame(cob.SDO_TX + node, d, extended=False,    # noqa: E731
                                                    timestamp=time.time()))
        if f.kind == "upload":
            value = self.machine.answers[node].get((f.index, f.sub))
            if value is None:
                why = self.machine.refusals.get(node, {}).get((f.index, f.sub), NOT_THERE)
                reply(sdo.abort_answer(f.index, f.sub, why))
                return
            frames = sdo.upload_answer(f.index, f.sub, value)
            self._uploads[node] = frames[1:]
            reply(frames[0])
        elif f.kind == "upload_segment" and self._uploads.get(node):
            reply(self._uploads[node].pop(0))
