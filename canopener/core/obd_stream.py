"""Keep an OBD-II car talking: poll a list of (module, PID) in a background thread.

A car's diagnostic port only carries live values when a tester asks, so a live view (or a
capture that's recording) needs a loop asking for them. The answers are decoded passively by
``core.live.ObdLiveData`` from the frames on the bus, so this only sends requests.

Both front-ends use it. ``extra`` adds the commands of an installed OBDb signalset (``core.obdb``),
each asked at its own interval (its ``freq``).
"""

import threading
import time

from .obdb import due as obdb_due

POLL_GAP = 0.01         # between requests: ~100/s at most, polite to a busy gateway


class ObdStreamer:
    def __init__(self, client, gap: float = POLL_GAP):
        self.client = client            # core.obd.ObdClient
        self.gap = gap
        self.todo: list[tuple[int, int]] = []     # (module response id, PID); replace it any time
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

    def _loop(self):
        n, t0 = 0, time.time()
        try:
            while self._running:
                todo, extra = list(self.todo), obdb_due(list(self.extra), self._last)
                if not todo and not extra:
                    time.sleep(0.05 if self.extra else 0.2)
                for ecu, pid in todo:
                    if not self._running:
                        break
                    if self.client.read_pid(ecu, pid) is not None:
                        n += 1
                    time.sleep(self.gap)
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
