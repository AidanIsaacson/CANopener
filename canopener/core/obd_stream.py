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
each asked at its own interval (its ``freq``), the longest-waiting first, for as long as that round
of ``todo`` took (``EXTRA_SHARE`` of it, at least ``EXTRA_MIN`` s), so both keep a pace. A
signalset covers a model's whole run of years and engines, so a given car refuses many of its
values: one a module refuses as not supported (``REFUSED_FOR_GOOD``) isn't asked again, one that
goes unanswered ``SILENT_AFTER`` times running is asked only every ``SILENT_EVERY`` seconds, and a
module that answers nothing at all (the signalset's address for other years, say) gets one of its
commands asked that often as a probe, and all of them again once it answers. ``not_asked()`` says
which and why; ``learned()`` / ``recall()`` carry it over to the car's next connection
(``core.car_memory``), and ``forget()`` starts over.

``extra_first`` (OBDb signal ids: the picked values) are asked every round, before the rest; with
``extra_only_first`` (only the picks on screen) the rest get one ask a round, in the background,
like ``background`` does for the PIDs.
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
EXTRA_SHARE = 1.0       # OBDb asks get this much of the time a round of the main list took ...
EXTRA_MIN = 1.0         # ... and at least this many seconds
REFUSED_FOR_GOOD = {0x11, 0x12, 0x31}    # service / sub-function not supported, request out of range
SILENT_AFTER = 3        # unanswered this many times running: an OBDb value is asked only now and then
SILENT_EVERY = 60.0     # ... this often


def plan(offered: list, first: list, only_first: bool) -> tuple[list, list]:
    """(todo, background) from what the car offers and the values wanted first. ``only_first``:
    the wanted ones are what's on screen, so the rest go in the background; else everything is
    asked alike, the wanted ones leading each round."""
    first = list(dict.fromkeys(first))
    rest = [x for x in dict.fromkeys(offered) if x not in first]
    return (first, rest) if first and only_first else (first + rest, [])


LISTEN_EVERY, LISTEN_S = 1.5, 0.25      # broadcast values: a quarter second of the bus this often


class BusListener:
    """Hears a car's bus through an OBD adapter, on and on, for the Profile builder and the bus explorer. An
    adapter either asks or listens, so nothing is asked meanwhile; nothing is sent. ``listen``:
    ``ElmBackend.listen``, which delivers what it hears like any other frame."""

    PIECE = 1.0             # seconds at a time, so it stops soon after it's told to

    def __init__(self, listen):
        self.listen = listen
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="bus-listen", daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread is not threading.current_thread():
            self._thread.join(timeout=self.PIECE + 2.0)

    def _loop(self):
        while not self._stop.is_set():
            try:
                if not self.listen(self.PIECE):
                    self._stop.wait(0.2)            # a silent bus, or one it can't listen to: don't spin
            except OSError:
                return                              # the link is gone: the connection says so itself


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
        self.extra_first: set = set()   # OBDb signal ids picked by the user: their commands every round, first
        self.extra_only_first = False   # only the picks are on screen: the other OBDb commands in the background
        self._clients: dict = {}
        self._last: dict = {}           # id(OBDb command) -> when it was last asked (each has its own interval)
        self._refused: dict = {}        # id(OBDb command) -> (command, why): refused for good, not asked again
        self._misses: dict = {}         # id(OBDb command) -> unanswered asks in a row
        self._module_misses: dict = {}  # module (request ID, 29-bit, address) -> unanswered asks in a row
        self._module_last: dict = {}    # module -> when any of its commands was last asked
        self._answered: set = set()     # id(OBDb command) that answered
        self._heard: set = set()        # modules that answered something (labels)
        self._remembered: dict = {}     # id(OBDb command) -> date: refused when the car was last connected
        self._known_good: set = set()   # OBDb command IDs the car answered last time: asked first
        self.listen = None              # listen(seconds): hear what the car broadcasts between questions (core.car_bus)
        self._listened = 0.0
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
        """One OBDb command (a read); the answer is decoded passively like the PIDs'. A refusal
        that means 'not on this car' takes the command off the list (``not_asked``)."""
        from .. import uds
        from . import obdb
        self._listen()
        key, mod = id(cmd), self._module(cmd)
        self._last[key] = self._module_last[mod] = time.time()
        try:
            answer = obdb.ask(obdb.client_for(self.client.session, cmd, self._clients, 0.3), cmd, 0.3)
        except Exception:               # noqa: BLE001 - unanswered or unreachable: asked less often
            self._misses[key] = self._misses.get(key, 0) + 1
            self._module_misses[mod] = self._module_misses.get(mod, 0) + 1
            return False
        self._misses.pop(key, None)
        self._module_misses.pop(mod, None)
        self._heard.add(cmd.target.label())
        if answer[:1] == b"\x7f":
            nrc = answer[2] if len(answer) > 2 else None
            if nrc in REFUSED_FOR_GOOD:
                self._refused[key] = (cmd, f"refused: {uds.NRC.get(nrc, f'code {nrc:02X}')}")
            return False
        if answer:
            self._answered.add(key)
            self._refused.pop(key, None)
            self._remembered.pop(key, None)
        return bool(answer)

    def learned(self) -> dict:
        """What this connection taught about the car's OBDb commands, by command ID (for
        ``core.car_memory``): refused ones with why, silent and heard modules, answered ones."""
        extra = list(self.extra)
        silent = {c.target.label() for c in extra if self._module_silent(self._module(c))}
        return {"refused": {c.id: self._refused[id(c)][1] for c in extra
                            if self._refused.get(id(c), (None,))[0] is c and id(c) not in self._remembered},
                "silent_modules": sorted(silent - self._heard), "heard_modules": sorted(self._heard),
                "answered": sorted(c.id for c in extra if id(c) in self._answered)}

    def recall(self, mem: dict):
        """Start from what the car taught last time (``core.car_memory.recall``): its refusals
        aren't asked, its silent modules get their one probe a minute, its answers come first."""
        refused, silent = mem.get("refused") or {}, set(mem.get("silent_modules") or [])
        when, now = mem.get("updated") or "?", time.time()
        self._known_good = set(mem.get("answered") or [])
        for c in list(self.extra):
            if c.id in refused:
                self._refused[id(c)] = (c, refused[c.id])
                self._remembered[id(c)] = when
            if c.target.label() in silent:
                mod = self._module(c)
                self._module_misses[mod] = SILENT_AFTER
                self._module_last[mod] = now

    def forget(self):
        """Drop everything learned about the car: every OBDb command is asked again."""
        for d in (self._refused, self._misses, self._module_misses, self._module_last, self._remembered):
            d.clear()
        self._answered.clear()
        self._heard.clear()
        self._known_good.clear()

    @staticmethod
    def _module(cmd) -> tuple:
        t = cmd.target
        return (t.request_id, t.extended, t.address)

    def _module_silent(self, mod) -> bool:
        return self._module_misses.get(mod, 0) >= SILENT_AFTER

    def _due_extra(self, now: float | None = None) -> list:
        """The OBDb commands to ask now: not the refused ones, the silent ones only every
        ``SILENT_EVERY``, and of a silent module's only one, that often. Grouped by module (each
        switch costs an adapter several setup commands), the module waiting longest first, and
        longest-waiting first within each."""
        now = time.time() if now is None else now
        out, probes = [], set()
        for c in sorted(obdb_due(list(self.extra), self._last, now),
                        key=lambda c: (self._last.get(id(c), 0.0), c.id not in self._known_good)):
            key, mod = id(c), self._module(c)
            if self._refused.get(key, (None,))[0] is c:
                continue
            if self._module_silent(mod):
                if mod in probes or now - self._module_last.get(mod, 0.0) < SILENT_EVERY:
                    continue
                probes.add(mod)
            elif self._misses.get(key, 0) >= SILENT_AFTER and now - self._last.get(key, 0.0) < SILENT_EVERY:
                continue
            out.append(c)
        return self._by_module(out)

    def _by_module(self, cmds: list) -> list:
        """``cmds`` with each module's together, in the order the modules first appear (stable)."""
        order: dict = {}
        for c in cmds:
            order.setdefault(self._module(c), len(order))
        return sorted(cmds, key=lambda c: order[self._module(c)])

    def not_asked(self) -> list[tuple[object, str]]:
        """(OBDb command, why) for each one on ``extra`` that isn't asked every round: refused by
        its module ('refused: request out of range'), or silent ('no answer, asked every 60 s')."""
        out = []
        for c in list(self.extra):
            r = self._refused.get(id(c))
            if r is not None and r[0] is c:
                when = self._remembered.get(id(c))
                out.append((c, r[1] + (f" (remembered from {when})" if when else "")))
            elif self._module_silent(self._module(c)):
                out.append((c, f"module not answering, one asked every {SILENT_EVERY:.0f} s"))
            elif self._misses.get(id(c), 0) >= SILENT_AFTER:
                out.append((c, f"no answer, asked every {SILENT_EVERY:.0f} s"))
        return out

    def not_asked_lines(self) -> list[str]:
        """``not_asked`` counted by module and reason, in words: 'OBDb: 72 values from 7E0 not
        asked again (refused: request out of range)'."""
        counts: dict = {}
        for c, why in self.not_asked():
            k = (c.target.label(), why)
            counts[k] = counts.get(k, 0) + max(1, sum(1 for sd in c.signals if not getattr(sd, "hidden", False)))
        return [f"OBDb: {n} value{'s' if n != 1 else ''} from {mod} "
                f"{'not asked again' if why.startswith('refused') else 'asked less'} ({why})"
                for (mod, why), n in sorted(counts.items())]

    def _listen(self):
        """A moment of listening when its turn has come: nothing is sent, and the questions wait."""
        if self.listen is None or time.time() - self._listened < LISTEN_EVERY:
            return
        try:
            self.listen(LISTEN_S)
        except OSError:
            pass                            # (the link's trouble shows with the next question)
        self._listened = time.time()

    def _read(self, item) -> int:
        self._listen()
        fixed = item[1] in FIXED_PIDS
        if fixed and time.time() - self._fixed_t.get(item, 0.0) < FIXED_EVERY:
            time.sleep(self.gap)            # (nothing else to ask: don't spin)
            return 0
        got = self.client.read_pid(*item) is not None
        if fixed and got:
            self._fixed_t[item] = time.time()
        time.sleep(self.gap)
        return int(got)

    def _picked(self, cmd) -> bool:
        return any(getattr(s, "id", None) in self.extra_first for s in cmd.signals)

    def _read_background(self, now_please: bool = False) -> int:
        """The next background value, when its turn has come (``now_please``: now)."""
        bg = list(self.background)
        self._bg_wait += 1
        if not bg or (self._bg_wait < BACKGROUND_EVERY and not now_please):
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
                todo, extra = list(self.todo), self._due_extra()
                first = [c for c in extra if self._picked(c)] if self.extra_first else []
                if first:
                    extra = self._by_module(first) + [c for c in extra if not self._picked(c)]
                if not todo and not extra:
                    time.sleep(0.05 if self.extra else 0.2)
                self._read_codes()
                todo_t0 = time.time()
                for item in todo:
                    if not self._running:
                        break
                    n += self._read(item) + self._read_background()
                if not todo and self.background and self._running:
                    n += self._read_background(now_please=True)     # picks only: the rest still moves
                share_end = time.time() + max(EXTRA_MIN, (time.time() - todo_t0) * EXTRA_SHARE) if todo else None
                rest_left = 1 if self.extra_only_first else len(extra)
                for cmd in extra:
                    if not self._running:
                        break
                    mod = self._module(cmd)
                    if self._module_silent(mod) and time.time() - self._module_last.get(mod, 0.0) < SILENT_EVERY:
                        continue                # went silent this round: its one probe a minute is enough
                    if cmd not in first:
                        if rest_left <= 0 or (share_end is not None and time.time() > share_end):
                            break
                        rest_left -= 1
                    n += self._ask(cmd)
                    time.sleep(self.gap)
                if time.time() - t0 >= 1.0:
                    self.rate, n, t0 = n / (time.time() - t0), 0, time.time()
        finally:
            for c in self._clients.values():
                c.close()
            self._clients = {}
