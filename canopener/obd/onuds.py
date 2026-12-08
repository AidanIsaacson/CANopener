"""OBD on UDS (SAE J1979-2, "OBDonUDS"): the same emissions data as classic OBD-II, asked for
with UDS services. California allows it from the 2023 model year and requires it from 2027 (heavy
duty first; a few 2024 Volvo / Mack trucks already use it). Such a vehicle doesn't answer the
classic Mode 01 request at all.

The live values keep their PID numbers and layouts, carried as UDS data identifiers (ISO 14229-1
Annex C): Mode 01 PID xx is DID 0xF4xx, Mode 06 monitor xx is 0xF6xx, Mode 09 info type xx is
0xF8xx. Codes come from ReadDTCInformation 0x42 (emissions group 0x33) and are cleared with
ClearDiagnosticInformation of group 0xFFFF33.

This module translates both ways, so ``core.obd.ObdClient`` and every decoder above it work
unchanged: ``request`` turns a classic request into its UDS form, ``response`` turns the UDS
answer back into the classic form. Built from the public structure; unconfirmed (?) on a real
J1979-2 vehicle until a capture shows it.
"""

from . import dtc as _dtc

_RDBI = 0x22
DID_BASE = {0x01: 0xF400, 0x06: 0xF600, 0x09: 0xF800}
# The classic Mode 09 text info types carry a 'number of items' byte the UDS form leaves out.
_COUNTED = {0x02, 0x04, 0x06, 0x0A, 0x0D, 0x0F}
STATUS_FOR_MODE = {0x03: 0x08, 0x07: 0x04}          # stored = confirmed, pending
CLEAR = bytes([0x14, 0xFF, 0xFF, 0x33])
PERMANENT = bytes([0x19, 0x55, 0x33])               # reportWWHOBDDTCWithPermanentStatus


def request(mode: int, pid: int | None, extra: bytes = b"") -> bytes | None:
    """The UDS request for a classic one, or None when there's no translation (freeze frame)."""
    if mode in DID_BASE and pid is not None:
        did = DID_BASE[mode] | pid
        return bytes([_RDBI, did >> 8, did & 0xFF])
    if mode in STATUS_FOR_MODE:
        return bytes([0x19, 0x42, 0x33, STATUS_FOR_MODE[mode], 0xFF])
    if mode == 0x0A:
        return PERMANENT
    if mode == 0x04:
        return CLEAR
    return None


def response(mode: int, pid: int | None, data: bytes) -> bytes:
    """The classic answer a UDS answer stands for (negative answers keep their code)."""
    data = bytes(data)
    if not data:
        return data
    if data[0] == 0x7F:
        return bytes([0x7F, mode]) + data[2:3]
    if data[0] == _RDBI + 0x40 and len(data) >= 3 and mode in DID_BASE:
        body = data[3:]
        if mode == 0x09 and data[2] in _COUNTED and data[2] != 0x00:
            body = bytes([0x01]) + body
        return bytes([mode + 0x40, data[2]]) + body
    if data[0] == 0x59 and len(data) >= 2 and data[1] in (0x42, 0x55) and mode in (0x03, 0x07, 0x0A):
        codes = [c for c, *_ in parse_codes(data)]
        return bytes([mode + 0x40, len(codes)]) + b"".join(_dtc.encode_dtc(c.split("-")[0]) for c in codes)
    if data[0] == 0x54 and mode == 0x04:
        return bytes([0x44])
    return data


def parse_codes(data: bytes) -> list[tuple[str, int]]:
    """A 0x19 0x42 / 0x55 answer -> [(code with failure type 'P0420-00', status)]."""
    def decode_uds_dtc(b0, b1, b2):
        return f"{_dtc.decode_dtc(b0, b1)}-{b2:02X}"

    out = []
    if len(data) >= 2 and data[1] == 0x42:
        recs = data[6:]
        for i in range(0, len(recs) - 4, 5):
            _, b0, b1, b2, st = recs[i:i + 5]
            if (b0, b1, b2) != (0, 0, 0):
                out.append((decode_uds_dtc(b0, b1, b2), st))
    elif len(data) >= 2 and data[1] == 0x55:
        recs = data[4:]
        for i in range(0, len(recs) - 3, 4):
            b0, b1, b2, st = recs[i:i + 4]
            if (b0, b1, b2) != (0, 0, 0):
                out.append((decode_uds_dtc(b0, b1, b2), st))
    return out
