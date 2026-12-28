"""ELM327-compatible OBD adapters (Bluetooth, Wi-Fi or USB dongles) as a request/answer backend.

An ELM327 is not a CAN interface: it's a small scan tool spoken to in text. You send ``010C``,
it builds the CAN frames, handles ISO-TP and flow control, and prints the answer as hex. This
backend makes one look like a bus to the rest of the app:

* ``send()`` takes the single-frame OBD / UDS requests ``core.obd`` and ``core.uds`` build,
  sets the adapter's header and receive filter, sends the payload as text and reads the reply
  lines (headers on, so each line is the answering module's CAN ID and frame bytes);
* each reply line becomes a received ``CanFrame``, so the session, live data, captures and the
  Log tool see the answers exactly as they would on a wired interface.

What it can't do, it refuses rather than fakes: multi-frame requests (an ELM sends single
frames only), anything that isn't an ISO-TP request (J1939 requests, raw Transmit frames), and
listening to the whole bus (the adapter only reports answers to its own requests). Flow control
frames from the clients are dropped: the adapter sends its own.

Vehicles: the CAN OBD protocols (ISO 15765-4, 11- or 29-bit, 250 or 500 kbit/s), and the older
non-CAN ones (SAE J1850 PWM / VPW, ISO 9141-2, KWP2000) for 1996-2007 cars. On those, the answers
are rebuilt in CAN form by ``obd.noncan`` and delivered on stand-in response IDs (the engine on
0x7E8, the transmission on 0x7E9 ...); ``module_label`` names the real module address.

Timestamps are taken on this computer when a reply line arrives: after a Bluetooth hop, so a
few tens of milliseconds late and jittery. Fine for live data and logs, not for timing work.

Channels (``parse_channel``): a Bluetooth address ``AA:BB:CC:DD:EE:FF`` (RFCOMM channel 1, or
``AA:BB:CC:DD:EE:FF/2``), ``tcp:192.168.0.10:35000`` for a Wi-Fi dongle, or a serial device
``/dev/rfcomm0`` / ``/dev/ttyUSB0`` (``/dev/ttyUSB0@115200`` sets the baud rate). Standard
library only: Bluetooth uses Python's own ``socket.AF_BLUETOOTH`` (Linux, BlueZ).
"""

import os
import queue
import re
import select
import socket
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field

from ..obd import isotp, monitors, noncan
from .backends import BackendError, CanBackend
from .frame import CanFrame

PROMPT = b">"
AT_TIMEOUT = 2.0            # an AT command answers at once
RESET_TIMEOUT = 5.0         # ATZ prints its banner after up to ~1 s
REQUEST_TIMEOUT = 6.0       # an OBD request: the adapter's own timeout (and any 'response pending' waits) first
SEARCH_TIMEOUT = 20.0       # automatic protocol search tries every protocol in turn
CONNECT_TIMEOUT = 10.0
DEFAULT_RFCOMM_CHANNEL = 1
DEFAULT_SERIAL_BAUD = 38400

# ATSP / ATDPN protocol numbers (ELM327 data sheet)
PROTOCOLS = {
    "0": "Automatic",
    "1": "SAE J1850 PWM (41.6 kbaud)",
    "2": "SAE J1850 VPW (10.4 kbaud)",
    "3": "ISO 9141-2 (5 baud init)",
    "4": "ISO 14230-4 KWP (5 baud init)",
    "5": "ISO 14230-4 KWP (fast init)",
    "6": "ISO 15765-4 CAN (11 bit, 500 kbaud)",
    "7": "ISO 15765-4 CAN (29 bit, 500 kbaud)",
    "8": "ISO 15765-4 CAN (11 bit, 250 kbaud)",
    "9": "ISO 15765-4 CAN (29 bit, 250 kbaud)",
    "A": "SAE J1939 CAN (29 bit, 250 kbaud)",
    "B": "User CAN 1 (11 bit, 125 kbaud unless ATPB changes it)",
    "C": "User CAN 2 (11 bit, 50 kbaud unless ATPB changes it)",
}
# Protocols B / C are the data sheet's defaults; a bus setup's ATPB command can change their ID length
# and bitrate, which this table doesn't follow (docs/BLUETOOTH-OBD.md, "Gaps to fill").
CAN_PROTOCOLS = {"6": (False, 500000), "7": (True, 500000), "8": (False, 250000), "9": (True, 250000),
                 "B": (False, 125000), "C": (False, 50000)}
NONCAN_PROTOCOLS = {"1", "2", "3", "4", "5"}     # J1850 PWM / VPW, ISO 9141-2, KWP2000: obd.noncan
NONCAN_TIMEOUT = 10.0       # a K-line car's first request includes waking its computer (2-3 s)
J1939_PROTOCOL = "A"        # SAE J1939 at 250k: listened to with ATMA, J1939 Requests sent raw (ATCAF0)
PF_REQUEST, PF_TPCM = 0xEA, 0xEC
TP_FLOW_CONTROL = {0x11, 0x13, 0xFF}        # TP.CM CTS, end-of-message ACK, abort: ours to send
# Requests modules often answer 'response pending' (7F xx 78) to before the real answer: clear codes,
# on-board tests, UDS clear / reset / routines. The adapter's timeout goes to its maximum (~1 s)
# for these so it keeps listening.
# The second CAN bus on pins 3 and 11, on an adapter with an STN chip (STN1100 family reference manual):
# protocol 51 is that pair raw, 53 with ISO 15765 framing; both start at 125k and take STPBR.
SECOND_BUS_LISTEN, SECOND_BUS_ASK = "STP51", "STP53"
SECOND_BUS_RATES = (500000, 125000)
SECOND_BUS_HEARD = 5        # whole frames heard in half a second: a live bus at that speed
SLOW_SERVICES = {0x04, 0x08, 0x11, 0x14, 0x31}
RECONNECT_REST = 1.5        # an adapter just disconnected from resets the next connection for about a second
SEARCH_RETRY = 5.0          # after a failed protocol search (key off), don't search again this soon
TRACE_ENV = "CANOPENER_ELM_TRACE"   # a file: every command and reply line goes there (for debugging)

NO_ANSWER = ("NO DATA", "UNABLE TO CONNECT", "STOPPED")
# Reply lines that mean the adapter saw trouble on the vehicle's bus: reported as error frames.
BUS_TROUBLE = ("CAN ERROR", "BUS ERROR", "BUS BUSY", "BUFFER FULL", "DATA ERROR", "<DATA ERROR",
               "<RX ERROR", "RX ERROR", "FB ERROR", "LP ALERT", "LV RESET")
# Of those, the ones that mean a frame we sent never made it onto the bus (nothing acknowledged it,
# or the bus was held): the send fails, so the frame isn't logged as traffic.
TX_FAILED = ("CAN ERROR", "BUS ERROR", "BUS BUSY", "FB ERROR")
TX_FAILED_HINT = {"CAN ERROR": "nothing on the bus acknowledged it: wrong bus speed, or no CAN on this connector?",
                  "BUS ERROR": "the bus isn't behaving like one: wiring, or the wrong protocol?",
                  "BUS BUSY": "the bus never went quiet enough to send.",
                  "FB ERROR": "the adapter's output didn't reach the wire: a short, or a wiring fault?"}
# Commands that keep printing until any character is sent (monitoring the bus).
MONITOR_COMMANDS = ("ATMA", "ATMR", "ATMT", "ATMP", "ATDM1", "STMA", "STM ", "STMR", "STMT")
# Adapter commands the console refuses: they rewrite the adapter's stored settings or its serial
# speed (an adapter you can't reach any more), or transmit frames (those go through the
# confirm-first Transmit path instead).
CONSOLE_BLOCKED = {
    "ATPP": "rewrites the adapter's stored settings (programmable parameters)",
    "ATBRD": "changes the adapter's serial speed: the link could be lost",
    "ATBRT": "changes the adapter's serial speed: the link could be lost",
    "STSBR": "changes the adapter's serial speed: the link could be lost",
    "STBR": "changes the adapter's serial speed: the link could be lost",
    "STWBR": "writes the adapter's serial speed: the link could be lost",
    "STPX": "transmits a frame: use Transmit, which shows it and asks first",
}
_HEX = re.compile(r"^[0-9A-F]+$")
_BT_ADDR = re.compile(r"^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$")


@dataclass
class BusSetup:
    """How to put an adapter onto another bus: a plugin registers these (``core.adapter_buses``).
    ``commands`` are adapter commands (AT / ST only: ``console_refusal`` applies) run after the
    normal set-up, then ``protocol`` is selected; ``undo`` runs when the connection closes."""

    id: str
    label: str
    protocol: str = "0"
    commands: list = field(default_factory=list)
    undo: list = field(default_factory=list)
    adapter: str = ""           # which adapter these commands are for ("vLinker MC+")
    note: str = ""
    verified: str = ""          # how it was proven ("" = not yet)
    source: str = ""            # where it came from (a file)


class ElmError(BackendError, OSError):
    """The adapter refused or couldn't do something. An OSError too, so ``Session.send_frame``
    reports it (``health.tx_error``) like a bus that refused a frame."""


# ----------------------------------------------------------------------
# channels and byte streams
# ----------------------------------------------------------------------
def is_bt_address(text: str) -> bool:
    return bool(_BT_ADDR.match(text.strip()))


def parse_channel(spec: str) -> tuple:
    """``("bt", address, rfcomm_channel)``, ``("tcp", host, port)`` or ``("serial", path, baud)``.
    Raises ValueError for anything else."""
    spec = (spec or "").strip()
    if spec.lower().startswith("tcp:"):
        host, _, port = spec[4:].rpartition(":")
        if not host or not port.isdigit():
            raise ValueError(f"expected tcp:HOST:PORT, got {spec!r}")
        return ("tcp", host, int(port))
    if spec.startswith("/dev/"):
        path, _, baud = spec.partition("@")
        if baud and not baud.isdigit():
            raise ValueError(f"bad baud rate in {spec!r}")
        return ("serial", path, int(baud) if baud else DEFAULT_SERIAL_BAUD)
    addr, _, chan = spec.partition("/")
    if is_bt_address(addr):
        if chan and not chan.isdigit():
            raise ValueError(f"bad RFCOMM channel in {spec!r}")
        return ("bt", addr.upper(), int(chan) if chan else DEFAULT_RFCOMM_CHANNEL)
    raise ValueError(f"not a Bluetooth address (AA:BB:CC:DD:EE:FF), tcp:HOST:PORT or /dev/... path: {spec!r}")


def bluetooth_supported() -> bool:
    """Does this Python have Bluetooth (RFCOMM) sockets? Linux builds with BlueZ headers do;
    Raspberry Pi OS / Debian's python3 does."""
    return hasattr(socket, "AF_BLUETOOTH") and hasattr(socket, "BTPROTO_RFCOMM")


NO_BT_SOCKETS = ("This Python has no Bluetooth sockets. Bind the adapter to a serial device instead "
                 "(sudo rfcomm bind 0 AA:BB:CC:DD:EE:FF) and connect to /dev/rfcomm0.")


class Stream:
    """A byte stream to the adapter: a socket or a serial device."""

    def __init__(self):
        self._fd_owner = None

    def open(self):
        raise NotImplementedError

    def close(self):
        raise NotImplementedError

    def fileno(self) -> int:
        raise NotImplementedError

    def _read(self, n: int) -> bytes:
        raise NotImplementedError

    def write(self, data: bytes):
        raise NotImplementedError

    def read_some(self, timeout: float) -> bytes | None:
        """Up to a few hundred bytes, waiting at most ``timeout``. ``b""`` on timeout; raises
        OSError when the link is gone (end of stream)."""
        try:
            r, _, _ = select.select([self.fileno()], [], [], max(0.0, timeout))
            if not r:
                return b""
            data = self._read(512)
        except ValueError as e:                     # the descriptor was closed under us
            raise OSError("the connection to the adapter is closed") from e
        if not data:
            raise OSError("the adapter closed the connection")
        return data


class SocketStream(Stream):
    """An already connected socket (the simulated adapter's socketpair, or a subclass's)."""

    def __init__(self, sock: socket.socket | None = None):
        super().__init__()
        self.sock = sock

    def open(self):
        if self.sock is None:
            raise OSError("no socket")

    def close(self):
        if self.sock is not None:
            try:
                self.sock.close()
            finally:
                self.sock = None

    def fileno(self) -> int:
        if self.sock is None:
            raise OSError("not connected")
        return self.sock.fileno()

    def _read(self, n: int) -> bytes:
        return self.sock.recv(n)

    def write(self, data: bytes):
        if self.sock is None or self.sock.fileno() < 0:
            raise OSError("not connected")
        self.sock.sendall(data)


class RfcommStream(SocketStream):
    """Classic Bluetooth serial (SPP) over an RFCOMM socket. The adapter must be paired first."""

    def __init__(self, address: str, channel: int = DEFAULT_RFCOMM_CHANNEL):
        super().__init__()
        self.address, self.channel = address, channel

    def open(self):
        if not bluetooth_supported():
            raise ElmError(NO_BT_SOCKETS)
        for tries_left in (1, 0):
            s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
            s.settimeout(CONNECT_TIMEOUT)
            try:
                s.connect((self.address, self.channel))
                break
            except OSError as e:
                s.close()
                if tries_left and isinstance(e, ConnectionResetError):
                    time.sleep(RECONNECT_REST)      # it was only just let go of (a vLinker MC+ needs a second)
                    continue
                raise OSError(e.errno, _rfcomm_problem(e, self.address)) from e
        s.settimeout(None)
        self.sock = s


def _rfcomm_problem(e: OSError, address: str) -> str:
    import errno
    if isinstance(e, TimeoutError) or e.errno in (errno.EHOSTDOWN, errno.EHOSTUNREACH, errno.ETIMEDOUT):
        return (f"{address} isn't answering: out of range, not powered (plugged into the vehicle?), or "
                "connected to another phone or tablet")
    if e.errno == errno.ECONNREFUSED:
        return f"{address} refused the connection: not paired with this computer, or not a serial (SPP) adapter"
    if e.errno in (errno.EBUSY, errno.EADDRINUSE):
        return f"{address} is busy: another program on this computer is connected to it"
    if e.errno in (errno.EACCES, errno.EPERM):
        return "No permission to use Bluetooth (is this user in the 'bluetooth' group?)"
    return f"{address}: {e.strerror or e}"


class TcpStream(SocketStream):
    """A Wi-Fi dongle (usually 192.168.0.10:35000)."""

    def __init__(self, host: str, port: int):
        super().__init__()
        self.host, self.port = host, port

    def open(self):
        s = socket.create_connection((self.host, self.port), timeout=CONNECT_TIMEOUT)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        s.settimeout(None)
        self.sock = s


class SerialStream(Stream):
    """A serial device: a USB dongle, or a Bluetooth adapter bound to /dev/rfcommN."""

    def __init__(self, path: str, baud: int = DEFAULT_SERIAL_BAUD):
        super().__init__()
        self.path, self.baud = path, baud
        self.fd: int | None = None

    def open(self):
        import termios  # POSIX only; imported here so the module loads anywhere
        fd = os.open(self.path, os.O_RDWR | os.O_NOCTTY)
        try:
            attrs = termios.tcgetattr(fd)
            attrs[0] = 0                                    # iflag: no input processing
            attrs[1] = 0                                    # oflag: raw output
            attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
            attrs[3] = 0                                    # lflag: no echo, no line editing
            speed = getattr(termios, f"B{self.baud}", None)
            if speed is not None:
                attrs[4] = attrs[5] = speed
            attrs[6][termios.VMIN] = 0
            attrs[6][termios.VTIME] = 0
            termios.tcsetattr(fd, termios.TCSANOW, attrs)
            termios.tcflush(fd, termios.TCIOFLUSH)
        except (OSError, termios.error) as e:
            os.close(fd)
            raise OSError(f"couldn't set up {self.path}: {e}") from e
        self.fd = fd

    def close(self):
        if self.fd is not None:
            try:
                os.close(self.fd)
            finally:
                self.fd = None

    def fileno(self) -> int:
        if self.fd is None:
            raise OSError("not open")
        return self.fd

    def _read(self, n: int) -> bytes:
        return os.read(self.fd, n)

    def write(self, data: bytes):
        if self.fd is None:
            raise OSError("not open")
        view = memoryview(data)
        while view:
            view = view[os.write(self.fd, view):]


def open_stream(spec: str) -> Stream:
    kind, a, b = parse_channel(spec)
    if kind == "bt":
        return RfcommStream(a, b)
    if kind == "tcp":
        return TcpStream(a, b)
    return SerialStream(a, b)


# ----------------------------------------------------------------------
# reply parsing (pure)
# ----------------------------------------------------------------------
def split_reply(raw: bytes, command: str = "", keep_progress: bool = False) -> list[str]:
    """The text an adapter printed before its ``>`` prompt, as stripped non-empty lines, without
    the echoed command and the 'SEARCHING...' / 'BUS INIT' progress lines (``keep_progress``
    leaves those in: 'BUS INIT: ...ERROR' is how a failed K-line wake-up shows)."""
    text = raw.decode("ascii", "replace").replace("\x00", "")
    out = []
    echo = command.replace(" ", "").upper()
    for line in re.split(r"[\r\n]+", text):
        line = line.strip()
        if not line or line == ">":
            continue
        up = line.upper()
        if echo and up.replace(" ", "") == echo:
            continue
        if not keep_progress and (up.startswith("SEARCHING") or up.startswith("BUS INIT")):
            continue
        out.append(line)
    return out


def frames_needed(lines: list[str], extended: bool) -> int:
    """How many CAN frames the longest ISO-TP answer in ``lines`` takes (1 for single frames)."""
    most = 1
    for line in lines:
        parsed = parse_frame_line(line, extended)
        if parsed is not None and len(parsed[1]) >= 2 and parsed[1][0] >> 4 == 1:
            size = ((parsed[1][0] & 0x0F) << 8) | parsed[1][1]
            most = max(most, 1 + -(-(size - 6) // 7))
    return most


def answer_starts(lines: list[str], extended: bool) -> list[bytes]:
    """The first bytes of each answer in ``lines``, without the length byte(s) (single and first frames)."""
    out = []
    for line in lines:
        parsed = parse_frame_line(line, extended)
        if parsed is not None and parsed[1] and parsed[1][0] >> 4 <= 1:
            out.append(parsed[1][2:] if parsed[1][0] >> 4 == 1 else parsed[1][1:])
    return out


def whose_answer(lines: list[str], request: bytes, extended: bool) -> str:
    """What came back for a single read (Mode 01 PID, UDS 22 identifier): "ours", "pending" (the module
    needs longer), "other" (an answer to another tester's question), or "" (nothing)."""
    starts = answer_starts(lines, extended)
    if any(a.startswith(bytes([request[0] + 0x40]) + request[1:]) for a in starts):
        return "ours"
    mine = [a for a in starts if a[:2] == bytes([0x7F, request[0]])]
    if mine:
        return "pending" if all(a[2:3] == b"\x78" for a in mine) else "ours"
    return "other" if starts else ""


def _count_digit(count: int) -> str:
    """The ELM327 response-count digit (1-F); none for an answer longer than that."""
    return f"{count:X}" if count <= 15 else ""


def parse_frame_line(line: str, extended: bool) -> tuple[int, bytes] | None:
    """``7E8064100BE3EB811`` (headers on) -> (0x7E8, bytes). Spaces are ignored. None for a line
    that isn't a frame (a message, or too short)."""
    s = line.replace(" ", "").upper()
    head = 8 if extended else 3
    if len(s) < head + 2 or not _HEX.match(s):
        return None
    body = s[head:]
    if len(body) % 2:
        return None
    data = bytes.fromhex(body)
    if not 1 <= len(data) <= 8:
        return None
    return int(s[:head], 16), data


def classify(lines: list[str]) -> str | None:
    """The adapter's message among the reply lines: 'NO DATA', 'CAN ERROR', '?' ..., or None."""
    for line in lines:
        up = line.upper().strip()
        if up == "?":
            return "?"
        for msg in NO_ANSWER + BUS_TROUBLE:
            if up.startswith(msg):
                return msg
        if up.startswith("ERR"):
            return up
    return None


def console_refusal(cmd: str) -> str:
    """'' if ``cmd`` may be sent from the adapter console, else why not. Only adapter commands
    (AT..., ST...) are allowed: requests to the vehicle go through the OBD / UDS paths, which ask
    before anything that changes it."""
    c = cmd.replace(" ", "").upper()
    if not c:
        return "empty"
    if not (c.startswith("AT") or c.startswith("ST")):
        return ("Only adapter commands (AT..., ST...) here. Requests to the vehicle go through obd / uds, "
                "which ask before anything that changes it.")
    for prefix, why in CONSOLE_BLOCKED.items():
        if c.startswith(prefix):
            return f"{prefix} {why}."
    return ""


def is_monitor_command(cmd: str) -> bool:
    c = cmd.upper().strip()
    return any(c.replace(" ", "").startswith(m.strip()) for m in MONITOR_COMMANDS)


def is_physical(can_id: int, extended: bool) -> bool:
    """A request to one module (not the functional 'everyone' address)?"""
    if extended:
        return (can_id & 0xFFFF00FF) == 0x18DA00F1
    return can_id != 0x7DF


def default_flow_control(answer_id: int, extended: bool) -> int:
    """Where an ELM327 sends flow control for an answer on its own: ID - 8 for 11-bit, the
    physical request ID (18DAxxF1) for 29-bit."""
    if extended:
        return 0x18DA00F1 | ((answer_id & 0xFF) << 8) if (answer_id & 0xFFFF00) == 0xDAF100 else answer_id
    return (answer_id - 8) & 0x7FF


# ----------------------------------------------------------------------
# the backend
# ----------------------------------------------------------------------
class ElmBackend(CanBackend):
    """An ELM327-compatible adapter. ``protocol`` is an ATSP number: "0" searches automatically
    (sending the standard 'supported PIDs' request), "6" (CAN 11-bit 500k) and the like don't
    search: safer on a bus that isn't a car's (a truck's 250k J1939 network, say)."""

    kind = "elm327"
    can_transmit = True
    answers_only = True         # hears only answers to its own requests (core.link words the lamp for it)

    def __init__(self, channel: str, protocol: str = "0", stream: Stream | None = None,
                 bus: BusSetup | None = None):
        super().__init__(channel)
        self.bus = bus
        if bus is not None:
            protocol = bus.protocol or "0"
        self.protocol_choice = (protocol or "0").upper()
        if self.protocol_choice not in PROTOCOLS:
            raise ValueError(f"unknown ELM protocol {protocol!r}")
        self.stream = stream
        self._queue: queue.Queue[CanFrame] = queue.Queue()
        self._lock = threading.RLock()
        self.is_open = False
        self.link_error: str | None = None
        # what the adapter told us
        self.version = ""           # ATI: "ELM327 v2.2"
        self.device = ""            # AT@1: maker's description
        self.stn = ""               # STI on an OBDLink / STN chip ("" for others)
        self.voltage = ""           # ATRV: "12.6V" at the OBD port
        self.protocol = ""          # ATDPN once the vehicle answered: "6" ...
        self.extended = False       # 29-bit IDs (from the protocol)
        self.bitrate = 0
        self.last_message = ""      # the adapter's last message ('NO DATA', 'CAN ERROR' ...)
        self.requests = 0
        self.answers = 0
        self.last_round_trip = 0.0  # seconds, the last request's
        self.fast_single = True     # append the 'expect one answer' digit to single-PID requests
        self.frames_for = {}        # (header, request) -> frames its answer takes, for the digit
        self.other_tester = 0       # times another tester's answer came in place of ours
        self.no_answer = False      # the last request: the adapter said NO DATA and nothing came
        self._header: tuple | None = None   # (can_id, extended) currently set with ATSH
        self._filter: str | None = None     # ATCRA argument currently set ("" = automatic)
        self._answers: dict[tuple, int] = {}    # (request id, extended) -> the ID its answer comes on
        self._own_fc: set = set()               # (request id, extended): we set the flow control (OBDb 'fcm1')
        self._fc: int | None = None         # the flow-control header set with ATFCSH (None: automatic)
        self.second_ids: set[int] = set()   # request IDs that live on the connector's second CAN bus
        self.second_rate: int | None = None  # its bitrate, once listened for (0: nothing heard there)
        self._silent_set = False            # ATCSM1 sent on this connection
        self._on_second = False             # the adapter is on it right now
        self.home_protocol = ""             # the protocol the vehicle answered OBD-II on (before any switch)
        self._search_failed = 0.0           # when the last protocol search found no vehicle
        self.noncan = False                 # J1850 / ISO 9141 / KWP: answers go through obd.noncan
        self.j1939 = False                  # protocol A: listening (ATMA) with requests in between
        self.monitor_restarts = 0           # J1939: times monitoring stopped by itself (BUFFER FULL ...)
        self._mon_thread: threading.Thread | None = None
        self._mon_idle = threading.Event()  # set while the adapter isn't streaming (ATMA)
        self._mon_idle.set()
        self._pause_depth = 0
        self._pause_guard = threading.Lock()
        self._stop_mon = False
        self.ids = noncan.IdMap()           # non-CAN module address <-> stand-in response ID
        self.trace_path: str | None = None  # also write the raw trace here (a capture's adapter_trace.txt)

    # --- lifecycle ---
    def open(self):
        with self._lock:
            if self.stream is None:
                try:
                    self.stream = open_stream(self.channel)
                except ValueError as e:
                    raise ElmError(str(e)) from e
            try:
                self.stream.open()
                self.is_open = True
                self._init()
            except Exception:
                self.is_open = False
                try:
                    self.stream.close()
                except OSError:
                    pass
                raise
            self.link_error = None

    def close(self):
        self._stop_mon = True
        if self._mon_thread is not None and self._mon_thread is not threading.current_thread():
            self._mon_thread.join(timeout=3.0)
        self._mon_thread = None
        if self.bus is not None and self.bus.undo and self.is_open:
            for cmd in self.bus.undo:               # back to the normal bus, best effort
                if not console_refusal(cmd):
                    try:
                        self.command(cmd)
                    except OSError:
                        break
        with self._lock:
            self.is_open = False
            if self.stream is not None:
                try:
                    self.stream.close()
                except OSError:
                    pass

    def _init(self):
        self._drain()
        self.stream.write(b"\r")                    # finish any half-typed command
        self._read_until_prompt(1.0, "")
        banner = self.command("ATZ", RESET_TIMEOUT)
        if not any("ELM" in line.upper() or "STN" in line.upper() for line in banner):
            # Some clones answer ATZ with nothing useful but work after ATWS / ATI.
            if not self.command("ATI", AT_TIMEOUT):
                raise ElmError("No answer from the adapter. Is it an ELM327-compatible OBD adapter, "
                               "plugged into the vehicle and powered?")
        for cmd in ("ATE0", "ATL0", "ATS0", "ATH1", "ATAT1", "ATCAF1"):
            self._at(cmd)
        self.version = " ".join(self.command("ATI", AT_TIMEOUT)) or "ELM327"
        self.device = " ".join(self.command("AT@1", AT_TIMEOUT))
        if self.device.strip() == "?":
            self.device = ""
        sti = " ".join(self.command("STI", AT_TIMEOUT))
        self.stn = "" if not sti or "?" in sti else sti
        self.read_voltage()
        if self.bus is not None:
            self._apply_bus(self.bus)
        self._at(f"ATSP{self.protocol_choice}")
        self._header, self._filter, self._fc = None, None, None
        self._on_second = self._silent_set = False
        if self.protocol_choice == J1939_PROTOCOL:
            self._init_j1939()
        elif self.protocol_choice == "0":
            self._search()                          # the vehicle may be off: retried on the first request
        else:
            self._learn_protocol()

    def _apply_bus(self, bus: BusSetup):
        if not bus.commands:
            raise ElmError(f"{bus.label}: its adapter commands haven't been filled in yet"
                           + (f" ({bus.source})" if bus.source else "") + ". See the plugin's notes.")
        for cmd in bus.commands:
            why = console_refusal(cmd)
            if why:
                raise ElmError(f"{bus.label}: {cmd!r} refused: {why}")
            if classify(self.command(cmd)) == "?":
                raise ElmError(f"{bus.label}: the adapter doesn't understand {cmd!r}"
                               + (f" (these commands are for {bus.adapter})" if bus.adapter else "") + ".")

    def _init_j1939(self):
        """J1939 (protocol A, 250k): frames shown raw with their 29-bit ID, requests sent raw, the
        adapter listening silently where it can. Never reached by the automatic search."""
        for cmd in ("ATJHF0", "ATCSM1"):            # optional: older or clone adapters may refuse them
            self.command(cmd)
        self._at("ATCAF0")
        self.protocol, self.extended, self.bitrate = J1939_PROTOCOL, True, 250000
        self.j1939, self.noncan = True, False
        self.answers_only = False                   # it hears the broadcasts: lamps as for a wired bus
        self._stop_mon = False
        self._mon_thread = threading.Thread(target=self._monitor_loop, name="elm-j1939", daemon=True)
        self._mon_thread.start()

    @contextmanager
    def _paused(self):
        """Hold the adapter for a command: J1939 monitoring stops first and resumes after."""
        with self._pause_guard:
            self._pause_depth += 1
        try:
            if threading.current_thread() is not self._mon_thread:
                self._mon_idle.wait(timeout=3.0)
            with self._lock:
                yield
        finally:
            with self._pause_guard:
                self._pause_depth -= 1

    def _monitor_loop(self):
        while self.is_open and not self._stop_mon:
            if self._pause_depth:
                time.sleep(0.02)
                continue
            with self._lock:
                if self._pause_depth or not self.is_open or self._stop_mon:
                    continue
                self._mon_idle.clear()
                try:
                    self._drain()
                    self.stream.write(b"ATMA\r")
                    buf = b""
                    ended = False
                    while not self._pause_depth and not self._stop_mon and not ended:
                        buf += self.stream.read_some(0.1)
                        *done, buf = buf.replace(b"\n", b"\r").split(b"\r")
                        for raw in done:
                            ended |= self._monitor_line(raw)
                        ended |= PROMPT in buf
                    if ended:
                        self.monitor_restarts += 1          # it stopped by itself (BUFFER FULL ...)
                    else:
                        self.stream.write(b"\r")             # stop it
                        self._read_raw_until_prompt(2.0)
                except OSError as e:
                    self.link_error = str(e) or "connection to the OBD adapter lost"
                    self.is_open = False
                finally:
                    self._mon_idle.set()
            time.sleep(0.01)

    def _monitor_line(self, raw: bytes) -> bool:
        """One line from ATMA. True if it ends the monitoring (the prompt came back)."""
        text = raw.decode("ascii", "replace").strip()
        if not text:
            return False
        if PROMPT.decode() in text:
            return True
        parsed = parse_frame_line(text, True)
        if parsed is not None:
            self._queue.put(CanFrame(parsed[0], parsed[1], True, time.time()))
            return False
        msg = classify([text])
        if msg in BUS_TROUBLE:
            self._queue.put(CanFrame(0, b"", False, time.time(), error=f"OBD adapter: {msg}"))
        return False

    def _send_j1939(self, frame: CanFrame):
        """A J1939 Request (or transport-protocol flow control) through the adapter: monitoring
        pauses, the frame goes out raw with its header, whatever answers straight away is
        delivered, and monitoring resumes (broadcast answers arrive through it)."""
        data = bytes(frame.data)
        pf = (frame.can_id >> 16) & 0xFF
        ok = frame.extended and data and (
            (pf == PF_REQUEST and len(data) in (3, 8)) or (pf == PF_TPCM and data[0] in TP_FLOW_CONTROL))
        if not ok:
            raise ElmError("Through a Bluetooth OBD adapter, J1939 only sends Requests (and transport "
                           "flow control), not other frames.")
        with self._paused():
            if (frame.can_id, True) != self._header:
                self._at(f"ATCP{(frame.can_id >> 24) & 0x1F:02X}")
                self._at(f"ATSH{frame.can_id & 0xFFFFFF:06X}")
                self._header = (frame.can_id, True)
            t0 = time.time()
            lines = self.command(data.hex().upper(), AT_TIMEOUT)
            self.last_round_trip = time.time() - t0
            self.requests += 1
            now = time.time()
            got = False
            for line in lines:
                parsed = parse_frame_line(line, True)
                if parsed is not None:
                    got = True
                    self._queue.put(CanFrame(parsed[0], parsed[1], True, now))
            self._raise_if_not_sent(lines, got)

    def _search(self):
        """Let the adapter find the vehicle's protocol with the standard 'supported PIDs'
        request (a read). The answers are delivered like any other."""
        lines = self.command("0100", SEARCH_TIMEOUT)
        self._learn_protocol()
        if not self.protocol and self.protocol_choice == "0":
            lines = self._search_on_uds() or lines
        if self.protocol:
            self._deliver(lines, bytes([0x01, 0x00]))
            self._search_failed = 0.0
            self.home_protocol = self.protocol
        else:
            self.last_message = classify(lines) or "no answer"
            self._search_failed = time.time()
        self._header, self._filter = None, None

    def _search_on_uds(self) -> list[str]:
        """A vehicle on OBD on UDS (SAE J1979-2) ignores the classic request the automatic search
        sends: ask its UDS form (22 F4 00, a read) on each CAN protocol in turn. Unchecked on a
        real J1979-2 vehicle (docs/BLUETOOTH-OBD.md, "Gaps to fill")."""
        for num in ("6", "7", "8", "9"):
            self._at(f"ATSP{num}")
            lines = self.command("22F400", REQUEST_TIMEOUT)
            if any(parse_frame_line(line, CAN_PROTOCOLS[num][0]) for line in lines):
                self.protocol = num
                self.extended, self.bitrate = CAN_PROTOCOLS[num]
                return lines
        self._at("ATSP0")
        return []

    def _learn_protocol(self):
        dpn = "".join(self.command("ATDPN", AT_TIMEOUT)).strip().upper()
        num = dpn[1:] if dpn.startswith("A") and len(dpn) == 2 else dpn
        self.noncan = num in NONCAN_PROTOCOLS
        if num in CAN_PROTOCOLS:
            self.protocol = num
            self.extended, self.bitrate = CAN_PROTOCOLS[num]
        elif self.noncan:
            self.protocol, self.extended, self.bitrate = num, False, 0
        else:
            self.protocol = ""

    def module_label(self, response_id: int) -> str:
        """On a non-CAN car, the module behind a stand-in response ID: 'engine (0x10)'."""
        return self.ids.label(response_id) if self.noncan else ""

    def module_places(self) -> dict[int, str]:
        """Every module heard on a non-CAN car: stand-in response ID -> what it is. {} on CAN."""
        return {rid: self.ids.label(rid) for rid in self.ids.by_address.values()} if self.noncan else {}

    @property
    def protocol_name(self) -> str:
        return PROTOCOLS.get(self.protocol, "")

    def read_voltage(self) -> str:
        """The battery voltage at the OBD port (ATRV), e.g. '12.6V'. '' if the adapter can't say."""
        with self._paused():
            v = " ".join(self.command("ATRV", AT_TIMEOUT)).strip()
            self.voltage = v if v and "?" not in v else ""
            return self.voltage

    def describe(self) -> str:
        what = self.stn or self.version or "ELM327"
        return f"OBD adapter {self.channel} ({what}{', J1939' if self.j1939 else ''})"

    # --- text I/O ---
    def _drain(self):
        while self.stream.read_some(0.0):
            pass

    def _read_until_prompt(self, timeout: float, command: str, keep_progress: bool = False) -> list[str]:
        buf = b""
        deadline = time.time() + timeout
        while PROMPT not in buf:
            left = deadline - time.time()
            if left <= 0:
                break
            buf += self.stream.read_some(min(left, 0.25))
        return split_reply(buf.split(PROMPT)[0], command, keep_progress)

    def command(self, cmd: str, timeout: float = AT_TIMEOUT, keep_progress: bool = False) -> list[str]:
        """Send one command and return the reply lines (empty on timeout). Raises OSError (and
        marks the link lost) if the connection is gone. ``keep_progress`` keeps the adapter's
        'BUS INIT' / 'SEARCHING' lines."""
        with self._paused():
            if not self.is_open or self.stream is None:
                raise OSError(self.link_error or "the OBD adapter isn't connected")
            try:
                self._drain()
                sent = time.time()
                self.stream.write(cmd.encode("ascii") + b"\r")
                lines = self._read_until_prompt(timeout, cmd, keep_progress)
                self._trace(cmd, lines, sent)
                return lines
            except OSError as e:
                self.link_error = str(e) or "connection to the OBD adapter lost"
                self.is_open = False
                raise OSError(self.link_error) from e

    def _trace(self, cmd: str, lines: list[str], sent: float | None = None):
        """With CANOPENER_ELM_TRACE=FILE set (and into ``trace_path`` while a capture records),
        append each command and its reply lines, timestamped: the adapter's own text, for checking
        against what the code expects (docs/BLUETOOTH-OBD.md)."""
        paths = [p for p in (os.environ.get(TRACE_ENV), self.trace_path) if p]
        if not paths:
            return
        def clock(t):
            return time.strftime("%H:%M:%S", time.localtime(t)) + f".{int(t * 1000) % 1000:03d}"
        now = time.time()                           # '>' when it was sent, '<' when the reply was complete
        stamp = clock(now)
        text = f"{clock(sent or now)} > {cmd}\n" + "".join(f"{stamp} < {line}\n" for line in lines)
        for path in paths:
            try:
                with open(path, "a") as f:
                    f.write(text)
            except OSError:
                pass

    def monitor(self, cmd: str, seconds: float, max_lines: int = 5000) -> list[str]:
        """Run a monitoring command (ATMA, ATMP ..., ATDM1) for ``seconds``, then stop it (any
        character stops an ELM327) and return the lines it printed."""
        with self._paused():
            if not self.is_open or self.stream is None:
                raise OSError(self.link_error or "the OBD adapter isn't connected")
            try:
                self._drain()
                self.stream.write(cmd.encode("ascii") + b"\r")
                buf = b""
                end = time.time() + seconds
                while time.time() < end and buf.count(b"\r") < max_lines and PROMPT not in buf:
                    buf += self.stream.read_some(min(0.2, max(0.0, end - time.time())))
                if PROMPT not in buf:
                    self.stream.write(b"\r")              # stop it
                    buf += b"\r" + self._read_raw_until_prompt(2.0)
            except OSError as e:
                self.link_error = str(e) or "connection to the OBD adapter lost"
                self.is_open = False
                raise OSError(self.link_error) from e
            lines = split_reply(buf.split(PROMPT)[0], cmd)
            self._trace(cmd, lines)
            return lines

    def _read_raw_until_prompt(self, timeout: float) -> bytes:
        buf = b""
        deadline = time.time() + timeout
        while PROMPT not in buf and time.time() < deadline:
            buf += self.stream.read_some(min(0.25, max(0.0, deadline - time.time())))
        return buf.split(PROMPT)[0]

    def _at(self, cmd: str):
        lines = self.command(cmd, AT_TIMEOUT)
        if classify(lines) == "?":
            raise ElmError(f"The adapter doesn't understand {cmd}: not ELM327-compatible enough.")

    # --- header / filter ---
    def expect_response(self, target):
        """A module that answers on an ID of its own (``uds.target.Target``): the receive filter
        lets that ID through when requests go to it. Extended addressing isn't supported here."""
        if getattr(target, "address", None) is not None:
            raise ElmError("This module uses extended addressing, which CANopener doesn't do through a "
                           "Bluetooth OBD adapter yet: use a CAN adapter.")
        if not is_physical(target.request_id, target.extended):
            # The functional ID is everyone's: one module answering it (an OBDb value asked of 0x7DF,
            # answered by the TCM on 0x7E9) must not narrow the filter for every later OBD-II
            # request (codes, readiness), or the engine's answers are dropped. The automatic filter
            # already lets 7E8-7EF through; the client picks its module's answer.
            return
        self._answers[(target.request_id, target.extended)] = target.response_id

    def force_flow_control(self, target):
        """Send the flow control for this module's answers to its request ID ourselves (ATFCSH /
        ATFCSD / ATFCSM1), whatever ID it answers on: an OBDb command's ``fcm1``."""
        self.expect_response(target)
        key = (target.request_id, target.extended)
        if not is_physical(*key):
            return                              # (see expect_response: never for the functional ID)
        if key not in self._own_fc:
            self._own_fc.add(key)
            if self._header == key:
                self._header = None             # set it again with the next request

    def _switch_width(self, extended: bool):
        """Some cars keep modules on 29-bit IDs beside 11-bit OBD-II (Honda's chassis modules, say):
        an adapter speaks one width at a time, so it moves to the other CAN protocol at the same
        speed, and back when an 11-bit request comes again."""
        partner = {"6": "7", "7": "6", "8": "9", "9": "8"}.get(self.protocol)
        if partner is None or CAN_PROTOCOLS[partner][0] != extended:
            raise ElmError(f"This vehicle uses {'29' if self.extended else '11'}-bit CAN IDs.")
        self.home_protocol = self.home_protocol or self.protocol
        self._at(f"ATSP{partner}")
        self.protocol = partner
        self.extended, self.bitrate = CAN_PROTOCOLS[partner]
        self._header, self._filter = None, None

    # --- the second CAN bus (pins 3 and 11) ---
    def find_second_bus(self) -> int:
        """The bitrate of a second CAN bus on the OBD connector's pins 3 and 11, or 0. Ford puts modules
        there that never answer on pins 6 and 14 (a 2019 F-550: cluster, ABS, gateway, airbags; at
        500k, where the usual "MS-CAN" is 125k). Only listens, with the adapter silent (it doesn't even
        acknowledge): a request at the wrong speed would disturb a live bus. Needs an STN chip."""
        if self.second_rate is not None:
            return self.second_rate
        if not self.stn or self.protocol != "6" or self.noncan or self.j1939:
            return 0
        self.second_rate = 0
        with self._lock:
            try:
                for rate in SECOND_BUS_RATES:
                    setup = ("ATCAF0", "ATCSM1", SECOND_BUS_LISTEN, "STCMM0", f"STPBR{rate}")
                    if any(classify(self.command(c)) == "?" for c in setup):
                        break                   # no second CAN pair on this adapter
                    heard = self.monitor("STMA", 0.5, max_lines=80)
                    if sum(parse_frame_line(x, False) is not None for x in heard) >= SECOND_BUS_HEARD:
                        self.second_rate = rate
                        break
            finally:
                if self.is_open:
                    self._at("ATCAF1")
                    self._second(False)
        return self.second_rate

    def listen(self, seconds: float) -> int:
        """Hear the OBD-II bus for a moment between questions: every frame on it is delivered like an
        answer. The adapter stays silent. Returns how many frames came."""
        if self.noncan or self.j1939 or not self.protocol:
            return 0
        with self._lock:
            if not self.is_open:
                return 0
            if self._on_second:
                self._second(False)
            if self._filter:
                self._at("ATAR")
                self._filter = ""
                self._header = None
            if not self._silent_set:
                self.command("ATCSM1")              # (the default; an adapter without it only listens anyway)
                self._silent_set = True
            self._at("ATCAF0")
            n = 0
            try:
                self._drain()
                self.stream.write(b"ATMA\r")
                buf, end = b"", time.time() + seconds
                while time.time() < end and PROMPT not in buf:
                    got = self.stream.read_some(min(0.05, max(0.0, end - time.time())))
                    now = time.time()
                    *done, buf = (buf + (got or b"")).replace(b"\n", b"\r").split(b"\r")
                    for raw in done:
                        parsed = parse_frame_line(raw.decode("ascii", "replace").strip(), self.extended)
                        if parsed is not None:
                            n += 1
                            self._queue.put(CanFrame(parsed[0], parsed[1], self.extended, now))
                if PROMPT not in buf:               # (else it stopped by itself: BUFFER FULL)
                    self.stream.write(b"\r")
                    self._read_raw_until_prompt(1.0)
            except OSError as e:
                self.link_error = str(e) or "connection to the OBD adapter lost"
                self.is_open = False
                raise OSError(self.link_error) from e
            finally:
                if self.is_open:
                    self._at("ATCAF1")
            return n

    def _second(self, on: bool):
        """Move the adapter to the second bus, or back to the vehicle's OBD-II protocol."""
        if on:
            self._at(SECOND_BUS_ASK)
            self._at(f"STPBR{self.second_rate}")
        else:
            self._at(f"ATSP{self.protocol}")
        self._on_second = on
        self._header, self._filter, self._fc = None, None, None

    def _set_header(self, can_id: int, extended: bool):
        if self._header == (can_id, extended):
            return
        answer = self._answers.get((can_id, extended))
        if extended:
            self._at(f"ATCP{(can_id >> 24) & 0x1F:02X}")
            self._at(f"ATSH{can_id & 0xFFFFFF:06X}")
            want = f"18DAF1{(can_id >> 8) & 0xFF:02X}" if is_physical(can_id, True) else ""
            if answer is not None and answer != int(want or "0", 16):
                want = f"{answer:08X}"
        else:
            self._at(f"ATSH{can_id & 0x7FF:03X}")
            # Answers to the standard OBD IDs pass the adapter's automatic filter; another module
            # (UDS to 0x726, say) answers on its request ID + 8, or on an ID of its own, which has
            # to be let through.
            want = "" if can_id == 0x7DF or 0x7E0 <= can_id <= 0x7E7 else f"{(can_id + 8) & 0x7FF:03X}"
            if answer is not None and not (want == "" and answer == can_id + 8):
                want = f"{answer & 0x7FF:03X}"
        if want != self._filter:
            self._at(f"ATCRA{want}" if want else "ATAR")    # AR: back to the automatic filter
            self._filter = want
        # The adapter sends its flow control to the answer's ID - 8 (11-bit) or to 18DAxxF1
        # (29-bit). A module answering elsewhere (GM's 0x241 -> 0x641, say) needs it set.
        fc = can_id if (answer is not None and default_flow_control(answer, extended) != can_id) or \
            (can_id, extended) in self._own_fc else None
        if fc != self._fc:
            if fc is None:
                self._at("ATFCSM0")
            else:
                self._at(f"ATFCSH{fc:08X}" if extended else f"ATFCSH{fc:03X}")
                self._at("ATFCSD300000")
                self._at("ATFCSM1")
            self._fc = fc
        self._header = (can_id, extended)

    # --- the backend interface ---
    def send(self, frame: CanFrame):
        self.no_answer = False
        if self.j1939:
            return self._send_j1939(frame)
        data = bytes(frame.data)
        if not data:
            raise ElmError("empty frame")
        pci = data[0] >> 4
        if pci == 3:
            return                                  # flow control: the adapter sends its own
        if pci == 1:
            raise ElmError("A Bluetooth OBD adapter sends single-frame requests only (up to 7 bytes).")
        n = data[0] & 0x0F
        if pci != 0 or not 1 <= n <= 7 or len(data) < 1 + n:
            raise ElmError("A Bluetooth OBD adapter only sends OBD-II / UDS requests, not raw frames.")
        payload = data[1:1 + n]
        with self._lock:
            if not self.is_open:
                self._reconnect()
            if not self.protocol:
                if time.time() - self._search_failed >= SEARCH_RETRY:
                    self._search()
                if not self.protocol:
                    raise ElmError("No vehicle answered the adapter"
                                   + (f" (it says {self.last_message})" if self.last_message else "")
                                   + ". Key on? Plugged into the OBD port?")
            if self.noncan:
                return self._send_noncan(frame, payload)
            if frame.extended != self.extended:
                if self._on_second:
                    self._second(False)
                self._switch_width(frame.extended)
            second = not frame.extended and frame.can_id in self.second_ids and bool(self.second_rate)
            if second != self._on_second:
                self._second(second)
            self._set_header(frame.can_id, frame.extended)
            cmd = payload.hex().upper()
            key = (frame.can_id, cmd)
            # The response-count digit ends the wait as soon as the answer is in (40 ms instead of the 200 it
            # takes the adapter to give up on more). A PID is asked for one frame at first; an identifier
            # (UDS 22) without the digit, until its answer has shown how many frames it takes.
            single = self.fast_single and is_physical(frame.can_id, frame.extended) and (
                (payload[0] == 0x01 and len(payload) == 2) or (payload[0] == 0x22 and len(payload) == 3))
            count = self.frames_for.get(key, 1 if payload[0] == 0x01 else 0) if single else 0
            slow = payload[0] in SLOW_SERVICES
            if slow:
                self._at("ATSTFF")
            t0 = time.time()
            try:
                lines = self.command(cmd + (_count_digit(count) if count else ""), REQUEST_TIMEOUT)
                if count and classify(lines) == "?":
                    self.fast_single = False        # an adapter without the response-count digit
                    lines = self.command(cmd, REQUEST_TIMEOUT)
                elif single:
                    # The digit counts frames: a longer answer (diesel PIDs 6D, 71, 8B ...) stopped
                    # after its first frame. Ask again for all of it, and remember for next time.
                    need, whose = frames_needed(lines, self.extended), whose_answer(lines, payload, self.extended)
                    if whose in ("other", "pending") and count:
                        # Another tester on the bus (a dash cam, a tracker) asked something at the same
                        # moment, and its answer was the one the digit counted; or the module said it
                        # needs longer. Ask without the digit, and learn its length again.
                        self.other_tester += whose == "other"
                        self.frames_for.pop(key, None)
                        lines = self.command(cmd, REQUEST_TIMEOUT)
                    elif count and need > count:
                        self.frames_for[key] = need
                        lines = self.command(cmd + _count_digit(need), REQUEST_TIMEOUT)
                    elif not count and whose == "ours" and len(answer_starts(lines, self.extended)) == 1:
                        self.frames_for[key] = need
            finally:
                if slow and self.is_open:
                    self._at("ATST32")              # back to the default (adaptive timing tunes it)
            self.last_round_trip = time.time() - t0
            self.requests += 1
            self._deliver(lines)
            self._raise_if_not_sent(lines, any(parse_frame_line(line, self.extended) for line in lines))

    def _raise_if_not_sent(self, lines: list[str], answered: bool):
        """The adapter said the frame never got onto the bus: fail the send (``Session`` then
        doesn't log it as sent, and shows why)."""
        msg = classify(lines)
        self.last_message = msg or ""
        if msg in TX_FAILED and not answered:
            raise ElmError(f"The adapter couldn't send it ({msg}): {TX_FAILED_HINT[msg]}")

    def _send_noncan(self, frame: CanFrame, payload: bytes):
        """A request on J1850 / ISO 9141 / KWP: the adapter's standard header, and the answers
        rebuilt in CAN form (obd.noncan). Requests to one module keep only that module's answer."""
        service = payload[0]
        if not 0x01 <= service <= 0x0A or frame.extended:
            raise ElmError(f"This vehicle uses {self.protocol_name}: OBD-II requests only (UDS and other "
                           "services need a CAN vehicle).")
        if service == 0x06:
            raise ElmError("On-board test results (Mode 06) use an older layout on this protocol: they're "
                           "read with legacy_test_results, not as frames.")
        only = frame.can_id + isotp.RESPONSE_OFFSET if 0x7E0 <= frame.can_id <= 0x7E7 else None
        # A live value is one message, so with only one module on the line the adapter can stop at the
        # first answer instead of waiting out its timeout. With two, the first may be the other one's.
        alone = only is not None and list(self.ids.by_address) == [self.ids.address(only)]
        single = self.fast_single and alone and service == 0x01 and len(payload) == 2
        cmd = payload.hex().upper()
        t0 = time.time()
        lines = self.command(cmd + ("1" if single else ""), NONCAN_TIMEOUT)
        if single and classify(lines) == "?":
            self.fast_single = False            # an adapter without the response-count digit
            lines = self.command(cmd, NONCAN_TIMEOUT)
        self.last_round_trip = time.time() - t0
        self.requests += 1
        self._deliver(lines, payload, only)

    def legacy_test_results(self) -> dict[int, list]:
        """Mode 06 on a non-CAN car, in its older layout (``obd.monitors.decode_legacy``):
        {response ID: [TestResult]}. Walks each module's support masks (00, 20, 40 ...), then asks
        for every listed test once. Read only. The replies are in the adapter trace, not the frames."""
        if not self.noncan:
            return {}
        listed: dict[int, list[int]] = {}
        out: dict[int, list] = {}
        with self._lock:
            base = 0x00
            while base <= 0xE0:
                more = False
                for src, data in self._legacy_ask(base):
                    tids = monitors.legacy_supported(data)
                    if tids is not None and data[1] == base:
                        listed.setdefault(src, []).extend(t for t in tids if t % 0x20)
                        more |= base + 0x20 in tids
                if not more:
                    break
                base += 0x20
            for tid in sorted({t for ts in listed.values() for t in ts}):
                by_src: dict[int, list[bytes]] = {}
                for src, data in self._legacy_ask(tid):
                    if tid in listed.get(src, ()):
                        by_src.setdefault(src, []).append(data)
                for src, msgs in by_src.items():
                    out.setdefault(self.ids.response_id(src), []).extend(monitors.decode_legacy(msgs))
        return out

    def _legacy_ask(self, tid: int) -> list[tuple[int, bytes]]:
        lines = self.command(f"06{tid:02X}", NONCAN_TIMEOUT)
        self.requests += 1
        return [m for m in (noncan.parse_message(line, self.protocol) for line in lines) if m]

    def _deliver(self, lines: list[str], request: bytes = b"", only: int | None = None):
        if self.noncan:
            return self._deliver_noncan(lines, request, only)
        msg = classify(lines)
        self.no_answer = msg == "NO DATA" and not any(parse_frame_line(x, self.extended) for x in lines)
        self.last_message = msg or ""
        now = time.time()
        got = False
        for line in lines:
            parsed = parse_frame_line(line, self.extended)
            if parsed is None:
                continue
            got = True
            data = parsed[1]
            if data[0] >> 4 > 3 and len(data) <= 7:
                data = bytes([len(data)]) + data    # a clone that left the length byte out: put it back
            self._queue.put(CanFrame(parsed[0], data, self.extended, now))
        if got:
            self.answers += 1
        if msg in BUS_TROUBLE:
            self._queue.put(CanFrame(0, b"", False, now, error=f"OBD adapter: {msg}"))

    def _deliver_noncan(self, lines: list[str], request: bytes, only: int | None):
        msg = classify(lines)
        self.last_message = msg or ""
        now = time.time()
        messages = [m for m in (noncan.parse_message(line, self.protocol) for line in lines) if m]
        answers = noncan.normalize(request, messages)
        self.no_answer = msg == "NO DATA" and not answers
        for src, body in answers.items():
            rid = self.ids.response_id(src)
            if only is not None and rid != only:
                continue
            for data in isotp.segment(body, pad=0x00):
                self._queue.put(CanFrame(rid, data, False, now))
        if answers:
            self.answers += 1
        if msg in BUS_TROUBLE:
            self._queue.put(CanFrame(0, b"", False, now, error=f"OBD adapter: {msg}"))

    def _reconnect(self):
        """The link dropped (Bluetooth out of range, adapter unplugged): try once to open it again."""
        try:
            if self.stream is not None:
                self.stream.close()
        except OSError:
            pass
        try:
            self.stream.open()
            self.is_open = True
            self._init()
            self.link_error = None
        except Exception as e:
            self.is_open = False
            self.link_error = str(e) or "can't reach the OBD adapter"
            raise OSError(self.link_error) from e

    def recv(self) -> CanFrame | None:
        if self.link_error and not self.is_open:
            time.sleep(0.2)
            raise OSError(self.link_error)
        try:
            return self._queue.get(timeout=0.2)
        except queue.Empty:
            return None
