"""UDS / ISO 14229 trouble codes.

A UDS DTC is 3 bytes: the first two are the same P/C/B/U code the OBD-II 2-byte form encodes
(ISO 15031-6 / SAE J2012), and the third is a failure-type byte (FTB) — e.g. P0133-00. Each code
in a ReadDTCInformation response is followed by a 1-byte status (the standard status bits).
"""

from ..obd.dtc import decode_dtc
from .services import parse_response, status_flags

# The failure-type byte: what kind of fault, the same for every code (ISO 14229-1 / SAE J2012).
# The first digit is the category; these are the types that turn up most.
FAILURE_CATEGORIES = {
    0x0: "general failure", 0x1: "electrical failure", 0x2: "signal failure (frequency / pulse)",
    0x3: "signal failure (PWM)", 0x4: "internal failure", 0x5: "programming failure",
    0x6: "algorithm-based failure", 0x7: "mechanical failure", 0x8: "bus signal / message failure",
    0x9: "component failure",
}
FAILURE_TYPES = {
    0x00: "no sub-type", 0x01: "general electrical failure", 0x02: "general signal failure",
    0x04: "internal failure", 0x07: "mechanical failure", 0x08: "bus signal / message failure",
    0x09: "component failure",
    0x11: "short to ground", 0x12: "short to battery", 0x13: "open circuit",
    0x14: "short to ground or open", 0x15: "short to battery or open", 0x16: "voltage below threshold",
    0x17: "voltage above threshold", 0x1C: "voltage out of range", 0x1F: "intermittent circuit",
    0x29: "signal invalid", 0x31: "no signal", 0x38: "signal frequency incorrect",
    0x41: "checksum failure", 0x42: "memory failure", 0x44: "data memory failure",
    0x45: "program memory failure", 0x46: "calibration / parameter memory failure", 0x47: "watchdog failure",
    0x49: "internal electronic failure", 0x4B: "over temperature",
    0x51: "not programmed", 0x54: "missing calibration", 0x55: "not configured",
    0x62: "signal compare failure", 0x64: "signal plausibility failure",
    0x71: "actuator stuck", 0x72: "actuator stuck open", 0x73: "actuator stuck closed",
    0x81: "invalid data received", 0x82: "alive counter incorrect", 0x83: "signal protection (checksum) incorrect",
    0x86: "signal invalid", 0x87: "missing message", 0x88: "bus off",
    0x92: "performance or incorrect operation", 0x96: "component internal failure",
    0x97: "component or system operation obstructed", 0x98: "component or system over temperature",
}


def failure_type(ftb: int) -> str:
    """What a code's last byte says about the kind of fault ("short to ground"), or its
    category when the exact type isn't in the table."""
    return FAILURE_TYPES.get(ftb) or FAILURE_CATEGORIES.get(ftb >> 4, "")


def decode_uds_dtc(b0: int, b1: int, b2: int) -> str:
    """3-byte UDS DTC -> "P0133-00" (the OBD-style code plus the failure-type byte)."""
    return f"{decode_dtc(b0, b1)}-{b2:02X}"


def parse_dtc_by_status_mask(payload: bytes) -> list[tuple[str, int, list[str]]]:
    """Parse a ReadDTCInformation (0x19 / sub-function 0x02) *payload* (the bytes after the echoed
    service id). Layout: sub-function echo, status-availability mask, then records of 3 DTC bytes +
    1 status byte. Returns ``[(code, status_byte, [flag names])]``."""
    if len(payload) < 2:
        return []
    body = payload[2:]              # skip the echoed sub-function and the availability mask
    out = []
    for i in range(0, len(body) - 3, 4):
        b0, b1, b2, status = body[i:i + 4]
        if (b0, b1, b2) == (0, 0, 0):
            continue
        out.append((decode_uds_dtc(b0, b1, b2), status, status_flags(status)))
    return out


def read_dtcs(response: bytes) -> list[tuple[str, int, list[str]]]:
    """From a full 0x19 response (starting 0x59): the list of (code, status, flags)."""
    return parse_dtc_by_status_mask(parse_response(0x19, response))


# --- plain words ---------------------------------------------------------------------------

def describe_code(code: str) -> str:
    """'C0035-13' -> 'Right Front Wheel Speed Sensor Supply: open circuit'. The code's own text
    from the code book (generic codes) or its subsystem (a maker's own), then the failure type."""
    from ..obd.dtc import describe_dtc
    base, _, ftb = code.partition("-")
    text = describe_dtc(base)
    kind = failure_type(int(ftb, 16)) if ftb else ""
    return f"{text}: {kind}" if kind and kind != "no sub-type" else text


def state(status: int) -> str:
    """One word for a code's state, from its status byte: 'Active' (failing now), 'Stored'
    (confirmed), 'Pending' (failed, not confirmed yet), 'History' (failed since the codes were
    last cleared, passing now) or '' (none of those)."""
    if status & 0x01:
        return "Active"
    if status & 0x08:
        return "Stored"
    if status & 0x04:
        return "Pending"
    if status & 0x20:
        return "History"
    return ""


STATUS_WORDS = [(0x01, "failing now"), (0x08, "stored"), (0x04, "pending"), (0x80, "warning light on"),
                (0x02, "failed this drive"), (0x20, "failed since codes were cleared"),
                (0x10, "self-test not run since codes were cleared"), (0x40, "self-test not run this drive")]


def status_words(status: int) -> list[str]:
    return [w for bit, w in STATUS_WORDS if status & bit]


# --- snapshot (freeze frame) records: ReadDTCInformation 0x03 / 0x04 ------------------------

def read_snapshot_ids() -> bytes:
    """Which codes have a snapshot record (0x19 0x03)."""
    return bytes([0x19, 0x03])


def read_snapshot(code: str, record: int = 0xFF) -> bytes:
    """The snapshot record(s) of one code (0x19 0x04 <code, 3 bytes> <record>; 0xFF = all)."""
    from ..obd.dtc import encode_dtc
    base, _, ftb = code.partition("-")
    return bytes([0x19, 0x04]) + encode_dtc(base) + bytes([int(ftb or "0", 16), record & 0xFF])


def parse_snapshot_ids(response: bytes) -> list[tuple[str, int]]:
    """``59 03 [code(3) record]...`` -> [(code, record number)]."""
    body = parse_response(0x19, response)[1:]
    return [(decode_uds_dtc(*body[i:i + 3]), body[i + 3]) for i in range(0, len(body) - 3, 4)]


def did_length(did: int) -> int | None:
    """How many data bytes a data identifier carries, where the standard fixes it: the OBD-II
    PIDs as UDS identifiers (0xF4xx, J1979-2) take their PID's length."""
    if 0xF400 <= did <= 0xF4FF:
        from ..obd.pids import PIDS
        p = PIDS.get(did & 0xFF)
        return p.nbytes if p else None
    return None


def parse_snapshot(response: bytes, lengths: dict[int, int] | None = None) -> dict:
    """``59 04 <code(3)> <status> [record count [DID data]...]...`` -> {"code", "status", "records":
    [{"record", "values": [(did, data)], "rest": bytes}]}. A data identifier's length must be
    known to find the next one (``did_length``, or ``lengths`` from a vehicle library): the first
    unknown one ends that record, and what's left of it is kept raw in ``rest``."""
    body = parse_response(0x19, response)
    out = {"code": decode_uds_dtc(*body[1:4]) if len(body) >= 4 else "", "status": body[4] if len(body) > 4 else 0,
           "records": []}
    i = 5
    while i + 1 < len(body):
        rec, n = body[i], body[i + 1]
        i += 2
        values, rest = [], b""
        for _ in range(n):
            if i + 2 > len(body):
                break
            did = (body[i] << 8) | body[i + 1]
            size = (lengths or {}).get(did) or did_length(did)
            if size is None:
                rest = bytes(body[i:])
                i = len(body)
                break
            values.append((did, bytes(body[i + 2:i + 2 + size])))
            i += 2 + size
        out["records"].append({"record": rec, "values": values, "rest": rest})
        if rest:
            break
    return out


def _number(v: float) -> str:
    return f"{v:g}" if abs(v) >= 0.01 or v == 0 else f"{v:.4g}"


def did_values(did: int, data: bytes, known: dict | None = None) -> list[str]:
    """One data identifier's value in words: an OBD-II PID as 0xF4xx through its standard
    decoding, a standard identification DID as text, one from a vehicle library's ``dids``
    ({did: {"name", "len", "mul", "div", "add", "unit"}}) by its scaling, else the bytes in hex."""
    from .services import DID_NAMES
    if 0xF400 <= did <= 0xF4FF:
        from ..obd.pids import PIDS
        p = PIDS.get(did & 0xFF)
        if p is not None:
            try:
                return [f"{n}: {v if isinstance(v, str) else _number(v)}{(' ' + u) if u else ''}"
                        for n, v, u in p.values(data)]
            except ValueError:
                pass
    spec = (known or {}).get(did)
    if spec:
        name = spec.get("name") or f"0x{did:04X}"
        if data and any(k in spec for k in ("mul", "div", "add")):
            raw = int.from_bytes(data, "big", signed=bool(spec.get("signed")))
            v = raw * float(spec.get("mul", 1)) / float(spec.get("div", 1) or 1) + float(spec.get("add", 0))
            unit = spec.get("unit", "")
            return [f"{name}: {_number(v)}{(' ' + unit) if unit else ''}"]
        return [f"{name}: {data.hex(' ').upper()}"]
    name = DID_NAMES.get(did, f"0x{did:04X}")
    text = data.strip(b"\x00\xff ")
    if text and all(0x20 <= b < 0x7F for b in text):
        return [f"{name}: {text.decode('ascii')}"]
    return [f"{name}: {data.hex(' ').upper() or '(empty)'}"]


def snapshot_lines(snap: dict, known: dict | None = None) -> list[str]:
    """A ``parse_snapshot`` result in words, one line per value."""
    out = []
    for rec in snap.get("records", []):
        out.append(f"Snapshot record {rec['record']}:")
        for did, data in rec["values"]:
            out += ["  " + line for line in did_values(did, data, known)]
        if rec.get("rest"):
            out.append(f"  not decoded (an identifier of unknown length): {rec['rest'].hex(' ').upper()}")
    return out or ["No snapshot stored for this code."]


# --- WWH-OBD / OBD on UDS (SAE J1979-2): ReadDTCInformation 0x42 ------------------------------

EMISSIONS_GROUP = 0x33      # the functional group of the emissions-related system


def read_wwh_obd_dtcs(status_mask: int = 0x08, severity_mask: int = 0xFF) -> bytes:
    """``19 42 33 <status mask> <severity mask>``: the emissions codes of a J1979-2 vehicle (status
    0x08 = confirmed, 0x04 = pending)."""
    return bytes([0x19, 0x42, EMISSIONS_GROUP, status_mask & 0xFF, severity_mask & 0xFF])


def parse_wwh_obd_dtcs(response: bytes) -> list[tuple[str, int, int]]:
    """``59 42 33 <status avail> <severity avail> <format> [severity code(3) status]...`` ->
    [(code, status, severity)]. Layout by ISO 14229-1; unconfirmed (?) until a J1979-2 capture."""
    body = parse_response(0x19, response)
    recs = body[5:]
    out = []
    for i in range(0, len(recs) - 4, 5):
        sev, b0, b1, b2, st = recs[i:i + 5]
        if (b0, b1, b2) != (0, 0, 0):
            out.append((decode_uds_dtc(b0, b1, b2), st, sev))
    return out
