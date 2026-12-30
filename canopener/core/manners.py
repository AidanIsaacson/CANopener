"""Asking a CANopen node without treading on somebody else's question.

A node answers one SDO question at a time, on one ID everybody hears, and some machines have their own asker:
a display, or a telematics box that reads the controllers' faults every two seconds. ``Manners`` hears those
questions: it says to wait while one is unanswered and, when they come at a steady pace, to keep clear of the
next one. ``others`` says who else is asking, for the front-ends to mention.

One ``Manners`` per session (``of``), whoever asks. Standard library only.
"""

import time
from collections import deque

from ..canopen import cob

CLEAR = 0.04            # keep this far from the machine's own next question to the same node
WAIT_FOR_ANSWER = 0.5   # its question counts as unanswered for no longer than this
STILL = 10.0            # seconds: somebody who asked this recently is still asking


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

    def wait(self, node: int, most: float = WAIT_FOR_ANSWER):
        """Until ``node`` may be asked, and no longer than ``most`` seconds."""
        end = time.time() + most
        while time.time() < end and not self.clear_to_ask(node, time.time()):
            time.sleep(0.005)

    def others(self, now: float | None = None) -> list[int]:
        """The nodes somebody else on the bus is asking (more than once, and lately)."""
        now = time.time() if now is None else now
        return sorted(n for n, times in list(self._asked.items()) if len(times) > 1 and now - times[-1] < STILL)


def of(session) -> Manners:
    """``session``'s own, listening from the first time anybody wants it."""
    if session is None:
        return Manners()
    got = session.__dict__.get("_manners")
    if got is None:
        got = session.__dict__.setdefault("_manners", Manners())
        session.add_listener(got.feed)
    return got
