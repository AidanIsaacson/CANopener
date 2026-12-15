"""Where a diagnostic module listens and answers on CAN: its request and response IDs, and the
ISO-TP addressing style (ISO 15765-2).

* **Normal, 11-bit** (most cars): request on one ID, answer on another, usually request + 8
  (engine 0x7E0 -> 0x7E8, a Ford or Mazda ABS 0x760 -> 0x768). Some makers use another offset.
* **Normal fixed, 29-bit**: ``0x18DA<target><tester>`` out, ``0x18DA<tester><target>`` back, the
  tester being 0xF1 (Honda's chassis modules, the 29-bit OBD-II cars).
* **Extended addressing**: one shared ID, the module's address in the first byte of every frame
  (some Toyota modules behind 0x750, BMW's 0x6F1). Leaves six bytes a frame.

Pure: no CAN backend, no app imports.
"""

from dataclasses import dataclass

TESTER = 0xF1


@dataclass(frozen=True)
class Target:
    request_id: int
    response_id: int
    extended: bool = False              # 29-bit IDs
    address: int | None = None          # extended addressing: the first byte of every request frame
    reply_address: int | None = None    # ... and of every answer frame (default: the same as ``address``)

    @property
    def rx_address(self) -> int | None:
        return self.address if self.reply_address is None else self.reply_address

    @property
    def room(self) -> int:
        """Data bytes in one frame after the address byte, if any."""
        return 6 if self.address is not None else 7

    def label(self) -> str:
        """'7B0', '18DA28F1', '750.0F' (an extended address after the dot)."""
        head = f"{self.request_id:08X}" if self.extended else f"{self.request_id:03X}"
        return f"{head}.{self.address:02X}" if self.address is not None else head

    def pair(self) -> str:
        """'7E0/7E8': asked on, answers on (the Codes and Live pages name a module by its answer). ASCII:
        not every font on the handheld has an arrow."""
        rx = f"{self.response_id:08X}" if self.extended else f"{self.response_id:03X}"
        if self.rx_address is not None:
            rx += f".{self.rx_address:02X}"
        return f"{self.label()}/{rx}"

    def to_dict(self) -> dict:
        d = {"tx": self.label().split(".")[0], "rx": f"{self.response_id:08X}" if self.extended
             else f"{self.response_id:03X}"}
        if self.address is not None:
            d["ext"] = f"{self.address:02X}"
        if self.reply_address is not None:
            d["rx_ext"] = f"{self.reply_address:02X}"
        return d


def normal(request_id: int, offset: int = 8) -> Target:
    """An 11-bit module answering on its request ID + ``offset``."""
    return Target(request_id, (request_id + offset) & 0x7FF)


def fixed29(address: int, tester: int = TESTER) -> Target:
    """A 29-bit normal-fixed module at ``address`` (0x18DA<addr><tester> / 0x18DA<tester><addr>)."""
    return Target(0x18DA0000 | (address << 8) | tester, 0x18DA0000 | (tester << 8) | address, extended=True)


def is_fixed29(can_id: int) -> bool:
    return (can_id & 0x1FFF0000) == 0x18DA0000


def parse(text: str, offset: int = 8) -> Target:
    """'7B0', '7B0:7B8', '18DA28F1', '750.0F', '750.0F:758' -> a Target. Raises ValueError."""
    text = text.strip().upper().replace("0X", "")
    rx = None
    if ":" in text:
        text, rx_text = text.split(":", 1)
        rx = int(rx_text.split(".")[0], 16)
    addr = None
    if "." in text:
        text, a = text.split(".", 1)
        addr = int(a, 16)
    rid = int(text, 16)
    if len(text) > 3 or rid > 0x7FF:
        if rx is None:
            if not is_fixed29(rid):
                raise ValueError(f"{text}: a 29-bit ID that isn't 18DAxxF1 needs its answer ID too (TX:RX)")
            return fixed29((rid >> 8) & 0xFF, rid & 0xFF)
        return Target(rid, rx, extended=True, address=addr)
    return Target(rid, rx if rx is not None else (rid + offset) & 0x7FF, address=addr)
