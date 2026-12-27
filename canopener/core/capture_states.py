"""Operating states in a capture: what the machine was doing, and each value's range per state.

A fault that only shows "sometimes" often only shows in one state (hot idle, a long cruise,
hard braking). From the engine speed and, where there is one, the vehicle speed, each of the
capture's half-second rows gets a state:

* with a vehicle speed (cars, road trucks): **Engine off**, **Idle**, **Accelerating**,
  **Cruise**, **Slowing** (the speed's change over a few seconds either side);
* with an engine speed only (equipment): **Engine off**, **Idle**, **Working** (engine speed
  clearly above the capture's own idle speed);
* with neither, but motor speeds (a battery truck's traction and pump motors, any value in rpm):
  **Motors stopped**, **Motor turning** (any of them). Which motor does which job isn't guessed.
* without an engine speed, when Auto found which controller does which job (saved with the log as
  ``meta["roles"]``): **Travelling** while a traction motor turns, **Pump running** while a
  hydraulic one does (both together when both do), else **At rest**; a job Auto only guessed is
  marked *?*.
* first of all, when the profile says so: its own states, from signals marked with a ``"state"``
  (a stacker's travel request "Travelling", its lift command "Lifting"): a row is in each state
  whose signal reads above its ``"state_above"``, together (**Travelling + Lifting**) when
  several do, and **At rest** when none does. These say what was asked of the machine, which
  motor speeds can't.

A value that wasn't in a row is carried forward for a few seconds (a car's values arrive in
turn, not all in every half-second). A capture with neither speed (a battery truck, a bench)
gets no states. ``capture_report`` writes the time per state into the summary and each value's
range and average per state into ``states.csv``. Standard library only; no I/O here.
"""

from dataclasses import dataclass, field

OFF, IDLE, ACCEL, CRUISE, SLOW, WORK = "Engine off", "Idle", "Accelerating", "Cruise", "Slowing", "Working"
STOPPED, TURNING = "Motors stopped", "Motor turning"
REST = "At rest"                # a profile's own states: none of them active
ROAD_STATES = (OFF, IDLE, ACCEL, CRUISE, SLOW)
WORK_STATES = (OFF, IDLE, WORK)
MOTOR_STATES = (STOPPED, TURNING)

RUNNING_RPM = 200.0     # below this the engine is off (or cranking)
MOVING_KMH = 2.0        # at or above this the vehicle is moving
ACCEL_KMH_S = 1.5       # speed change (km/h per second) that counts as speeding up / slowing down
WINDOW_S = 2.0          # ... measured over this long either side of the row
WORK_ABOVE_IDLE = 1.25  # equipment: engine speed this many times the idle speed or more is working
CARRY_S = 5.0           # a missing engine / vehicle speed is taken from the last one this recent
TURNING_RPM = 50.0      # a motor faster than this (either way) is turning


@dataclass
class States:
    kind: str                                   # "road", "work" or "motor"
    order: tuple                                # the states, in the order they're listed
    per_row: list                               # one state (or None: not known) per row
    seconds: dict = field(default_factory=dict)  # state -> time spent in it
    stretches: dict = field(default_factory=dict)   # state -> how many separate stretches
    idle_rpm: float | None = None               # equipment: the idle speed this was measured against
    unknown: float = 0.0                        # time with no engine (or vehicle) speed heard

    @property
    def total(self) -> float:
        return sum(self.seconds.values())


def _carried(times: list, values: list) -> list:
    """``values`` with each gap filled from the last value at most ``CARRY_S`` older."""
    out, last, last_t = [], None, None
    for t, v in zip(times, values):
        if v is not None:
            last, last_t = v, t
        out.append(last if last_t is not None and t - last_t <= CARRY_S else None)
    return out


def classify(times: list, rpm: list, kmh: list | None, motor: list | None = None,
             activity: list | None = None, names: tuple = (), jobs: list | None = None,
             job_names: tuple = ()) -> States | None:
    """States for rows at ``times`` (seconds), from engine speed (rpm) and vehicle speed (km/h; None
    for a machine without one); without an engine speed, from ``motor`` (per row the fastest motor's
    speed, either way, in rpm). None when there's neither. A profile's own states come first:
    ``activity`` is per row {state name: active?} for the state signals heard in it, ``names``
    those states in the profile's order. ``jobs`` / ``job_names``: the same from motor speeds whose
    controller's job is known (``job_state``): a battery truck's Travelling and Pump running, which
    say more than 'a motor turning'."""
    if activity and names:
        got = _activity_states(times, activity, names)
        if got is not None:
            return got
    rpm = _carried(times, rpm)
    if not any(r is not None for r in rpm):
        if jobs and job_names:
            got = _activity_states(times, jobs, job_names, kind="jobs")
            if got is not None:
                return got
        return _motor_states(times, motor) if motor else None
    road = kmh is not None and any(v is not None for v in kmh)
    per_row: list = []
    if road:
        kmh = _carried(times, kmh)
        for i, (r, v) in enumerate(zip(rpm, kmh)):
            if r is None or v is None:
                per_row.append(None)
            elif r < RUNNING_RPM and v < MOVING_KMH:
                per_row.append(OFF)
            elif v < MOVING_KMH:
                per_row.append(IDLE)
            else:
                rate = _rate(times, kmh, i)
                per_row.append(ACCEL if rate is not None and rate >= ACCEL_KMH_S else
                               SLOW if rate is not None and rate <= -ACCEL_KMH_S else CRUISE)
        out = States("road", ROAD_STATES, per_row)
    else:
        running = sorted(r for r in rpm if r is not None and r >= RUNNING_RPM)
        idle = running[len(running) // 10] if running else None      # its own idle: the low end of running
        for r in rpm:
            per_row.append(None if r is None else OFF if r < RUNNING_RPM else
                           WORK if idle and r >= idle * WORK_ABOVE_IDLE else IDLE)
        out = States("work", WORK_STATES, per_row, idle_rpm=idle)
    _tally(out, times)
    return out


TRAVEL, PUMP = "Travelling", "Pump running"     # a battery truck's motors, by the job Auto found for each
JOB_STATES = {"traction": TRAVEL, "hydraulic": PUMP}


def job_state(role: str, sure: bool) -> str:
    """The state a motor controller's turning means, from its job (``core.roles``): a guess marked."""
    st = JOB_STATES.get(role, "")
    return st and st + ("" if sure else " ?")


def _activity_states(times: list, activity: list, names: tuple, kind: str = "profile") -> States | None:
    """Each row's states from the profile's state signals: those active, joined, else ``REST``;
    None (not known) when none of them was heard lately."""
    carried = {n: _carried(times, [row.get(n) if row else None for row in activity]) for n in names}
    if not any(v is not None for col in carried.values() for v in col):
        return None
    per_row = []
    for i in range(len(times)):
        heard = [n for n in names if carried[n][i] is not None]
        if not heard:
            per_row.append(None)
            continue
        on = [n for n in names if carried[n][i]]
        per_row.append(" + ".join(on) if on else REST)
    seen = {s for s in per_row if s is not None}
    rank = {n: i for i, n in enumerate(names)}
    order = tuple(sorted(seen, key=lambda s: (s != REST, s.count(" + "),
                                              [rank.get(p, 99) for p in s.split(" + ")])))
    out = States(kind, order, per_row)
    _tally(out, times)
    return out


def _motor_states(times: list, motor: list) -> States | None:
    motor = _carried(times, motor)
    if not any(v is not None for v in motor):
        return None
    out = States("motor", MOTOR_STATES, [None if v is None else TURNING if abs(v) > TURNING_RPM else STOPPED
                                         for v in motor])
    _tally(out, times)
    return out


def _rate(times: list, kmh: list, i: int) -> float | None:
    """The speed's change (km/h per second) from ``WINDOW_S`` before row i to ``WINDOW_S`` after it."""
    t = times[i]
    lo = next((j for j in range(i, -1, -1) if t - times[j] >= WINDOW_S), 0)
    hi = next((j for j in range(i, len(times)) if times[j] - t >= WINDOW_S), len(times) - 1)
    if hi == lo or kmh[lo] is None or kmh[hi] is None or times[hi] == times[lo]:
        return None
    return (kmh[hi] - kmh[lo]) / (times[hi] - times[lo])


def _tally(s: States, times: list):
    prev = None
    for i, state in enumerate(s.per_row):
        step = times[i + 1] - times[i] if i + 1 < len(times) else (times[i] - times[i - 1] if i else 0.0)
        if state is None:
            s.unknown += step
        else:
            s.seconds[state] = s.seconds.get(state, 0.0) + step
            if state != prev:
                s.stretches[state] = s.stretches.get(state, 0) + 1
        prev = state


def per_state(s: States, rows: list, columns: int) -> dict:
    """{column: {state: (n, min, mean, max)}} over the rows (``[t, {column: value}]``) in each state:
    numbers only."""
    acc: dict = {}
    for (_, values), state in zip(rows, s.per_row):
        if state is None:
            continue
        for col, v in values.items():
            if isinstance(v, bool) or not isinstance(v, (int, float)) or col >= columns:
                continue
            a = acc.setdefault(col, {}).setdefault(state, [0, v, 0.0, v])
            a[0] += 1
            a[1] = min(a[1], v)
            a[2] += v
            a[3] = max(a[3], v)
    return {col: {st: (n, lo, total / n, hi) for st, (n, lo, total, hi) in by.items()} for col, by in acc.items()}


# --- the upstream O2 sensors at warm idle: a closed-loop check (OBD-II PIDs 14-1B) -------------

O2_SWITCH_V = 0.45      # a narrow-band sensor: below is lean, above is rich
O2_WARM_C = 70.0        # coolant at or above this: warm enough for closed loop
O2_FAST_S = 1.0         # readings at most this far apart (median) can count the switching
O2_SLOW_PER_S = 0.2     # fewer crossings than this a second at warm idle: slow, or not in closed loop?
O2_MIN_S = 10.0         # at least this long at warm idle to say anything


@dataclass
class O2Check:
    sensor: str                 # "O2 B1S1"
    readings: int               # at warm idle
    seconds: float              # time at warm idle the readings span
    interval: float             # median time between readings
    crossings: int              # times it went across O2_SWITCH_V
    rich: int                   # readings above it
    lean: int                   # readings below it

    @property
    def rate(self) -> float | None:
        """Crossings a second, when the readings came often enough to count them; else None."""
        if self.interval > O2_FAST_S or not self.seconds:
            return None
        return self.crossings / self.seconds

    def text(self) -> str:
        both = self.rich and self.lean
        side = ("seen both rich and lean" if both else
                f"stayed {'rich' if self.rich else 'lean'} the whole time (closed loop would cross "
                f"{O2_SWITCH_V:g} V)")
        rate = self.rate
        if rate is None:
            return (f"{self.readings} readings over {self.seconds:.0f} s, one every {self.interval:.1f} s: too "
                    f"seldom to count its switching (pick it alone in Live data for a faster read); {side}")
        line = (f"crossed {O2_SWITCH_V:g} V {self.crossings}x in {self.seconds:.0f} s ({rate:.1f} a second, "
                f"read every {self.interval:.2f} s)")
        if rate < O2_SLOW_PER_S:
            line += ": slow ? (a lazy sensor, or not in closed loop)"
        return line + ("" if both else f"; {side}")


def o2_checks(times: list, states: list, coolant: list, readings: dict) -> tuple[list, str]:
    """Each upstream O2 sensor's switching at warm idle. ``times`` / ``states`` / ``coolant``: per
    row (``States.per_row``; coolant in °C or None); ``readings``: sensor -> [(t, volts)] as answered.
    Returns (``O2Check`` per sensor with enough warm idle, a note when none could be checked)."""
    import bisect
    import statistics
    if not readings:
        return [], ""
    warm = _carried(times, coolant)
    if not any(c is not None for c in warm):
        return [], "engine temperature not heard: warm idle can't be told"
    ok = [s == IDLE and c is not None and c >= O2_WARM_C for s, c in zip(states, warm)]
    out = []
    for sensor, pts in sorted(readings.items()):
        got = []
        for t, v in pts:
            i = bisect.bisect_right(times, t) - 1
            if 0 <= i < len(ok) and ok[i]:
                got.append((t, v))
        if len(got) < 3 or got[-1][0] - got[0][0] < O2_MIN_S:
            continue
        gaps = [b[0] - a[0] for a, b in zip(got, got[1:]) if b[0] > a[0]]
        median = statistics.median(gaps) if gaps else 0.0
        near = lambda a, b: b[0] - a[0] <= 3 * O2_FAST_S      # noqa: E731 - not across a stretch that wasn't idle
        crossings = sum(1 for a, b in zip(got, got[1:]) if (a[1] < O2_SWITCH_V) != (b[1] < O2_SWITCH_V) and near(a, b))
        covered = sum(b[0] - a[0] for a, b in zip(got, got[1:]) if near(a, b))
        seconds = covered if median <= O2_FAST_S else got[-1][0] - got[0][0]
        out.append(O2Check(sensor, len(got), seconds, median,
                           crossings, sum(1 for _, v in got if v >= O2_SWITCH_V),
                           sum(1 for _, v in got if v < O2_SWITCH_V)))
    note = "" if out else f"less than {O2_MIN_S:.0f} s of warm idle with the O2 sensors read"
    return out, note
