"""CANopen on a CANopener ``Session``: reading nodes over SDO, the confirm-first commands, and the
glue that lets the J1939 screens show CANopen too (sources, fault codes, node info).

Reads (SDO upload) are like J1939 Requests: they only ask, and they're refused in listen-only.
The commands that change a node are an NMT command (start / stop / reset) and clearing a node's
error history (the device's documented clear where the device library has one, else writing 0 to
object 0x1003 sub 0, the CiA 301 way); front-ends say what each changes and ask first. The
``Session`` itself follows all CANopen traffic passively (``session.canopen``), including the
answers to these reads, so whatever is read here also shows up in the node's info without being
passed around.
"""

import queue
import threading
import time
from dataclasses import dataclass

from .. import canopen
from ..can.frame import CanFrame
from ..canopen import cob, emcy, nmt, objects, pdo, sdo
from ..canopen.sdo import SdoAbort, SdoError
from ..j1939.addresses import sa_name
from . import devices, manners

__all__ = ["CanopenClient", "SdoAbort", "SdoError", "CanopenCode", "codes", "source_name", "node_src", "id_src"]

# Front-ends key rows by a "source" int: a J1939 address (0-255), a CANopen node, or an 11-bit ID.
NODE_SRC = 0x10000
ID_SRC = 0x20000


def node_src(node: int) -> int:
    return NODE_SRC + node


def id_src(can_id: int) -> int:
    """The source for an 11-bit ID: its node if it's a predefined CANopen ID, else the ID."""
    node = cob.node_of(can_id)
    return node_src(node) if node else ID_SRC + can_id


def is_node(src: int) -> bool:
    return NODE_SRC <= src < ID_SRC


def source_name(src: int, with_hex: bool = True) -> str:
    """'27 Machine controller', 'Node 05 Traction controller' or 'ID 1A3'."""
    if src >= ID_SRC:
        return f"ID {src - ID_SRC:03X}"
    if src >= NODE_SRC:
        return canopen.node_name(src - NODE_SRC, with_hex)
    return sa_name(src, with_hex=with_hex)


def warning_nmt(command: int, node: int) -> str:
    """The confirmation text for an NMT command."""
    label, what = nmt.COMMANDS[command]
    who = "EVERY node on the bus" if node == nmt.ALL_NODES else canopen.node_name(node)
    return (f"Send NMT '{label}' to {who}?\n\nThis changes the machine: {what}. Only do this with the "
            "machine safe (parked, wheels chocked, nothing moving), because a controller that stops or "
            "restarts can drop out of drive or release outputs.")


def warning_clear(node: int, device=None) -> str:
    """The confirmation text for ``clear_error_history``: what it writes, for the node's device
    (``device``, else the one it's assigned)."""
    d = device if device is not None else devices.assigned(node)
    how = d.clear_by if d is not None else None
    if how is not None:
        steps = " then ".join(str(v) for v in how.values)
        method = (f"This sets its clear command ({_clear_label(how)}) to {steps}, {how.known}; if that's refused "
                  "or leaves entries, it writes 0 to object 1003 sub 0, the "
                  "standard CANopen way.")
    else:
        method = "This writes 0 to its pre-defined error field (object 1003 sub 0), the standard CANopen way."
    return (f"Clear the stored error history of {canopen.node_name(node)}?\n\n{method} The history is "
            "gone afterwards: note or save the codes first. Active errors come back if their cause "
            "is still there.")


def others_asking(session, nodes=None) -> str:
    """What to know before clearing codes when somebody else on the bus is asking these nodes too, or ""."""
    busy = [n for n in manners.of(session).others() if nodes is None or n in nodes] if session is not None else []
    if not busy:
        return ""
    return (f"Something else on this machine keeps asking {canopen.node_name(busy[0])} for data: often a telematics "
            "box. Unplug it first. On a pallet truck we recorded, clearing with it plugged in jammed the bus, and the "
            "truck wouldn't drive until the key had been off and on.")


JAM_ORDERS, JAM_SECONDS = 20, 3.0


def jam(session) -> str:
    """The bus is being flooded with orders to every module (NMT): what it means and what to do, or "". Seen on
    a pallet truck after its codes were cleared: "go pre-operational" 60 times a second, so nothing ran."""
    if session is None:
        return ""
    with session.lock:
        orders = list(session.canopen.orders)
        now = max((n.last_seen for n in session.canopen.nodes.values()), default=0.0)
    recent = [cmd for t, cmd, _node in orders if now - t < JAM_SECONDS]
    if len(recent) < JAM_ORDERS or recent[-1] == nmt.START:
        return ""
    label = nmt.COMMANDS[recent[-1]][0]
    return (f"The bus is jammed: something keeps ordering the modules to '{label}', "
            f"{len(recent) / JAM_SECONDS:.0f} times a second, so the machine can't run. Turn the key off, unplug the "
            "telematics box if it has one, and turn the key back on.")


def warning_clear_nodes(nodes: list[int], session=None) -> str:
    """``warning_clear`` for several nodes at once: the first one's text, then the others, each
    with its own method where its device documents one."""
    text = warning_clear(nodes[0])
    if (somebody := others_asking(session, nodes)):
        text = f"{somebody}\n\n{text}"
    rest = nodes[1:]
    if rest:
        text += "\n\n(The same for nodes " + ", ".join(f"{n:02X}" for n in rest) + ".)"
    first = devices.assigned(nodes[0])
    for n in rest:
        d = devices.assigned(n)
        if d is not None and d.clear_by is not None and d is not first:
            text += (f"\nNode {n:02X} ({d.name}): its clear command ({_clear_label(d.clear_by)}) first, "
                     "then object 1003 if needed.")
    return text


def _clear_label(how) -> str:
    return f"{how.name}, object {how.place}" if how.name else f"object {how.place}"


# SDO aborts that mean "wrong number of bytes": the clear tries the next size
_WRONG_SIZE = (0x06070010, 0x06070012, 0x06070013)


NO_SUCH_SUB = 0x06090011        # SDO abort: the object is there, that sub-index isn't


class CanopenClient:
    """SDO reads (expedited and segmented), error history, node discovery, and the two
    confirm-first commands. One request at a time; answers come from a Session listener."""

    def __init__(self, session, timeout: float = 1.0):
        self.session = session
        self.timeout = timeout
        # one question at a time on this bus, whichever client asks (Live data, a codes read, Auto)
        self._lock = session.__dict__.setdefault("_sdo_lock", threading.Lock()) if session is not None \
            else threading.Lock()
        self._rx: queue.Queue = queue.Queue()
        self._want: set[int] = set()
        self.manners = manners.of(session)
        self.no_history: set[int] = set()       # nodes that said they keep no list of errors
        session.add_listener(self._on_frame)

    def close(self):
        self.session.remove_listener(self._on_frame)

    @property
    def available(self) -> bool:
        return self.session is not None and not self.session.listen_only

    def _on_frame(self, fr: CanFrame):
        if not fr.extended and fr.can_id in self._want:
            self._rx.put((fr.can_id, bytes(fr.data)))

    def _send(self, can_id: int, data: bytes):
        if not self.session.send_frame(CanFrame(can_id, data, extended=False)):
            raise SdoError("could not send (listen-only, or the bus refused it)")

    def _answer(self, node: int, deadline: float, about: tuple[int, int] | None = None) -> sdo.SdoFrame:
        """The node's next answer. ``about``: the object asked for. An answer naming another one is somebody
        else's (everybody hears them), or a stuck sender's: ours is still to come."""
        while True:
            left = deadline - time.time()
            if left <= 0:
                raise SdoError(f"no answer from node {node:02X}")
            try:
                can_id, data = self._rx.get(timeout=left)
            except queue.Empty:
                continue
            if can_id == cob.SDO_TX + node:
                f = sdo.parse(data, from_node=True)
                if f is not None and (about is None or f.kind.endswith("segment") or (f.index, f.sub) == about):
                    return f

    def _begin(self, node: int):
        if not self.available:
            raise SdoError("CANopen reads need to transmit; not available in listen-only")
        if not 1 <= node <= 127:
            raise SdoError("node must be 1-127")
        while not self._rx.empty():
            self._rx.get_nowait()
        self._want = {cob.SDO_TX + node}

    def upload(self, node: int, index: int, sub: int = 0) -> bytes:
        """Read object ``index`` / ``sub`` from ``node``. Raises ``SdoAbort`` if the node refuses,
        ``SdoError`` on timeout or a protocol mix-up."""
        with self._lock:
            self._begin(node)
            try:
                self.manners.wait(node)
                self._send(cob.SDO_RX + node, sdo.upload_request(index, sub))
                f = self._answer(node, time.time() + self.timeout, (index, sub))
                if f.kind == "abort":
                    raise SdoAbort(f.abort_code, index, sub)
                if f.kind != "upload" or (f.index, f.sub) != (index, sub):
                    raise SdoError(f"unexpected answer to {index:04X}.{sub}")
                if f.expedited:
                    return f.data
                buf, toggle = bytearray(), 0
                for _ in range(4096):          # 28 KB: far beyond any object we read
                    self._send(cob.SDO_RX + node, sdo.segment_request(toggle))
                    seg = self._answer(node, time.time() + self.timeout)
                    if seg.kind == "abort":
                        raise SdoAbort(seg.abort_code, index, sub)
                    if seg.kind != "upload_segment" or seg.toggle != toggle:
                        self._send(cob.SDO_RX + node, sdo.abort_request(index, sub, 0x05030000))
                        raise SdoError(f"segment out of step reading {index:04X}.{sub}")
                    buf += seg.data
                    if seg.last:
                        return bytes(buf[:f.size] if f.size else buf)
                    toggle ^= 1
                raise SdoError(f"{index:04X}.{sub} is too long")
            finally:
                self._want = set()

    def _download_expedited(self, node: int, index: int, sub: int, value: bytes):
        """Write up to 4 bytes. Used only by ``clear_error_history`` (behind a confirmation)."""
        with self._lock:
            self._begin(node)
            try:
                n = 4 - len(value)
                cmd = bytes([sdo.CCS_INITIATE_DOWNLOAD << 5 | n << 2 | 0x03])
                self.manners.wait(node)
                self._send(cob.SDO_RX + node, cmd + bytes([index & 0xFF, index >> 8, sub]) + value.ljust(4, b"\0"))
                f = self._answer(node, time.time() + self.timeout, (index, sub))
                if f.kind == "abort":
                    raise SdoAbort(f.abort_code, index, sub)
                if f.kind != "download":
                    raise SdoError(f"unexpected answer writing {index:04X}.{sub}")
            finally:
                self._want = set()

    # --- reads ---------------------------------------------------------------------------------
    INFO = [(objects.DEVICE_TYPE, 0), (objects.DEVICE_NAME, 0), (objects.HARDWARE_VERSION, 0),
            (objects.SOFTWARE_VERSION, 0), (objects.IDENTITY, 1), (objects.IDENTITY, 2),
            (objects.IDENTITY, 3), (objects.IDENTITY, 4), (objects.ERROR_REGISTER, 0),
            (objects.HEARTBEAT_TIME, 0)]

    def read_identity(self, node: int, index: int, sub: int = 0) -> bytes:
        """``upload``, for an ``INFO`` object. Some nodes keep their name and versions as arrays:
        sub 0 is refused with "sub-index does not exist" and the text is at sub 1 (Zapi's on a
        Hyster R30XM3, whose own display asks for sub 1), so that's asked next."""
        try:
            return self.upload(node, index, sub)
        except SdoAbort as e:
            if index in objects.TEXT_OBJECTS and sub == 0 and e.code == NO_SUCH_SUB:
                return self.upload(node, index, 1)
            raise

    def node_info(self, node: int) -> list[tuple[str, str]]:
        """(label, text) for the standard identity objects the node has; ones it refuses are
        left out. Raises ``SdoError`` only if it doesn't answer at all."""
        out, answered = [], False
        for index, sub in self.INFO:
            try:
                v = self.read_identity(node, index, sub)
            except SdoAbort:
                answered = True
                continue
            except SdoError:
                if not answered:
                    raise
                continue
            answered = True
            out.append((objects.name(index, sub), objects.show(index, sub, v)))
        return out

    def read_tpdos(self, node: int, limit: int = 8) -> list[pdo.Pdo]:
        """Ask ``node`` what it packs into each transmit PDO (objects 0x1800.. / 0x1A00..). Reads
        only. Stops at the first PDO the node doesn't have; a node with no readable mapping gives
        an empty list."""
        return self.read_pdos(node, transmit=True, limit=limit, stop_at_gap=True)

    def read_rpdos(self, node: int, limit: int = 8) -> list[pdo.Pdo]:
        """The same for what ``node`` receives (objects 0x1400.. / 0x1600..): which IDs it
        listens to, and which of its objects each fills. Reads only."""
        return self.read_pdos(node, transmit=False, limit=limit)

    def read_pdos(self, node: int, transmit: bool = True, limit: int = 8, stop_at_gap: bool = False,
                  gaps: int = 2) -> list[pdo.Pdo]:
        """Read PDO configurations 1..``limit``. A PDO the node doesn't have (an abort) is
        skipped; reading stops after ``gaps`` missing ones in a row (or the first, with
        ``stop_at_gap``), since devices number their PDOs from 1 but some leave holes."""
        comm, mapping = (pdo.TPDO_COMM, pdo.TPDO_MAP) if transmit else (pdo.RPDO_COMM, pdo.RPDO_MAP)
        out, missing = [], 0
        for n in range(limit):
            try:
                cob_id = objects.as_uint(self.upload(node, comm + n, 1))
            except SdoAbort:
                missing += 1
                if stop_at_gap or missing >= gaps:
                    break
                continue
            missing = 0
            try:
                count = objects.as_uint(self.upload(node, mapping + n, 0))
                mapped = tuple(pdo.Mapped.from_value(objects.as_uint(self.upload(node, mapping + n, i)))
                               for i in range(1, min(count, 64) + 1))
            except SdoAbort:
                mapped = ()                 # the ID is readable but the mapping isn't: still worth knowing
            out.append(pdo.Pdo(n + 1, cob_id, mapped, transmit=transmit))
        return out

    def error_history(self, node: int) -> list[int]:
        """The node's stored errors (object 0x1003), newest first, as 32-bit values (low 16 bits
        = the EMCY error code, high 16 = manufacturer extra). Empty if it has no history object, and then
        it's in ``no_history``: that isn't the same as "no errors". A device that keeps its log in another
        object (``devices.Device.log``) is asked for that one: its own entries, as ``log_entry`` has them."""
        d = devices.assigned(node)
        where = d.log if d is not None and d.log else objects.ERROR_HISTORY
        self.no_history.discard(node)
        try:
            count = self.upload(node, where, 0)
        except SdoAbort:
            self.no_history.add(node)
            return []
        out = []
        for sub in range(1, min(count[0] if count else 0, 254) + 1):
            try:
                out.append(objects.as_uint(self.upload(node, where, sub)))
            except SdoAbort:
                break
        if where == objects.ERROR_HISTORY:
            return out
        return [v for v, n in map(log_entry, out) if n in (node, 0)]

    def find_nodes(self, listen: float = 0.6) -> list[int]:
        """Ask every node ID (1-127) for its device type, to find nodes that don't send heartbeats.
        Read-only: 127 SDO reads, paced. Returns the node IDs that answered."""
        if not self.available:
            raise SdoError("finding nodes needs to transmit; not available in listen-only")
        with self._lock:
            while not self._rx.empty():
                self._rx.get_nowait()
            self._want = {cob.SDO_TX + n for n in range(1, 128)}
            try:
                for n in range(1, 128):
                    self._send(cob.SDO_RX + n, sdo.upload_request(objects.DEVICE_TYPE, 0))
                    time.sleep(0.002)
                found, deadline = set(), time.time() + listen
                while time.time() < deadline:
                    try:
                        can_id, _ = self._rx.get(timeout=max(0.0, deadline - time.time()))
                    except queue.Empty:
                        break
                    found.add(can_id - cob.SDO_TX)
                return sorted(found)
            finally:
                self._want = set()

    # --- commands (front-ends confirm first) ---------------------------------------------------
    def nmt(self, command: int, node: int = nmt.ALL_NODES):
        """Send an NMT command. Changes the machine: confirm first (``warning_nmt``)."""
        if not self.available:
            raise SdoError("NMT commands need to transmit; not available in listen-only")
        can_id, data = nmt.command_frame(command, node)
        self._send(can_id, data)

    def clear_error_history(self, node: int, device=None) -> str:
        """Clear the node's fault history. Changes the machine: confirm first (``warning_clear``).

        The device's documented clear comes first, where the device library has one (``clear_by``:
        e.g. the Curtis F4-A's 0x20F0 sub 1, 0 then 1); 0x1003 is read back after it. The CiA 301
        write (0 to 0x1003 sub 0) follows when there's no documented clear, it was refused, or it
        left entries. Returns what was done, in words ("cleared (object 1003)"); raises
        ``SdoError`` when nothing worked. ``device`` defaults to the one the node is assigned (by
        Auto or a profile), the same one ``warning_clear`` describes: pass it to both otherwise."""
        d = device if device is not None else devices.assigned(node)
        how = d.clear_by if d is not None else None
        note = ""
        if how is not None:
            label = _clear_label(how)
            try:
                self._write_values(node, how)
            except SdoError as e:
                note = f"{label} refused ({e})"
            else:
                time.sleep(0.2)
                left = self._history_count(node)
                if left == 0:
                    return f"cleared ({label})"
                if left is None:        # no 0x1003, or no answer: can't tell
                    return f"{label} written (the history couldn't be read back to check)"
                note = f"{label} written, but {left} entries were left"
                if d.log:               # 0x1003 isn't its log: what's there came back by itself
                    return f"{note}: a fault that's still there comes straight back"
        try:
            self._download_expedited(node, objects.ERROR_HISTORY, 0, b"\x00")
        except SdoError as e:
            if note:
                raise SdoError(f"{note}; object 1003 refused too ({e})") from e
            raise
        return "cleared (object 1003)" + (f"; {note}" if note else "")

    def identify_device(self, node: int):
        """The device library's entry for a node, from its identity (0x1018 vendor and product,
        0x1008 name, 0x1009 hardware version, as Auto reads them), or None. Reads only."""
        def read(index, sub=0):
            try:
                return self.upload(node, index, sub)
            except SdoError:
                return b""
        vendor = objects.as_uint(v) if (v := read(objects.IDENTITY, 1)) else None
        product = objects.as_uint(p) if (p := read(objects.IDENTITY, 2)) else None
        name = objects.as_text(read(objects.DEVICE_NAME)).strip()
        hardware = objects.as_text(read(objects.HARDWARE_VERSION)).strip()
        return devices.library().match(vendor or None, product, name, hardware)[0]

    def _history_count(self, node: int) -> int | None:
        """How many entries its fault log has (0x1003 sub 0, or its own object's), None if it can't be read."""
        d = devices.assigned(node)
        try:
            raw = self.upload(node, d.log if d is not None and d.log else objects.ERROR_HISTORY, 0)
        except SdoError:
            return None
        return raw[0] if raw else 0

    def _write_values(self, node: int, how):
        """Write each of ``how.values`` to its object, in its own size: as the file says, else as long as
        the object reads, else 2, 1 or 4 bytes, whichever the node takes (it says when the size is wrong)."""
        sizes = [how.size] if how.size else []
        if not sizes:
            try:
                n = len(self.upload(node, how.index, how.sub))
                sizes = [n] if 1 <= n <= 4 else []
            except SdoError:
                pass
        sizes = sizes or [2, 1, 4]
        for i, size in enumerate(sizes):
            try:
                for v in how.values:
                    raw = (v & (1 << 8 * size) - 1).to_bytes(size, "little")
                    self._download_expedited(node, how.index, how.sub, raw)
                return
            except SdoAbort as e:
                if e.code not in _WRONG_SIZE or i == len(sizes) - 1:
                    raise


# --- fault codes, shaped for the Fault Codes screen ------------------------------------------------

def log_entry(value: int) -> tuple[int, int]:
    """(as a 0x1003 entry, the node) for an entry of a fault log that isn't 0x1003 (``devices.Device.log``): the
    alarm number in both halves, as a Zapi's own 0x1003 has it, with no count (it doesn't say)."""
    number = value & 0xFFFF
    return number | (number & 0xFF) << 16, value >> 16 & 0xFF


@dataclass
class CanopenCode:
    """A CANopen error as a fault-code row: an active EMCY, or an entry of the stored history."""
    status: str                 # "Active", "Stored" or "Cleared" (an EMCY since reset)
    node: int
    code: int                   # EMCY error code
    register: int | None = None
    extra: bytes = b""          # manufacturer bytes (EMCY) / high 16 bits (history)
    first: float = 0.0
    last: float = 0.0
    seen: int = 1
    entries: int = 1            # how many history entries this row stands for (the same alarm, stored again)
    times: int = 0              # how often the node says it happened (its own count), 0 = it doesn't say
    earlier: bool = False       # read before: the node doesn't answer now
    alarm: bool = False         # broadcast as the maker's alarm number, with no EMCY (``devices.AlarmAt``)
    about: int = 0              # the node it says it's about, when it says
    own_log: str = ""           # an active fault in the machine maker's numbers: the controller's own latest alarm

    @property
    def src(self) -> int:
        return node_src(self.node)

    @property
    def text(self) -> str:
        text = canopen.fault_text(self.node, self.code, self._stored_extra)
        return f"{text} (about {canopen.node_name(self.about)})" if self.about else text

    @property
    def _stored_extra(self) -> int | None:
        return int.from_bytes(self.extra, "little") if self.status == "Stored" or self.alarm else None

    @property
    def machine_log(self) -> bool:
        """An entry of the machine's own log, kept by its display, not an alarm of this node."""
        d = devices.assigned(self.node)
        return self.status == "Stored" and d is not None and d.history == "machine"

    @property
    def label(self) -> str:
        """The code as it's looked up: "Zapi 31" where the controller gives its maker's alarm
        number, "Fault 60" for the machine maker's bare number, else "EMCY 8130"."""
        d = devices.assigned(self.node)
        if d is not None:
            return d.label(self.code, self._stored_extra)
        return f"Fault {self.code}" if 0 < self.code < 0x100 else f"EMCY {self.code:04X}"

    @property
    def detail(self) -> str:
        """Cause, effect and how it clears, where the device library has them (without the name)."""
        d = devices.assigned(self.node)
        text = d.fault_detail(self.code, self._stored_extra) if d is not None else ""
        return text.partition("; ")[2]

    @property
    def how_often(self) -> str:
        bits = [f"{self.times}x"] if self.times else []
        if self.machine_log:
            bits.append(f"from {self.extra[0]}")
        if self.entries > 1:
            bits.append(f"in {self.entries} entries")
        return " ".join(bits)

    @property
    def maker_bytes(self) -> bytes:
        """``extra``, unless it has been read as a number and a count already."""
        d = devices.assigned(self.node)
        return b"" if (self.status == "Stored" or self.alarm) and d is not None and d.history else self.extra

    @property
    def number_text(self) -> str:
        """The code for a details page: its label, and the EMCY code behind it where it has one."""
        d = devices.assigned(self.node)
        own = self.alarm or self.label.startswith("EMCY") or d is not None and d.log and self.status == "Stored"
        return self.label if own else f"{self.label} (EMCY {self.code:04X})"

    @property
    def where_text(self) -> str:
        """Where a code comes from, in words."""
        if self.alarm:
            return "Active: the module says it has this alarm now"
        if self.status == "Active":
            return "Active: the node reported it (EMCY) and hasn't reported it cleared"
        if self.status == "Cleared":
            return "Seen this session (EMCY), cleared since"
        d = devices.assigned(self.node)
        log = d.log if d is not None and d.log else objects.ERROR_HISTORY
        return f"Stored: in the module's fault log (object {log:04X})"

    @property
    def register_text(self) -> str:
        return "" if self.register is None else f"{self.register:02X} ({emcy.register_flags(self.register)})"

    @property
    def extra_text(self) -> str:
        return self.extra.hex(" ").upper()


ALARM_STALE = 15.0      # seconds: an alarm broadcast older than this, from a node still talking, isn't "now"


def says_alarm(session, node: int) -> bool:
    """Whether ``node`` broadcasts the alarm it has now (none counts: that's an answer too)."""
    d = devices.assigned(node)
    if d is None or d.alarm is None:
        return False
    with session.lock:
        info = session.canopen.nodes.get(node)
        return info is not None and d.alarm.cob(node) in info.cobs


def _own_log(info, index: int) -> list[int]:
    count = info.od.get((index, 0))
    entries = sorted((sub, objects.as_uint(v)) for (i, sub), v in info.od.items() if i == index and sub > 0)
    return [v for _sub, v in entries[:count[0] if count else None] if v]


def codes(session, since: float = 0.0, history: bool = False) -> list[CanopenCode]:
    """CANopen fault codes from what the session has followed: active EMCY errors, stored ones
    (from error histories read over SDO, by us or another tool) and, with ``history``, every
    EMCY seen since ``since`` that has been reset since."""
    out: list[CanopenCode] = []
    with session.lock:
        sn = session.canopen
        active = sn.active_errors()
        log = list(sn.emcy_log)
        stored = {n: [(sub, v) for (i, sub), v in info.od.items() if i == objects.ERROR_HISTORY and sub > 0]
                  for n, info in sn.nodes.items()}
        counts = {n: info.od.get((objects.ERROR_HISTORY, 0)) for n, info in sn.nodes.items()}
        alarms, logs = [], []
        for n, info in sn.nodes.items():
            d = devices.assigned(n)
            if d is not None and d.log:             # (its 0x1003 only repeats the alarm it has now)
                stored.pop(n), logs.append((n, _own_log(info, d.log)))
            if d is not None and d.alarm is not None and (st := info.cobs.get(d.alarm.cob(n))) is not None:
                alarms.append((n, d.alarm, st.data, st.first, st.last, info.last_seen))
    seen: dict[tuple[int, int], list] = {}
    for e in log:
        if not e.emcy.reset:
            seen.setdefault((e.node, e.emcy.code), []).append(e)
    for e in active:
        evs = seen.get((e.node, e.emcy.code), [e])
        out.append(CanopenCode("Active", e.node, e.emcy.code, e.emcy.register, e.emcy.data,
                               evs[0].t, e.t, len(evs)))
    for n, at, data, first, last, heard in alarms:
        number = data[at.start] if len(data) > at.start else 0
        if number and heard - last < ALARM_STALE:
            byte = dict(at.about).get(number)
            who = data[byte] if byte is not None and byte < len(data) and 0 < data[byte] < 128 else 0
            out.append(CanopenCode("Active", n, number, None, bytes([number, 0]), first, last, alarm=True, about=who))
    act = {(c.node, c.code) for c in out}
    latest: dict[int, CanopenCode] = {}         # node -> the top entry of its own log
    for n, entries in stored.items():
        count = counts.get(n)
        limit = count[0] if count else len(entries)
        d = devices.assigned(n)
        rows: dict = {}
        for _sub, v in sorted(entries)[:limit]:
            val = objects.as_uint(v)
            if not val:
                continue                    # an empty slot: some nodes keep one, reading 0
            code, extra = val & 0xFFFF, val >> 16
            times = d.times(extra) if d is not None else 0
            # a log that counts repeats holds the same alarm many times over: one row for it
            key = (code, extra & 0xFF) if d is not None and d.history else len(rows)
            if key in rows:
                rows[key].entries += 1
                rows[key].times += times
                continue
            rows[key] = CanopenCode("Stored", n, code, None, extra.to_bytes(2, "little"), times=times)
        out += rows.values()
        if rows and d is not None and d.history == "zapi":
            latest[n] = next(iter(rows.values()))
    mine: dict = {}                 # a master's log names its second processor's alarms too: once is enough
    for n, entries in logs:
        for v in entries:
            val, on = log_entry(v)
            row = CanopenCode("Stored", on or n, val & 0xFFFF, None, (val >> 16).to_bytes(2, "little"))
            mine.setdefault((row.node, val), row)
    out += mine.values()
    for c in out:
        if c.status == "Active" and not c.alarm and 0 < c.code < 0x100 and c.node in latest:
            c.own_log = f"{latest[c.node].label} {latest[c.node].text}"
    if history:
        for (n, code), evs in seen.items():
            if (n, code) not in act and evs[-1].t >= since:
                out.append(CanopenCode("Cleared", n, code, evs[-1].emcy.register, evs[-1].emcy.data,
                                       evs[0].t, evs[-1].t, len(evs)))
    order = {"Active": 0, "Stored": 1, "Cleared": 2}
    # each module's own alarms first, the machine's log last, stored ones newest first (as the node keeps them)
    out.sort(key=lambda c: (order[c.status], c.machine_log, c.node, 0 if c.status == "Stored" else c.code))
    return out


def node_summary(info) -> str:
    """'Operational · CiA 402 drive · heartbeat 500 ms' for a ``canopen.NodeInfo``."""
    parts = [info.state_text]
    dt = info.value(objects.DEVICE_TYPE)
    if dt is not None and len(dt) >= 4:
        parts.append(objects.device_profile(objects.as_uint(dt)))
    name = info.value(objects.DEVICE_NAME)
    if name:
        parts.append(objects.as_text(name))
    if info.heartbeat_ms:
        parts.append(f"heartbeat {info.heartbeat_ms} ms")
    if info.boots > 1:
        parts.append(f"restarted {info.boots - 1}x")
    if info.active:
        parts.append(f"{len(info.active)} active error(s)")
    return " · ".join(parts)


def node_concern(info) -> str:
    """Why a node heard on the bus needs a look, in words, or "": not operational (it sends no
    process data, so the machine may not run), or restarted while we were listening (a power dip,
    a watchdog or a reset)."""
    why = []
    if info.state in (nmt.STOPPED, nmt.PRE_OPERATIONAL):
        why.append(f"{info.state_text.lower()}: it sends no process data (PDOs)")
    if info.boots > 1:
        why.append(f"restarted {info.boots - 1}x while listening (power dip, watchdog or reset?)")
    return "; ".join(why)


def node_details(info) -> list[tuple[str, str]]:
    """Everything known about a node, for Machine Info and reports."""
    out = [("State", info.state_text)]
    if info.heartbeat_ms:
        out.append(("Heartbeat", f"every {info.heartbeat_ms} ms"))
    for (index, sub), v in sorted(info.od.items()):
        if index == objects.ERROR_HISTORY:
            continue
        out.append((objects.name(index, sub), objects.show(index, sub, v)))
    hidden = ("heartbeat", "sdo_tx", "sdo_rx")     # shown elsewhere / just our own reads
    pdos = [(cid, st) for cid, st in sorted(info.cobs.items()) if cob.classify(cid)[0] not in hidden]
    for cid, st in pdos:
        rate = f", every {st.period * 1000:.0f} ms" if st.period else ""
        out.append((f"{cid:03X} {cob.KIND_LABELS.get(cob.classify(cid)[0], '')}", f"{st.count} frame(s){rate}"))
    return out
