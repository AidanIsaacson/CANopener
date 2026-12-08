"""UDS (ISO 14229) message layer — a pure, protocol-only package like ``j1939`` and ``obd``.

Reads (DTCs with status, data by identifier, snapshots) and the standard negative-response codes
are built in, with KWP2000's code reads (``kwp.py``) for modules that speak that instead, where a
module listens (``target.py``: 11-bit, 29-bit, extended addressing) and a decoder that follows
any tester's conversation in plain words (``watch.py``). Bi-directional services (session
control, routines, I/O control, reset, clear) are reachable
through ``build_request`` so a user can issue the standardized ones for their equipment behind the
app's confirm-first transmit gate. No OEM identifiers are hardcoded here, and it imports nothing
from ``core/`` / ``gui/`` / ``sim/``.
"""

from . import kwp, target, watch
from .dtc import (
    FAILURE_TYPES,
    decode_uds_dtc,
    describe_code,
    did_values,
    failure_type,
    parse_dtc_by_status_mask,
    read_dtcs,
    snapshot_lines,
    state,
    status_words,
)
from .services import (
    ALL_DTC_GROUPS,
    DID_NAMES,
    IDENTIFICATION_DIDS,
    NRC,
    RDTC_SUBFUNCTIONS,
    RESET_HARD,
    RESET_KEY_OFF_ON,
    RESET_SOFT,
    RESETS,
    SERVICES,
    STATUS_BITS,
    UdsError,
    build_request,
    clear_diagnostic_information,
    diagnostic_session,
    did_name,
    did_text,
    ecu_reset,
    parse_response,
    read_data_by_identifier,
    read_dtc_by_status_mask,
    read_supported_dtcs,
    status_flags,
    tester_present,
)
from .target import Target

__all__ = [
    "SERVICES", "NRC", "STATUS_BITS", "UdsError", "build_request", "read_data_by_identifier",
    "read_dtc_by_status_mask", "tester_present", "diagnostic_session", "parse_response",
    "status_flags", "decode_uds_dtc", "parse_dtc_by_status_mask", "read_dtcs",
    "clear_diagnostic_information", "ecu_reset", "ALL_DTC_GROUPS", "RESETS", "RESET_HARD",
    "RESET_KEY_OFF_ON", "RESET_SOFT", "DID_NAMES", "IDENTIFICATION_DIDS", "RDTC_SUBFUNCTIONS", "did_name",
    "did_text", "read_supported_dtcs", "FAILURE_TYPES", "failure_type", "describe_code", "state", "status_words",
    "did_values", "snapshot_lines",
    "Target", "kwp", "target", "watch",
]
