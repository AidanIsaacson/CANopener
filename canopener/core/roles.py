"""What job does each controller do: traction, hydraulics, steering ...? (Auto, ``core.auto``.)

An AC motor controller is the same box whether it drives the wheels or the pump, so its identity
often doesn't say. The bus does, in several ways that don't depend on each other. Each is a ``Clue``
with its reason and a weight; ``decide`` adds them up, and a role is only ``sure`` when the clues
agree and there's enough of them. Everything else is a guess and shown with a ``?``.

* **Its own name** (``SAID``). The device library's ``"role"``: a Zapi ``AE2P`` is an ACE2 set up for
  the pump, ``AET2`` one for traction.
* **How its motor turns** (``TURNS``). Two drive motors turn together; a pump motor turns while the
  truck stands still, and stands still while the truck drives. ``compare`` measures it from the two
  speed values. Needs the machine to have moved since connecting. Measured on our captures: a
  Chinese AC truck's two drive controllers (20261120_150419) correlate 1.000 and neither
  ever turns alone; its pump 0.001, turning alone 47 % of the time; a Yale NR045's traction and pump
  (20261125_131452) 0.000, each turning alone.
* **Zapi's node numbers** (``NUMBER``). Zapi's Smart Display manual (AELZP0BE, 7.4) numbers the
  modules on its CAN bus: 2 traction, 3 and 4 traction master and slave, 5 pump, 6 EPS-AC, 16
  display. The CANopen node is that times four on our trucks: the Chinese one, a COMBIACX pallet
  truck, a Hyster R30XM3 and, except its pump, the NR045. The truck maker can change it (and did
  there), so alone it's a guess.
* **Who the steering listens to** (``NUMBER``). Zapi's EPS-ACW manual: the steering controller stops
  with CAN BUS KO when the traction controller's message 0x388 is missing. So on a bus with Zapi
  steering, the controller sending 0x388 is traction. (0x388 belongs to node 08, so this backs the
  number up from a maker's document rather than being a separate observation.)
* **What's left** (``LEFT``). A truck has both jobs: with one motor controller known, the only other
  one is probably the other.

Standard library only; nothing here talks to a bus.
"""

from bisect import bisect_left
from dataclasses import dataclass, field

TRACTION, HYDRAULIC, STEERING, DISPLAY, IO = "traction", "hydraulic", "steering", "display", "io"
NAMES = {TRACTION: "Traction", HYDRAULIC: "Hydraulics", STEERING: "Steering", DISPLAY: "Display",
         IO: "Inputs and outputs"}
SAID, TURNS, NUMBER, LEFT = 4, 3, 2, 1
SURE = 4                        # this much agreeing weight, and nothing against it
ZAPI_MODULES = {2: TRACTION, 3: TRACTION, 4: TRACTION, 5: HYDRAULIC, 6: STEERING, 16: DISPLAY}
TRACTION_MESSAGE = 0x388        # what Zapi's steering controllers wait for
# where the two layouts we've seen keep a motor's speed: (PDO number, first byte, byte order)
SPEED_FIELDS = ((3, 2, "big"), (1, 0, "little"))
MOVING = 0.05                   # of the fastest seen: below this the motor counts as standing still
ALONE = 0.02                    # of the time turning while the other one stands: more than a ramp's edge


@dataclass
class Clue:
    role: str
    weight: int
    why: str


@dataclass
class Role:
    role: str = ""
    sure: bool = False
    clues: list = field(default_factory=list)

    @property
    def text(self) -> str:
        return "" if not self.role else NAMES[self.role] + ("" if self.sure else "?")

    @property
    def why(self) -> str:
        agree = [c.why for c in self.clues if c.role == self.role]
        against = [c.why for c in self.clues if c.role != self.role]
        return "; ".join(agree) + (f"; but {'; '.join(against)}" if against else "")


@dataclass
class Controller:
    """What ``decide`` needs to know about one module."""
    node: int
    zapi: bool = False
    motor: bool = False         # a motor controller that could be doing either job
    role: str = ""              # the device library's, when its name says
    said: str = ""              # what it said, for the reason ("AE2P")
    partner: int | None = None  # the node of its first processor, when this is the second
    ids: tuple = ()             # the 11-bit IDs it sends
    speed: list = field(default_factory=list)       # [(time, raw speed), ...]


def decide(controllers: list[Controller]) -> dict[int, Role]:
    """A ``Role`` per node. Strong clues settle first, so the weaker ones can lean on them."""
    roles = {c.node: Role() for c in controllers}
    by_node = {c.node: c for c in controllers}
    firsts = [c for c in controllers if c.partner is None]
    for c in firsts:
        if c.role:
            roles[c.node].clues.append(Clue(c.role, SAID, f"it calls itself {c.said or c.role}"))
    motors = [c for c in firsts if c.motor]
    steering = any(r.clues and r.clues[0].role == STEERING for r in roles.values())
    for c in motors:
        clues = roles[c.node].clues
        module = c.node // 4 if c.zapi and c.node % 4 == 0 else 0
        role = ZAPI_MODULES.get(module)
        if module == 4 and not any(o.node == 12 for o in motors):
            role = None         # half of a traction pair, but the other half isn't there
        if role:
            clues.append(Clue(role, NUMBER, f"node {c.node:02X} is Zapi's module {module}, normally {role}"))
        if c.zapi and steering and TRACTION_MESSAGE in c.ids:
            clues.append(Clue(TRACTION, NUMBER, f"it sends {TRACTION_MESSAGE:03X}, the message Zapi's steering "
                                                "waits for from traction"))
    for r in roles.values():
        _settle(r)
    # how the motors turn. Two that turn together are a drive pair, whatever else is known
    for c in motors:
        pair = next((o for o in motors if o is not c and compare(o.speed, c.speed) == "together"), None)
        if pair is not None:
            roles[c.node].clues.append(Clue(TRACTION, TURNS, f"its motor only ever turns together with node "
                                                             f"{pair.node:02X}'s: a pair of drive motors"))
            _settle(roles[c.node])
    # and one that turns apart from traction is the pump
    for c in motors:
        if _said(roles[c.node]) or any(x.weight == TURNS for x in roles[c.node].clues):
            continue
        known = next((o for o in sorted(motors, key=lambda o: not roles[o.node].sure) if o is not c
                      and roles[o.node].role == TRACTION and compare(o.speed, c.speed) == "apart"), None)
        if known is not None and roles[c.node].role != TRACTION:
            roles[c.node].clues.append(Clue(HYDRAULIC, TURNS, f"its motor turns while node {known.node:02X}'s, "
                                                              "traction, stands still, and the other way round"))
    for r in roles.values():
        _settle(r)
    if len(motors) == 2:
        for c, other in (motors, motors[::-1]):
            o = roles[other.node]
            if o.sure and o.role in (TRACTION, HYDRAULIC):
                left = HYDRAULIC if o.role == TRACTION else TRACTION
                roles[c.node].clues.append(Clue(left, LEFT, f"the only other motor controller ({other.node:02X}) "
                                                            f"is {o.role}"))
                _settle(roles[c.node])
    for c in controllers:
        if c.partner in by_node:
            first = roles[c.partner]
            roles[c.node] = Role(first.role, first.sure, [Clue(first.role, SAID, "the second processor of node "
                                                               f"{c.partner:02X}")] if first.role else [])
    return roles


def _said(r: Role) -> bool:
    return any(c.weight == SAID for c in r.clues)


def _settle(r: Role):
    if not r.clues:
        return
    total: dict[str, int] = {}
    for c in r.clues:
        total[c.role] = total.get(c.role, 0) + c.weight
    best = max(total, key=total.get)
    against = sum(w for role, w in total.items() if role != best)
    if against == total[best]:
        r.role, r.sure = "", False          # evenly split: say nothing rather than toss a coin
    else:
        r.role, r.sure = best, total[best] >= SURE and (not against or _said(r))


# --- the motors ----------------------------------------------------------------------------------
def speed_of(streams: dict[int, list], node: int, bases) -> list:
    """The controller's motor speed over time, ``[(t, raw), ...]``, or [] when nothing it sends looks
    like one: a signed 16-bit value where one of the known layouts keeps it, that rests at zero,
    has really moved, and moves smoothly. ``streams``: {can_id: [(t, data), ...]}; ``bases``: the
    TPDO base IDs in order."""
    for number, start, order in SPEED_FIELDS:
        frames = streams.get(bases[number - 1] + node) or []
        vals = [(t, int.from_bytes(d[start:start + 2], order, signed=True)) for t, d in frames if len(d) >= start + 2]
        if _is_speed([v for _, v in vals]):
            return vals
    return []


def _is_speed(vals: list[int]) -> bool:
    if len(vals) < 50:
        return False
    top = max(abs(v) for v in vals)
    if top < 300 or len(set(vals)) < 20:
        return False
    rest = sum(1 for v in vals if abs(v) <= 3) / len(vals)
    step = sum(abs(a - b) for a, b in zip(vals, vals[1:])) / (len(vals) - 1)
    return rest >= 0.03 and step < 0.02 * top


def compare(a: list, b: list) -> str:
    """"together" (one turns whenever the other does), "apart" (each turns while the other stands
    still) or "" (they haven't moved enough to tell)."""
    if not a or not b:
        return ""
    ta, top_a, top_b = [t for t, _ in a], max(abs(v) for _, v in a), max(abs(v) for _, v in b)
    both = only_a = only_b = 0
    for t, v in b:
        u = a[min(bisect_left(ta, t), len(a) - 1)][1]
        x, y = abs(u) > MOVING * top_a, abs(v) > MOVING * top_b
        both, only_a, only_b = both + (x and y), only_a + (x and not y), only_b + (y and not x)
    n = len(b)
    if both > 0.01 * n and only_a + only_b < 0.1 * both:
        return "together"
    # a pump never waits for traction: turning alone is enough when traction has turned at all
    if only_b > ALONE * n and only_a + both > 0 and both < only_b:
        return "apart"
    return ""
