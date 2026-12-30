"""Follow CANopen traffic in a stream of 11-bit CAN frames, live or from a log, without sending.

From the frames alone: which nodes are there, each
node's NMT state and heartbeat period, EMCY errors (active ones, and the history), NMT commands
the master sent, what each node's PDOs carry, and any object values read over SDO by us or by
another tool (identity, names, versions, error history). Pure protocol: no app imports. Not
thread-safe on its own: the ``Session`` feeds it under its lock.

A node counts as present only once it confirms itself with a heartbeat / boot-up (CiA 301 nodes
must send one, or answer node guarding on the same ID) or an SDO answer. Plenty of machines use
plain 11-bit IDs that merely fall in CANopen's ranges (0x181, 0x201 ...); those never become
"nodes". What an unconfirmed node ID sent just before is kept briefly and replayed once it's
confirmed, so an EMCY right before the first heartbeat isn't lost.
"""

from collections import deque
from dataclasses import dataclass, field

from . import cob, emcy, nmt, sdo


@dataclass
class CobStats:
    count: int = 0
    first: float = 0.0
    last: float = 0.0
    period: float = 0.0         # smoothed seconds between frames
    data: bytes = b""

    def seen(self, t: float, data: bytes):
        if self.count:
            dt = t - self.last
            self.period = dt if not self.period else self.period * 0.9 + dt * 0.1
        else:
            self.first = t
        self.count += 1
        self.last = t
        self.data = data


@dataclass
class EmcyEvent:
    t: float
    node: int
    emcy: emcy.Emcy


@dataclass
class NodeInfo:
    node: int
    first_seen: float = 0.0
    last_seen: float = 0.0
    frames: int = 0
    state: int | None = None
    state_t: float = 0.0
    heartbeat: CobStats = field(default_factory=CobStats)
    boots: int = 0                      # boot-up messages seen (restarts)
    cobs: dict[int, CobStats] = field(default_factory=dict)      # every COB-ID to / from it
    active: dict[int, EmcyEvent] = field(default_factory=dict)  # EMCY code -> latest, since the last reset
    register: int = 0                   # error register from the latest EMCY
    od: dict[tuple[int, int], bytes] = field(default_factory=dict)  # values read over SDO
    od_t: dict[tuple[int, int], float] = field(default_factory=dict)        # when each was answered last
    aborts: dict[tuple[int, int], int] = field(default_factory=dict)  # reads the node refused
    alarms_only: bool = False           # known only from its emergency messages (no heartbeat, no answer yet)

    @property
    def state_text(self) -> str:
        return nmt.state_name(self.state)

    @property
    def heartbeat_ms(self) -> int | None:
        return round(self.heartbeat.period * 1000) if self.heartbeat.count > 1 else None

    def value(self, index: int, sub: int = 0) -> bytes | None:
        return self.od.get((index, sub))

    def copy(self) -> "NodeInfo":
        return NodeInfo(self.node, self.first_seen, self.last_seen, self.frames, self.state, self.state_t,
                        CobStats(**vars(self.heartbeat)), self.boots,
                        {k: CobStats(**vars(v)) for k, v in self.cobs.items()}, dict(self.active),
                        self.register, dict(self.od), dict(self.od_t), dict(self.aborts), self.alarms_only)


ALARM_WAIT = 2.0        # seconds without another before an unconfirmed node's emergency message is believed
ALARM_BURST = 8         # more than this many in that time isn't a module reporting faults
TALKS = 3               # questions answered between two modules that show a bus is CANopen
SDO_ANSWERS = frozenset({0x41, 0x42, 0x43, 0x47, 0x4B, 0x4F, 0x80})


class _Upload:
    __slots__ = ("index", "sub", "buf", "size")

    def __init__(self, index, sub, size):
        self.index, self.sub, self.buf, self.size = index, sub, bytearray(), size


class CanopenSniffer:
    def __init__(self, history: int = 2000):
        self.nodes: dict[int, NodeInfo] = {}
        self.emcy_log: deque[EmcyEvent] = deque(maxlen=history)
        self.events: deque[tuple[float, str]] = deque(maxlen=history)     # boot-ups, NMT, state changes
        self.orders: deque[tuple[float, int, int]] = deque(maxlen=400)     # NMT orders heard: when, which, to whom
        self.sync = CobStats()
        self.frames = 0                 # frames that were CANopen
        self._uploads: dict[int, _Upload] = {}
        self._waiting: dict[int, deque] = {}        # unconfirmed node -> recent (can_id, data, t)
        self._alarms: dict[int, deque] = {}         # unconfirmed node -> its emergency messages, kept apart
        self._alarms_due = 0.0                      # when the oldest of those may be believed
        self._streams: set[int] = set()             # unconfirmed nodes whose "emergencies" never stop: not alarms
        self.proof = ""                 # why this bus is CANopen when no node has shown it by itself, in words
        self._asked: dict[tuple[int, int], tuple[int, float]] = {}      # (index, sub) -> (ID that asked, when)
        self._talks: dict[tuple[int, int], int] = {}        # (asking ID, answering ID) -> exchanges heard
        self._pending: dict[int, tuple[int, int]] = {}      # node -> (index, sub) a request asked for

    # ------------------------------------------------------------------
    def _node(self, n: int, t: float) -> NodeInfo:
        info = self.nodes.get(n)
        if info is None:
            info = self.nodes[n] = NodeInfo(n, first_seen=t)
        return info

    def feed(self, can_id: int, data: bytes, t: float) -> str | None:
        """Take one 11-bit frame. Returns its kind ("heartbeat", "tpdo1", "emcy" ...) or None if
        it isn't CANopen. Frames that only look like it by ID (OBD-II answers on 0x7E8 sit in the
        heartbeat range) are checked by content."""
        kind, n = cob.classify(can_id)
        data = bytes(data)
        if len(data) == 8 and not self.proof:
            self._overhear(can_id, data, t)
        if self._alarms and t >= self._alarms_due:
            self._believe_alarms(t)
        if kind is None:
            return None
        if kind == "emcy" and n not in self.nodes and len(data) == 8 and not self.proof:
            return self._hold_alarm(n, can_id, data, t)
        confirms = kind == "heartbeat" and nmt.parse_heartbeat(data) is not None or \
            kind == "sdo_tx" and len(data) == 8 and sdo.parse(data, True) is not None
        if n and n not in self.nodes and kind not in ("nmt", "sync", "time", "lss"):
            if not confirms and not (kind == "emcy" and self.proof):
                q = self._waiting.setdefault(n, deque(maxlen=64))
                q.append((can_id, data, t))
                return None
            self._confirm(n, t)
        if kind == "heartbeat":
            state = nmt.parse_heartbeat(data)
            if state is None:
                return None
            node = self._node(n, t)
            node.heartbeat.seen(t, data)
            if state == nmt.BOOT_UP:
                node.boots += 1
                node.heartbeat = CobStats()             # a restart: its period starts again
                self.events.append((t, f"node {n:02X} booted"))
            elif node.state is not None and state != node.state:
                self.events.append((t, f"node {n:02X} now {nmt.state_name(state)}"))
            if state != node.state:
                node.state_t = t
            node.state = state
        elif kind == "nmt":
            cmd = nmt.parse_command(data)
            if cmd is None:
                return None
            who = "every node" if cmd[1] == 0 else f"node {cmd[1]:02X}"
            last = self.orders[-1] if self.orders else None
            if last is None or last[1:] != cmd or t - last[0] > 1.0:        # (not each one of a flood)
                self.events.append((t, f"NMT {nmt.COMMANDS[cmd[0]][0]} to {who}"))
            self.orders.append((t, *cmd))
            self.frames += 1
            return kind
        elif kind == "sync":
            if len(data) > 1:
                return None
            self.sync.seen(t, data)
            self.frames += 1
            return kind
        elif kind in ("time", "lss"):
            self.frames += 1
            return kind
        elif kind == "emcy":
            ev = emcy.decode(data)
            if ev is None or len(data) != 8:
                return None
            node = self._node(n, t)
            e = EmcyEvent(t, n, ev)
            self.emcy_log.append(e)
            node.register = ev.register
            if ev.reset:
                node.active.clear()
            else:
                node.active[ev.code] = e
        elif kind in ("sdo_tx", "sdo_rx"):
            if len(data) != 8:
                return None
            self._sdo(n, kind == "sdo_tx", data, t)
        node = self._node(n, t)
        if confirms:
            node.alarms_only = False
        node.frames += 1
        node.last_seen = t
        st = node.cobs.get(can_id)
        if st is None:
            st = node.cobs[can_id] = CobStats()
        st.seen(t, data)
        self.frames += 1
        return kind

    def _confirm(self, n: int, t: float):
        """A node shown to be there: take in what it said while that wasn't clear yet."""
        self._node(n, t)
        for args in sorted([*self._waiting.pop(n, ()), *self._alarms.pop(n, ())], key=lambda a: a[2]):
            self.feed(*args)

    def _hold_alarm(self, n: int, can_id: int, data: bytes, t: float) -> None:
        """An emergency message from a node nothing has confirmed. On a bus that isn't CANopen the ID may
        carry anything, so it waits: a real one comes now and then, with an error code and the "there is an
        error" bit; other traffic comes all the time. It must never be lost: it's a fault code."""
        if n in self._streams:
            return
        q = self._alarms.setdefault(n, deque(maxlen=64))
        q.append((can_id, data, t))
        self._alarms_due = min(self._alarms_due, t + ALARM_WAIT) if len(self._alarms) > 1 or len(q) > 1 \
            else t + ALARM_WAIT

    def _believe_alarms(self, t: float):
        self._alarms_due = t + ALARM_WAIT
        for n, q in list(self._alarms.items()):
            recent = [d for _i, d, at in q if q[-1][2] - at <= ALARM_WAIT]
            if len(recent) > ALARM_BURST:
                self._streams.add(n)                        # it never stops: not an emergency
                del self._alarms[n]
                continue
            if t - q[-1][2] < ALARM_WAIT:
                self._alarms_due = min(self._alarms_due, q[-1][2] + ALARM_WAIT)
                continue
            said = [emcy.decode(d) for _i, d, _t in q]
            if all(e.reset or (e.code >= 0x1000 and e.register & 1) for e in said) and not all(e.reset for e in said):
                self._node(n, q[0][2]).alarms_only = True
                self._confirm(n, t)
            else:
                del self._alarms[n]

    def _overhear(self, can_id: int, data: bytes, t: float):
        """Modules asking each other for objects by number, on whatever IDs their maker chose (a Hyster's
        6A3 and 683): the question and its answer name the same object. Nothing but CANopen does that, so a
        few such exchanges show what the bus is, with no heartbeat on it."""
        where = data[1] | data[2] << 8, data[3]
        if data[0] == 0x40 and not any(data[4:]) and where[0] >= 0x1000:
            if len(self._asked) > 64:
                self._asked.clear()
            self._asked[where] = (can_id, t)
        elif data[0] in SDO_ANSWERS and where in self._asked:
            asker, at = self._asked.pop(where)
            if asker != can_id and 0 <= t - at <= 0.25:
                pair = (asker, can_id)
                self._talks[pair] = self._talks.get(pair, 0) + 1
                if self._talks[pair] >= TALKS:
                    self.proof = f"its modules read each other's objects ({asker:03X} asks, {can_id:03X} answers)"
                    self._asked.clear()
                    for n in list(self._alarms):
                        self._confirm(n, t)

    def _sdo(self, n: int, from_node: bool, data: bytes, t: float = 0.0):
        f = sdo.parse(data, from_node)
        if f is None:
            return
        if not from_node:
            if f.kind == "upload":
                self._pending[n] = (f.index, f.sub)
            return
        node = self.nodes.get(n) or self._node(n, 0.0)
        if f.kind == "abort":
            node.aborts[(f.index, f.sub)] = f.abort_code
            self._uploads.pop(n, None)
        elif f.kind == "upload":
            if f.expedited:
                node.od[(f.index, f.sub)] = f.data
                node.od_t[(f.index, f.sub)] = t
                node.aborts.pop((f.index, f.sub), None)
            else:
                self._uploads[n] = _Upload(f.index, f.sub, f.size)
        elif f.kind == "upload_segment":
            up = self._uploads.get(n)
            if up is None:
                return
            up.buf += f.data
            if f.last:
                node.od[(up.index, up.sub)] = bytes(up.buf[:up.size] if up.size else up.buf)
                node.od_t[(up.index, up.sub)] = t
                node.aborts.pop((up.index, up.sub), None)
                del self._uploads[n]

    # ------------------------------------------------------------------
    def node_list(self) -> list[NodeInfo]:
        return [self.nodes[n].copy() for n in sorted(self.nodes)]

    def active_errors(self) -> list[EmcyEvent]:
        """Every node's EMCY codes that haven't been reset yet, oldest first."""
        out = [e for info in self.nodes.values() for e in info.active.values()]
        return sorted(out, key=lambda e: e.t)

    def emcy_since(self, t0: float) -> list[EmcyEvent]:
        return [e for e in self.emcy_log if e.t >= t0]
