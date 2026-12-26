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
