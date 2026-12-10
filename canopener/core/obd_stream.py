"""Keep an OBD-II car talking: poll a list of (module, PID) in a background thread.

A car's diagnostic port only carries live values when a tester asks, so a live view (or a
capture that's recording) needs a loop asking for them. The answers are decoded passively by
``core.live.ObdLiveData`` from the frames on the bus, so this only sends requests.

``todo`` is asked round and round. ``background`` holds values that only need to stay fresh: one of
them is asked after every ``BACKGROUND_EVERY`` from ``todo``, so watching a few values is fast (a
K-line car answers about four to eight questions a second) and nothing on the list stands still.

``codes_every``: also read the stored and pending codes and the monitor status that often (0: no).
Set while a log records, so the log has the car's codes, and one that sets on the drive has its time.

Both front-ends use it. ``extra`` adds the commands of an installed OBDb signalset (``core.obdb``),
each asked at its own interval (its ``freq``).
"""

import threading
import time

from ..obd import MODE_PENDING_DTCS, MODE_STORED_DTCS
from .obdb import due as obdb_due

POLL_GAP = 0.01         # between requests: ~100/s at most, polite to a busy gateway
LOG_CODES_EVERY = 30.0  # seconds between code checks while a log records (about 3 % of a K-line's time)
FIXED_PIDS = {0x13, 0x1C, 0x1D}     # which O2 sensors, which OBD standard: facts about the car, not readings
FIXED_EVERY = 30.0      # seconds between asking those again, so they're in a log too
BACKGROUND_EVERY = 4    # one background value per this many from the main list


def plan(offered: list, first: list, only_first: bool) -> tuple[list, list]:
    """(todo, background) from what the car offers and the values wanted first. ``only_first``:
    the wanted ones are what's on screen, so the rest go in the background; else everything is
    asked alike, the wanted ones leading each round."""
    first = list(dict.fromkeys(first))
    rest = [x for x in dict.fromkeys(offered) if x not in first]
    return (first, rest) if first and only_first else (first + rest, [])


class ObdStreamer:
    def __init__(self, client, gap: float = POLL_GAP):
        self.client = client            # core.obd.ObdClient
        self.gap = gap
        self.todo: list[tuple[int, int]] = []     # (module response id, PID); replace it any time
        self.background: list[tuple[int, int]] = []    # kept fresh, one at a time, between todo's
        self._bg_i = self._bg_wait = 0
        self._fixed_t: dict = {}        # (module, PID) of a fixed value -> when it last answered
        self.codes_every = 0.0
        self._codes_t = 0.0             # when the codes were last read (0: not yet)
        self.extra: list = []           # core.obdb.Command: an installed signalset's values, asked too
        self._clients: dict = {}
        self._last: dict = {}           # id(OBDb command) -> when it was last asked (each has its own interval)
        self.rate = 0.0                 # answers per second
        self._running = False
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        return self._running

    def start(self, todo: list[tuple[int, int]] | None = None):
        if todo is not None:
            self.todo = list(todo)
        if self._running or not self.client.available:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="obd-stream", daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=2.0)
        self._thread = None
        self.rate = 0.0

    def _ask(self, cmd) -> bool:
        """One OBDb command (a read); the answer is decoded passively like the PIDs'."""
        from . import obdb
        self._last[id(cmd)] = time.time()
        try:
            return bool(obdb.ask(obdb.client_for(self.client.session, cmd, self._clients, 0.3), cmd, 0.3))
        except Exception:               # noqa: BLE001 - unanswered or refused: try again next round
            return False

    def _read(self, item) -> int:
        fixed = item[1] in FIXED_PIDS
        if fixed and time.time() - self._fixed_t.get(item, 0.0) < FIXED_EVERY:
            time.sleep(self.gap)            # (nothing else to ask: don't spin)
            return 0
        got = self.client.read_pid(*item) is not None
        if fixed and got:
            self._fixed_t[item] = time.time()
        time.sleep(self.gap)
        return int(got)

    def _read_background(self) -> int:
        """The next background value, when its turn has come."""
        bg = list(self.background)
        self._bg_wait += 1
        if not bg or self._bg_wait < BACKGROUND_EVERY:
            return 0
        self._bg_wait = 0
        self._bg_i = (self._bg_i + 1) % len(bg)
        return self._read(bg[self._bg_i])

    def _read_codes(self):
        if not self.codes_every:
            self._codes_t = 0.0
        elif time.time() - self._codes_t >= self.codes_every:
            self._codes_t = time.time()
            for mode in (MODE_STORED_DTCS, MODE_PENDING_DTCS):
                self.client.query_all(mode)
            self.client.read_readiness()

    def _loop(self):
        n, t0 = 0, time.time()
        try:
            while self._running:
                todo, extra = list(self.todo), obdb_due(list(self.extra), self._last)
                if not todo and not extra:
                    time.sleep(0.05 if self.extra else 0.2)
                self._read_codes()
                for item in todo:
                    if not self._running:
                        break
                    n += self._read(item) + self._read_background()
                for cmd in extra:
                    if not self._running:
                        break
                    n += self._ask(cmd)
                    time.sleep(self.gap)
                if time.time() - t0 >= 1.0:
                    self.rate, n, t0 = n / (time.time() - t0), 0, time.time()
        finally:
            for c in self._clients.values():
                c.close()
            self._clients = {}
