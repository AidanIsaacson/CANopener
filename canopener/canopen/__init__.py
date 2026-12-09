"""CANopen (CiA 301) over 11-bit CAN: the protocol controllers on forklifts and other battery
machines often speak (Curtis, ZAPI and many more, with their own message layouts on top).

COB-ID classification (``cob``), NMT states and commands (``nmt``), EMCY errors with the standard
meanings (``emcy``), SDO frames and abort codes (``sdo``), standard object dictionary entries
(``objects``), and a passive decoder that follows all of it from frames (``sniffer``). Building an
NMT command or SDO read is here; sending one is the client's job (``core/canopen.py``), and the
commands go behind a confirmation.

Like ``j1939/`` this package imports nothing from ``core/``, ``gui/`` or ``sim/``.
"""

from . import cob, emcy, nmt, objects, sdo
from .sniffer import CanopenSniffer, CobStats, EmcyEvent, NodeInfo

__all__ = ["cob", "emcy", "nmt", "objects", "sdo", "CanopenSniffer", "CobStats", "EmcyEvent", "NodeInfo"]


def node_name(node: int, with_hex: bool = True) -> str:
    """'Node 05 Traction controller' using the active profile's names (``NODE_OVERRIDES``)."""
    label = NODE_OVERRIDES.get(node, "")
    if not with_hex:
        return label or f"Node {node:02X}"
    return f"Node {node:02X} {label}".rstrip()


# Names for node IDs from the active machine profile (``"nodes"``), filled by core.profiles.
NODE_OVERRIDES: dict[int, str] = {}

# What a node's own error codes mean once it's known what device it is (core.devices, set by Auto
# or by a profile's "devices"): node ID -> function(code) returning text, or None if it doesn't know.
NODE_FAULTS: dict = {}
# The active profile's "reads": values its modules only give when asked (j1939.signals.Signal with
# ``read`` set). Set by core.profiles.apply, decoded by core.live, asked for by core.sdo_stream.
READS: list = []


def fault_text(node: int, code: int, extra: int | None = None) -> str:
    """An EMCY / error-history code in words: the node's device first, then the CiA 301 class.
    ``extra``: a history entry's high 16 bits, which some makers' numbers need (``core.devices``)."""
    fn = NODE_FAULTS.get(node)
    text = fn(code, extra) if fn is not None else None
    return text or emcy.describe(code)
