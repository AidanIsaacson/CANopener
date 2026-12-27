"""Operating states in a capture (core/capture_states.py) and their place in the summary / states.csv."""

import csv
import os

from canopener.core import capture as cap
from canopener.core import capture_report
from canopener.core import capture_states as cs
from canopener.core.capture import Capture


def _road(seconds):
    """A drive at 2 rows a second: engine off, idle, speed up 0 -> 60 km/h, cruise, slow to a stop."""
    times, rpm, kmh = [], [], []
    for i in range(int(seconds * 2)):
        t = i / 2
        times.append(t)
        if t < 10:
            r, v = 0, 0
        elif t < 30:
            r, v = 650, 0
        elif t < 45:
            r, v = 1800, (t - 30) * 4              # 4 km/h per second
        elif t < 90:
            r, v = 1500, 60
        else:
            r, v = 900, max(0.0, 60 - (t - 90) * 4)
        rpm.append(r)
        kmh.append(v)
    return times, rpm, kmh


def test_a_drive_splits_into_off_idle_accelerating_cruise_and_slowing():
    times, rpm, kmh = _road(120)
    s = cs.classify(times, rpm, kmh)
    assert s.kind == "road" and s.order == cs.ROAD_STATES
    sec = s.seconds
    assert sec[cs.OFF] == 10 and sec[cs.IDLE] >= 20          # (stopped again at the end: idle too)
    assert 12 <= sec[cs.ACCEL] <= 16 and 40 <= sec[cs.CRUISE] <= 50 and 12 <= sec[cs.SLOW] <= 16
    assert abs(s.total - 120) < 0.6 and s.stretches[cs.IDLE] == 2
    assert s.per_row[times.index(60.0)] == cs.CRUISE and s.per_row[times.index(35.0)] == cs.ACCEL


def test_missing_values_are_carried_a_few_seconds_then_unknown():
    times = [i / 2 for i in range(40)]                        # 20 s
    rpm = [700 if i == 0 else None for i in range(40)]        # one engine speed, at the start
    s = cs.classify(times, rpm, None)
    assert s.per_row[:11] == [cs.IDLE] * 11                   # 0-5 s: the last one still holds
    assert s.per_row[11:] == [None] * 29 and s.seconds == {cs.IDLE: 5.5} and s.unknown == 14.5
    assert cs.classify(times, [None] * 40, None) is None      # no engine speed: no states


def test_equipment_without_a_vehicle_speed_is_idle_or_working_against_its_own_idle():
    times = [i / 2 for i in range(200)]
    rpm = [0] * 20 + [800] * 80 + [1900] * 60 + [820] * 40
    s = cs.classify(times, rpm, [None] * 200)                 # a speed column that never answered
    assert s.kind == "work" and s.idle_rpm == 800
    assert s.seconds == {cs.OFF: 10, cs.IDLE: 60, cs.WORK: 30}
    stats = cs.per_state(s, [[t, {0: r, 1: "text", 2: True}] for t, r in zip(times, rpm)], 3)
    assert set(stats) == {0} and stats[0][cs.WORK] == (60, 1900, 1900.0, 1900)
    n, lo, mean, hi = stats[0][cs.IDLE]
    assert (n, lo, hi) == (120, 800, 820) and abs(mean - (80 * 800 + 40 * 820) / 120) < 1e-9


def test_the_capture_summary_and_states_csv(tmp_path):
    """A J1939 recording (engine speed, PGN F004; wheel speed, PGN FEF1): the summary gets the time
    per state, states.csv each value's range per state."""
    folder = str(tmp_path / ".recording_x")
    os.makedirs(folder)
    t0 = 1_800_000_000.0
    times, rpm, kmh = _road(120)
    with open(os.path.join(folder, cap.CAPTURE_LOG), "w") as f:
        f.write("# CANopener capture\n")
        for t, r, v in zip(times, rpm, kmh):
            raw_r = int(r / 0.125).to_bytes(2, "little").hex().upper()
            raw_v = int(v * 256).to_bytes(2, "little").hex().upper()
            f.write(f"({t0 + t:.6f}) can0 0CF00400#FFFFFF{raw_r}FFFFFF\n")
            f.write(f"({t0 + t + 0.01:.6f}) can0 18FEF100#FF{raw_v}FFFFFFFFFF\n")
    c = Capture("Drive", plan=["go"])
    c.folder, c.root = folder, os.path.dirname(folder)
    c.started, c.stopped, c.state = t0, t0 + 120, cap.STOPPED
    c.tag(0, t0 + 30)
    saved = c.save(str(tmp_path / "saved"))
    summary = open(os.path.join(saved, cap.SUMMARY_TXT)).read()
    assert "-- Operating states (from engine and vehicle speed; each value per state: states.csv) --" in summary
    line = next(x for x in summary.splitlines() if x.strip().startswith("Engine off"))
    assert "00:10.0" in line and "+" not in line and "1 stretch" in line
    rows = list(csv.DictReader(open(os.path.join(saved, capture_report.STATES_CSV))))
    cruise = next(r for r in rows if r["state"] == "Cruise" and r["value"].startswith("Engine speed"))
    assert float(cruise["min"]) == float(cruise["max"]) == 1500
    idle = next(r for r in rows if r["state"] == "Idle" and r["value"].startswith("Engine speed"))
    assert float(idle["min"]) == 650 and float(idle["average"]) < 900   # (the row at 30 s: 1800 rpm, still 0 km/h)
    assert "states.csv" in open(os.path.join(saved, cap.README_MD)).read()


def test_a_speed_that_stops_coming_does_not_carry_on_to_the_end(tmp_path):
    """The latest value stays in the session after its sender goes quiet: the states only use what
    was heard in the last few seconds, so a capture that goes on without them isn't 'Cruise'."""
    folder = str(tmp_path / ".recording_y")
    os.makedirs(folder)
    t0 = 1_800_000_000.0
    with open(os.path.join(folder, cap.CAPTURE_LOG), "w") as f:
        f.write("# CANopener capture\n")
        for i in range(240):
            t = i / 2
            if t < 60:                                       # engine and wheel speed for the first minute
                rpm = int(1500 / 0.125).to_bytes(2, "little").hex().upper()
                f.write(f"({t0 + t:.6f}) can0 0CF00400#FFFFFF{rpm}FFFFFF\n")
                f.write(f"({t0 + t + 0.01:.6f}) can0 18FEF100#FF0040FFFFFFFFFF\n")        # 64 km/h
            f.write(f"({t0 + t + 0.02:.6f}) can0 18FEEE00#7DFFFFFFFFFFFFFF\n")             # coolant: on to the end
    c = Capture("Quiet later")
    c.folder, c.root = folder, os.path.dirname(folder)
    c.started, c.stopped, c.state = t0, t0 + 120, cap.STOPPED
    saved = c.save(str(tmp_path / "saved"))
    line = next(x for x in open(os.path.join(saved, cap.SUMMARY_TXT)).read().splitlines()
                if x.strip().startswith("Cruise"))
    secs = float(line.split()[1].split(":")[0]) * 60 + float(line.split()[1].split(":")[1])
    assert 58 <= secs <= 66                                  # the minute it was heard (+ the carry), not 2 min
    unknown = next(x for x in open(os.path.join(saved, cap.SUMMARY_TXT)).read().splitlines()
                   if x.strip().startswith("Not known"))
    assert "no engine or vehicle speed heard then" in unknown


def test_a_battery_truck_without_an_engine_speed_goes_by_its_motors():
    times = [i / 2 for i in range(40)]
    motor = [0] * 10 + [-900] * 20 + [30] * 10                 # reversing counts; 30 rpm is creeping, stopped
    s = cs.classify(times, [None] * 40, None, motor)
    assert s.kind == "motor" and s.order == cs.MOTOR_STATES
    assert s.seconds == {cs.STOPPED: 10, cs.TURNING: 10} and s.stretches == {cs.STOPPED: 2, cs.TURNING: 1}
    assert cs.classify(times, [None] * 40, None, [None] * 40) is None
    assert cs.classify(times, [800] * 40, None, motor).kind == "work"      # an engine speed comes first


def test_the_summary_names_the_motor_speeds_it_went_by(tmp_path):
    """The CANopen simulator's profile: motor speed (TPDO1 of node 01) and pump speed (node 02)."""
    from canopener.core import profiles
    profiles.apply(profiles.find("sim-canopen"))
    try:
        folder = str(tmp_path / ".recording_z")
        os.makedirs(folder)
        t0 = 1_800_000_000.0
        with open(os.path.join(folder, cap.CAPTURE_LOG), "w") as f:
            f.write("# CANopener capture\n")
            for i in range(120):
                t = i / 2
                speed = 1200 if 20 <= t < 40 else 0
                raw = speed.to_bytes(2, "little", signed=True).hex().upper()
                f.write(f"({t0 + t:.6f}) can0 181#{raw}000000000000\n")
                f.write(f"({t0 + t + 0.01:.6f}) can0 182#0000000000000000\n")
        c = Capture("Battery truck")
        c.folder, c.root = folder, os.path.dirname(folder)
        c.started, c.stopped, c.state = t0, t0 + 60, cap.STOPPED
        saved = c.save(str(tmp_path / "saved"))
        summary = open(os.path.join(saved, cap.SUMMARY_TXT)).read()
        head = next(x for x in summary.splitlines() if x.startswith("-- Operating states"))
        assert "from the motor speeds: Motor speed, Pump speed; turning above 50 rpm" in head
        turning = next(x for x in summary.splitlines() if x.strip().startswith("Motor turning"))
        assert "00:20.0" in turning and "1 stretch" in turning
    finally:
        profiles.apply(None)


def test_a_profiles_own_states_come_first_and_combine():
    """Signals marked with a "state" say what was asked of the machine: each row is in every state
    whose value reads above its threshold, joined, else At rest; they beat the motor speeds."""
    times = [i / 2 for i in range(40)]
    acts = ([{"Travelling": False, "Lifting": False}] * 10 + [{"Travelling": True, "Lifting": False}] * 10
            + [{"Travelling": True, "Lifting": True}] * 6 + [{"Travelling": False, "Lifting": True}] * 4
            + [{}] * 10)
    s = cs.classify(times, [None] * 40, None, [900] * 40, acts, ("Travelling", "Lifting"))
    assert s.kind == "profile"
    assert s.order == (cs.REST, "Travelling", "Lifting", "Travelling + Lifting")
    # the last 10 rows heard nothing: the last values are carried for CARRY_S (5 s) of them
    assert s.seconds == {cs.REST: 5.0, "Travelling": 5.0, "Travelling + Lifting": 3.0, "Lifting": 7.0}
    assert s.per_row[26] == "Lifting" and s.per_row[-1] == "Lifting" and s.unknown == 0.0
    assert cs.classify(times, [None] * 40, None, [900] * 40, [{}] * 40, ("Travelling",)).kind == "motor"


def test_the_summary_says_which_values_the_profiles_states_came_from(tmp_path):
    """A profile signal's "state" and "state_above" (a travel request that reads 1-2 % at rest)."""
    from canopener.core import profiles
    doc = {"name": "Stacker states", "protocol": "canopen", "signals": [
        {"name": "Travel request", "id": "0x2A7", "start": 0, "length": 1, "unit": "%",
         "state": "Travelling", "state_above": 3},
        {"name": "Lift command", "id": "0x214", "start": 0, "length": 1, "state": "Lifting"}]}
    p = profiles.parse_profile(doc, "stacker-states", "stacker-states.json")
    assert (p.signals[0].state, p.signals[0].state_above, p.signals[1].state_above) == ("Travelling", 3.0, 0.0)
    profiles.apply(p)
    try:
        folder = str(tmp_path / ".recording_s")
        os.makedirs(folder)
        t0 = 1_800_000_000.0
        with open(os.path.join(folder, cap.CAPTURE_LOG), "w") as f:
            f.write("# CANopener capture\n")
            for i in range(120):
                t = i / 2
                travel = 40 if 20 <= t < 30 else 2              # 2 %: noise, not a request
                lift = 1 if 25 <= t < 35 else 0
                f.write(f"({t0 + t:.6f}) can0 2A7#{travel:02X}\n")
                f.write(f"({t0 + t + 0.01:.6f}) can0 214#{lift:02X}\n")
        c = Capture("Stacker")
        c.folder, c.root = folder, os.path.dirname(folder)
        c.started, c.stopped, c.state = t0, t0 + 60, cap.STOPPED
        saved = c.save(str(tmp_path / "saved"))
        lines = open(os.path.join(saved, cap.SUMMARY_TXT)).read().splitlines()
        head = next(x for x in lines if x.startswith("-- Operating states"))
        assert "Travelling (Travel request); Lifting (Lift command)" in head
        both = next(x for x in lines if x.strip().startswith("Travelling + Lifting"))
        assert "00:05.0" in both and "1 stretch" in both
        with open(os.path.join(saved, "states.csv")) as f:
            rows = list(csv.DictReader(f))
        assert {r["state"] for r in rows} == {cs.REST, "Travelling", "Lifting", "Travelling + Lifting"}
    finally:
        profiles.apply(None)


def _idle_rows(seconds, coolant=85.0):
    times = [i / 2 for i in range(int(seconds * 2))]
    return times, [cs.IDLE] * len(times), [coolant] * len(times)


def test_an_o2_sensor_switching_at_warm_idle_is_counted():
    """Readings 0.25 s apart, crossing 0.45 V about once a second: a rate; a lazy one is marked."""
    times, states, cool = _idle_rows(30)
    fast = [(i / 4, 0.8 if (i // 4) % 2 else 0.1) for i in range(120)]          # a new side every second
    lazy = [(i / 4, 0.8 if (i // 40) % 2 else 0.1) for i in range(120)]         # every 10 s
    checks, note = cs.o2_checks(times, states, cool, {"O2 B1S1": fast, "O2 B2S1": lazy})
    assert note == "" and [c.sensor for c in checks] == ["O2 B1S1", "O2 B2S1"]
    b1, b2 = checks
    assert b1.crossings == 29 and 0.9 < b1.rate < 1.1 and "slow" not in b1.text()
    assert b2.crossings == 2 and b2.rate < cs.O2_SLOW_PER_S
    assert "slow ? (a lazy sensor, or not in closed loop)" in b2.text()


def test_an_o2_sensor_read_seldom_or_stuck_is_said_so_not_rated():
    times, states, cool = _idle_rows(40)
    seldom = [(i * 3.5, 0.8 if i % 2 else 0.1) for i in range(11)]              # K-line: every 3.5 s
    stuck = [(i / 4, 0.05) for i in range(150)]
    checks, _ = cs.o2_checks(times, states, cool, {"O2 B1S1": seldom, "O2 B1S2": stuck})
    a, b = checks
    assert a.rate is None and "one every 3.5 s: too seldom to count its switching" in a.text()
    assert "seen both rich and lean" in a.text()
    assert b.rate == 0.0 and "stayed lean the whole time" in b.text()
    cold = cs.o2_checks(times, states, [40.0] * len(times), {"O2 B1S1": seldom})
    assert cold == ([], "less than 10 s of warm idle with the O2 sensors read")
    assert cs.o2_checks(times, states, [None] * len(times), {"O2 B1S1": seldom})[1].startswith(
        "engine temperature not heard")
    assert cs.o2_checks(times, [cs.CRUISE] * len(times), cool, {"O2 B1S1": seldom})[0] == []


def test_the_summary_has_the_o2_check_for_a_car_at_warm_idle(tmp_path):
    """OBD-II answers in a capture (7E8: engine speed, speed, coolant, O2 B1S1 four times a second)."""
    folder = str(tmp_path / ".recording_o2")
    os.makedirs(folder)
    t0 = 1_800_000_000.0
    with open(os.path.join(folder, cap.CAPTURE_LOG), "w") as f:
        f.write("# CANopener capture\n")
        for i in range(160):                    # 40 s
            t = t0 + i / 4
            v = 160 if (i // 4) % 2 else 20     # 0.8 V / 0.1 V, a new side every second
            f.write(f"({t:.6f}) can0 7E8#04410C0C80000000\n")          # 800 rpm
            f.write(f"({t + 0.01:.6f}) can0 7E8#03410D0000000000\n")   # 0 km/h
            f.write(f"({t + 0.02:.6f}) can0 7E8#0341058100000000\n")   # 89 °C
            f.write(f"({t + 0.03:.6f}) can0 7E8#044114{v:02X}80000000\n")
    c = Capture("Warm idle")
    c.folder, c.root = folder, os.path.dirname(folder)
    c.started, c.stopped, c.state = t0, t0 + 40, cap.STOPPED
    saved = c.save(str(tmp_path / "saved"))
    lines = open(os.path.join(saved, cap.SUMMARY_TXT)).read().splitlines()
    i = lines.index("-- O2 sensors at warm idle (closed-loop check: switching across 0.45 V) --")
    assert lines[i + 1].strip().startswith("O2 B1S1  crossed 0.45 V") and "a second" in lines[i + 1]


def test_a_battery_trucks_motors_by_the_job_auto_found_for_each(tmp_path):
    """With meta["roles"] (Auto: node 01 traction, sure; node 02 hydraulics, a guess), the motor
    speeds give Travelling / Pump running ? / both / At rest instead of 'a motor turning'."""
    from canopener.core import canopen, profiles
    profiles.apply(profiles.find("sim-canopen"))
    try:
        folder = str(tmp_path / ".recording_j")
        os.makedirs(folder)
        t0 = 1_800_000_000.0
        with open(os.path.join(folder, cap.CAPTURE_LOG), "w") as f:
            f.write("# CANopener capture\n")
            for i in range(120):
                t = i / 2
                drive = 1200 if 10 <= t < 30 else 0
                pump = 2000 if 20 <= t < 40 else 0
                le = lambda v: v.to_bytes(2, "little", signed=True).hex().upper()    # noqa: E731
                f.write(f"({t0 + t:.6f}) can0 181#{le(drive)}000000000000\n")
                f.write(f"({t0 + t + 0.01:.6f}) can0 182#{le(pump)}000000000000\n")
        c = Capture("Battery truck jobs")
        c.folder, c.root = folder, os.path.dirname(folder)
        c.started, c.stopped, c.state = t0, t0 + 60, cap.STOPPED
        c.meta["roles"] = [{"src": canopen.node_src(1), "role": "traction", "sure": True, "why": "its name"},
                           {"src": canopen.node_src(2), "role": "hydraulic", "sure": False, "why": "what's left"}]
        saved = c.save(str(tmp_path / "saved"))
        lines = open(os.path.join(saved, cap.SUMMARY_TXT)).read().splitlines()
        head = next(x for x in lines if x.startswith("-- Operating states"))
        assert "by the job Auto found" in head and "Travelling (Motor speed" in head
        got = {x.split("  ")[1].strip(): x for x in lines if x.startswith("  ") and " stretch" in x}
        assert set(got) >= {cs.REST, cs.TRAVEL, "Pump running ?", "Travelling + Pump running ?"}
        assert "00:10.0" in got[cs.TRAVEL] and "00:10.0" in got["Travelling + Pump running ?"]
    finally:
        profiles.apply(None)
