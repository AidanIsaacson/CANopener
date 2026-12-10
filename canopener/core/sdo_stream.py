"""Ask a CANopen machine's modules for their values, over and over, without getting in the way.

Most of a controller's measurements (voltages, temperatures, motor current) are never broadcast: they
only come when asked, like a car's OBD-II values. Auto finds out which a module answers
(``core.auto``, from the device library's ``"live"`` objects) and puts them in the profile
(``"reads"``); while Live data is open, ``SdoStreamer`` asks for them in turn. The answers are decoded
passively from the frames on the bus (``core.live.LiveData``), so a recorded log replays them too.

Reads only (SDO uploads), one at a time, and polite about it:

* **A budget.** A read is two frames. They may take ``SHARE`` of the bitrate (3 %: about 14 reads a
  second at 125k), less when the machine's own traffic has the bus busy, and none when it's nearly full
  (``allowed``).
* **The machine's own questions go first.** A display may be reading the same node, and a node can only
  answer one at a time: on a Hyster R30XM3 (capture 20261209_112109) the traction controller refused
  its display's question while we were reading it. ``Manners`` hears those questions: it waits while
  one is unanswered, and when they come regularly it keeps clear of the next one.
* **No nagging.** A value the node refuses isn't asked for again; a node that doesn't answer is left
  alone for a while.

Standard library only.
"""

import threading
import time
from collections import deque
from itertools import cycle

from ..canopen import cob
from . import interfaces
from .canopen import CanopenClient, SdoAbort, SdoError
from .obd_stream import BACKGROUND_EVERY, plan

SHARE = 0.03            # of the bitrate, for our questions and their answers
READ_BITS = 270         # a question and its answer: two 8-byte frames with stuffing
TOP_RATE = 25.0         # reads a second, however fast the bus
BUSY, FULL = 0.60, 0.80  # of the bitrate in use: above BUSY ask at a quarter of the rate, above FULL not at all
TIMEOUT = 0.3
LEAVE_ALONE = 10.0      # seconds, after a node didn't answer
CLEAR = 0.04            # keep this far from the machine's own next question to the same node
WAIT_FOR_ANSWER = 0.5   # its question counts as unanswered for no longer than this


def allowed(bitrate: int, load: float) -> float:
    """Reads a second we may send at this ``bitrate`` with the bus ``load`` (0-1) already on it."""
    if load >= FULL:
        return 0.0
    rate = min(TOP_RATE, SHARE * (bitrate or 125000) / READ_BITS)
    return rate / 4 if load >= BUSY else rate


def wanted(model, reads, only_picked: bool = False) -> list[tuple[int, int, int]]:
    """What to ask for, in turn: every value, the picked ones first. ``only_picked``: they're all
    that's on screen, so they come round most often, with one of the others after every
    ``BACKGROUND_EVERY``: nothing on the list ever stands still (the same rule as on a car)."""
    picked = [model.rows[k].sig.read for k in model.selected if k in model.rows]
    first, rest = plan([sig.read for sig in reads], [r for r in picked if r is not None], only_picked)
    if not rest:
        return first
    rounds = max(len(rest), len(first))         # long enough for every value to have its turn
    out, turn = [], cycle(first)
    for i in range(rounds):
        out += [next(turn) for _ in range(BACKGROUND_EVERY)] + [rest[i % len(rest)]]
    return out


class Manners:
    """When may node ``n`` be asked? Fed every frame of the bus; ours are marked ``tx``."""

    def __init__(self):
        self._asked: dict[int, deque] = {}      # node -> when the machine itself asked it lately
        self._open: dict[int, float] = {}       # node -> its question that isn't answered yet

    def feed(self, fr):
        if fr.extended or fr.error or fr.tx:
            return
        kind, node = cob.classify(fr.can_id)
        if kind == "sdo_rx":
            self._asked.setdefault(node, deque(maxlen=5)).append(fr.timestamp)
            self._open[node] = fr.timestamp
        elif kind == "sdo_tx":
            self._open.pop(node, None)

    def clear_to_ask(self, node: int, now: float) -> bool:
        asked = self._open.get(node)
        if asked is not None and now - asked < WAIT_FOR_ANSWER:
            return False
        due = self.next_question(node)
        return due is None or not -CLEAR < due - now < CLEAR

    def next_question(self, node: int) -> float | None:
        """When the machine's next question to ``node`` is due, if they come at a steady pace."""
        times = list(self._asked.get(node, ()))
        if len(times) < 3:
            return None
        gaps = [b - a for a, b in zip(times, times[1:])]
        mean = sum(gaps) / len(gaps)
        if mean < 4 * CLEAR or max(abs(g - mean) for g in gaps) > 0.1 * mean:
            return None                         # too quick or too irregular to step around
        return times[-1] + mean


class SdoStreamer:
    def __init__(self, session, bitrate: int = 0):
        self.session = session
        self.bitrate = bitrate or self._read_bitrate() or 125000        # unknown: the slowest we meet
        self.todo: list[tuple[int, int, int]] = []      # (node, index, sub); replace it any time
        self.refused: set[tuple[int, int, int]] = set()
        self.rate = 0.0                 # answers a second
        self.load = 0.0                 # of the bitrate in use, ours included
        self.held = ""                  # why it isn't asking just now, for the screen
        self.manners = Manners()
        self._quiet: dict[int, float] = {}      # node -> leave it alone until
        self._running = False
        self._thread: threading.Thread | None = None

    def _read_bitrate(self) -> int:
        """What the interface is set to, where Linux can say."""
        channel = str(getattr(getattr(self.session, "backend", None), "channel", "") or "")
        try:
            return interfaces.current_bitrate(channel) or 0 if channel.startswith("can") else 0
        except OSError:
            return 0

    @property
    def available(self) -> bool:
        return self.session is not None and not self.session.listen_only

    @property
    def running(self) -> bool:
        return self._running

    def start(self, todo=None):
        if todo is not None:
            self.todo = list(todo)
        if self._running or not self.available:
            return
        self._running = True
        self.session.add_listener(self.manners.feed)
        self._thread = threading.Thread(target=self._loop, name="sdo-stream", daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=2.0)
        self._thread = None
        self.rate, self.held = 0.0, ""
        self.session.remove_listener(self.manners.feed)

    def _traffic(self) -> float:
        """Bits on the bus so far (11-bit frames, with typical stuffing)."""
        s = self.session
        return s.frame_count * 54 + s.bytes_count * 9.6

    def _next(self, at: int) -> tuple[tuple | None, int]:
        """The next value that may be asked for now, going round from position ``at``."""
        todo, now = [x for x in self.todo if x not in self.refused], time.time()
        for i in range(len(todo)):
            item = todo[(at + i) % len(todo)]
            if self._quiet.get(item[0], 0.0) <= now and self.manners.clear_to_ask(item[0], now):
                return item, (at + i + 1) % len(todo)
        return None, at

    def _loop(self):
        client = CanopenClient(self.session, timeout=TIMEOUT)
        at, answers, t0, bits = 0, 0, time.time(), self._traffic()
        try:
            while self._running:
                now = time.time()
                if now - t0 >= 1.0:
                    total = self._traffic()
                    self.load = (total - bits) / (now - t0) / self.bitrate
                    self.rate, answers, t0, bits = answers / (now - t0), 0, now, total
                rate = allowed(self.bitrate, self.load)
                self.held = "" if rate else f"the bus is {self.load:.0%} busy"
                item, at = self._next(at) if rate else (None, at)
                if item is None:
                    time.sleep(0.02)
                    continue
                try:
                    client.upload(*item)
                    answers += 1
                except SdoAbort as e:
                    if not str(f"{e.code:08X}").startswith("0800"):     # 0800xxxx: "not just now"
                        self.refused.add(item)
                except SdoError:
                    self._quiet[item[0]] = time.time() + LEAVE_ALONE
                time.sleep(max(0.0, 1.0 / rate - (time.time() - now)))
        finally:
            client.close()
