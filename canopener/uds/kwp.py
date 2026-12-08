"""KWP2000 (ISO 14230-3) diagnostic services, the ones a scan tool reads codes with, for modules
that speak KWP2000 over CAN (ISO 15765-3 transport, the same ISO-TP framing as UDS) or on the
K-line. Many 2000s-2010s chassis and body modules answer these instead of UDS.

Like UDS a request is the service byte then its parameters, a positive answer the service + 0x40,
a refusal ``7F <service> <code>``. The codes are two bytes (the same P/C/B/U form as OBD-II) with
a status byte after each. Pure: no transport, no app imports.
"""

from ..obd.dtc import decode_dtc

READ_DTC_BY_STATUS = 0x18
READ_STATUS_OF_DTC = 0x17
CLEAR_DTC = 0x14
READ_ECU_IDENTIFICATION = 0x1A
READ_DATA_BY_LOCAL_ID = 0x21
START_SESSION = 0x10
TESTER_PRESENT = 0x3E

SERVICES = {
    0x10: "StartDiagnosticSession", 0x11: "ECUReset", 0x12: "ReadFreezeFrameData", 0x13: "ReadDiagnosticTroubleCodes",
    0x14: "ClearDiagnosticInformation", 0x17: "ReadStatusOfDiagnosticTroubleCodes",
    0x18: "ReadDiagnosticTroubleCodesByStatus", 0x1A: "ReadEcuIdentification", 0x20: "StopDiagnosticSession",
    0x21: "ReadDataByLocalIdentifier", 0x22: "ReadDataByCommonIdentifier", 0x23: "ReadMemoryByAddress",
    0x27: "SecurityAccess", 0x30: "InputOutputControlByLocalIdentifier", 0x31: "StartRoutineByLocalIdentifier",
    0x3B: "WriteDataByLocalIdentifier", 0x3E: "TesterPresent",
}
ALL_GROUPS = 0xFF00         # groupOfDTC: every code

# The status byte that follows each code (ISO 14230-3). Bits 6-5 are the storage state, bit 7 the
# warning lamp. Read by the standard's layout: unconfirmed (?) on real modules until a capture
# shows it.
STORAGE = {0b00: "", 0b01: "stored, not present now", 0b10: "intermittent", 0b11: "present now"}


def read_dtcs_by_status(status: int = 0x02, group: int = ALL_GROUPS) -> bytes:
    """``18 <status> <group hi> <group lo>``: status 0x02 asks for every stored code, 0x00 for the
    ones present now (modules differ in which they accept)."""
    return bytes([READ_DTC_BY_STATUS, status & 0xFF, (group >> 8) & 0xFF, group & 0xFF])


def clear_dtcs(group: int = ALL_GROUPS) -> bytes:
    return bytes([CLEAR_DTC, (group >> 8) & 0xFF, group & 0xFF])


def read_identification(option: int) -> bytes:
    return bytes([READ_ECU_IDENTIFICATION, option & 0xFF])


def status_words(status: int) -> list[str]:
    out = [w for w in [STORAGE.get((status >> 5) & 0b11, "")] if w]
    if status & 0x80:
        out.append("warning light on")
    return out


def state(status: int) -> str:
    """One word for a code's state: 'Active', 'Intermittent' or 'Stored'."""
    s = (status >> 5) & 0b11
    return {0b11: "Active", 0b10: "Intermittent"}.get(s, "Stored")


def parse_dtcs(response: bytes) -> list[tuple[str, int, list[str]]]:
    """``58 <count> [code hi, code lo, status] ...`` -> [(code, status, words)]. Raises ValueError
    on anything that isn't a positive 0x18 answer."""
    if not response or response[0] != READ_DTC_BY_STATUS + 0x40:
        raise ValueError("not a ReadDiagnosticTroubleCodesByStatus answer")
    body = response[2:]
    out = []
    for i in range(0, len(body) - 2, 3):
        b0, b1, st = body[i], body[i + 1], body[i + 2]
        if b0 == 0 and b1 == 0:
            continue
        out.append((decode_dtc(b0, b1), st, status_words(st)))
    return out


def option_name(option: int) -> str:
    """What an identification option holds. KWP2000's recommended options 0x80-0x9F use the
    numbers UDS later kept as data identifiers F180-F19F (0x8A system supplier, 0x90 VIN ...);
    a maker may use them its own way, so the number goes with the name."""
    from .services import DID_NAMES
    name = DID_NAMES.get(0xF100 | option) if 0x80 <= option <= 0x9F else None
    return f"{name} (KWP 0x{option:02X})" if name else f"Identification 0x{option:02X}"


def identification_text(response: bytes) -> tuple[int, str] | None:
    """``5A <option> <data>`` -> (option, text or hex)."""
    if len(response) < 2 or response[0] != READ_ECU_IDENTIFICATION + 0x40:
        return None
    data = bytes(response[2:])
    stripped = data.strip(b"\x00\xff ")
    if stripped and all(0x20 <= b < 0x7F for b in stripped):
        return response[1], stripped.decode("ascii")
    return response[1], data.hex(" ").upper()
