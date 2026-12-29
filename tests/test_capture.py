"""The capture engine: tagging rules, save / recover, and the generated summary."""

import csv
import json
import os
import time

import pytest

from canopener.can.backends import VirtualBackend, VirtualBus
from canopener.core import capture as cap
from canopener.core.capture import Capture
from canopener.core.session import Session
from canopener.sim import MachineSimulator

PLAN = ["key on", "start", "drive", "shutdown"]


def test_tag_next_then_generic_after_plan_runs_out():
    c = Capture(plan=PLAN)
    assert [c.tag_next(t) for t in (1, 2, 3, 4)] == [0, 1, 2, 3]
    assert c.tag_next(5) == 4 and c.title(4) == "5 - Timestamp 5" and not c.markers[4].planned
    assert c.next_title() == "6 - Timestamp 6"


def test_number_key_tags_directly_and_never_overwrites():
    c = Capture(plan=PLAN)
    assert c.tag(3, 10.0) == 3                          # "4" pressed first
    assert c.tag_next(11.0) == 0                        # Space still goes to the first untagged
    assert c.tag(3, 12.0) == 4                          # "4" again: a repeat, not an overwrite
    assert c.markers[3].t == 10.0 and c.title(4) == "5 - shutdown (2)"
    assert c.tag(3, 13.0) == 5 and c.markers[5].label == "shutdown (3)"
    assert c.tag(20, 14.0) is None                      # no timestamp 21: ignored


def test_undo_last_untags_planned_and_removes_extras():
    c = Capture(plan=PLAN)
    c.tag_next(1)
    c.tag(0, 2)                                          # repeat -> extra marker
    assert c.undo_last() == 1 and len(c.markers) == 4
    assert c.undo_last() == 0 and not c.markers[0].tagged
    assert c.undo_last() is None


def test_phase_and_editing():
    c = Capture(plan=PLAN)
    c.started = 0
    c.tag(0, 1)
    c.tag(1, 5)
    assert c.phase_at(0.5) == "" and c.phase_at(3) == "1 - key on" and c.phase_at(9) == "2 - start"
    c.rename(1, "crank")
    c.move(1, 0)
    assert c.title(0) == "1 - crank"
    c.delete(0)
    assert c.plan_labels() == ["key on", "drive", "shutdown"]


def test_idle_add_and_fresh_copy_keeps_plan_only():
    c = Capture("job", "notes", PLAN)
    assert c.add_planned() == 4 and c.markers[4].label == "Timestamp 5"
    c.tag(0, 1)
    c.tag(0, 2)
    f = c.fresh_copy()
    assert f.plan_labels() == PLAN + ["Timestamp 5"] and not any(m.tagged for m in f.markers)
    assert (f.name, f.notes, f.state) == ("job", "notes", cap.IDLE)


def test_templates_round_trip():
    assert "Intermittent shutdown" in cap.load_templates()
    cap.save_template("Mine", ["a", "b"])
    assert cap.load_templates()["Mine"] == ["a", "b"]
    assert cap.delete_template("Mine") and "Mine" not in cap.load_templates()
    assert not cap.delete_template("Intermittent shutdown")      # built-ins stay


@pytest.fixture
def bus_and_session():
    bus = VirtualBus()
    sim = MachineSimulator(VirtualBackend(bus), seed=1)
    sim.start()
    s = Session(VirtualBackend(bus))
    s.start()
    yield bus, sim, s
    s.stop()
    sim.stop()


def test_record_stop_edit_save(bus_and_session, tmp_path):
    bus, sim, session = bus_and_session
    c = Capture("Unit 14", "dies after 10 min", PLAN)
    c.start(session, str(tmp_path), {"source": "sim"})
    assert c.pending and c.state == cap.RECORDING
    time.sleep(0.6)
    c.tag_next()
    time.sleep(0.6)
    c.tag(3)                                    # shutdown
    sim.stop()                                  # the machine goes quiet ...
    time.sleep(2.8)
    sim2 = MachineSimulator(VirtualBackend(bus), seed=2)
    sim2.start()                                # ... and comes back
    time.sleep(1.2)
    c.stop()
    sim2.stop()
    assert c.state == cap.STOPPED and c.frames > 50
    c.rename(0, "key on (cold)")
    folder = c.save()
    assert c.state == cap.SAVED and not c.pending
    assert os.path.basename(folder).endswith("_Unit_14")
    assert sorted(os.listdir(folder)) == ["README.md", "capture.json", "capture.log", "live_data.csv",
                                          "markers.csv", "states.csv", "summary.txt", "traffic.csv"]
    summary = open(os.path.join(folder, "summary.txt")).read()
    assert "1 - key on (cold)" in summary and "dies after 10 min" in summary
    # "went silent" is stamped with the ECU's last frame, a few ms either side of the marker
    assert "00 Engine #1 went silent   (during " in summary
    assert "00 Engine #1 back on the bus" in summary
    assert "SPN 3719 FMI 16 already active" in summary
    rows = list(csv.DictReader(open(os.path.join(folder, "live_data.csv"))))
    assert any(r["event"] == "1 - key on (cold)" for r in rows)
    assert rows[-1]["phase"] == "4 - shutdown" and "Engine speed [rpm]" in rows[0]
    markers = list(csv.DictReader(open(os.path.join(folder, "markers.csv"))))
    assert [m["title"] for m in markers][:2] == ["1 - key on (cold)", "2 - start"]
    assert markers[1]["elapsed"] == "not tagged"
    # relabel after saving: outputs are regenerated in place
    c.rename(1, "crank")
    assert c.save() == folder
    assert "2 - crank" in open(os.path.join(folder, "summary.txt")).read()


def test_crash_recovery(bus_and_session, tmp_path):
    _, _, session = bus_and_session
    c = Capture("crashy", plan=PLAN)
    c.start(session, str(tmp_path))
    time.sleep(1.2)
    c.tag_next()
    time.sleep(1.2)                             # LogWriter flushes about once a second
    session.stop_recording()                    # simulate the app dying without stop()/save()
    pending = cap.pending_captures(str(tmp_path))
    assert pending == [c.folder]
    r = Capture.load(pending[0])
    assert r.state == cap.STOPPED and r.name == "crashy" and r.markers[0].tagged
    assert r.stopped and r.stopped > r.started
    folder = r.save()
    assert cap.pending_captures(str(tmp_path)) == [] and cap.saved_captures(str(tmp_path)) == [folder]
    assert json.load(open(os.path.join(folder, "capture.json")))["state"] == "saved"


def test_add_marker_is_written_at_once(bus_and_session, tmp_path):
    _, _, session = bus_and_session
    c = Capture()
    c.start(session, str(tmp_path))
    assert c.add_marker("Seat switch", c.started + 0.5) == 0
    saved = json.load(open(os.path.join(c.folder, "capture.json")))["markers"]
    assert saved[0]["label"] == "Seat switch" and saved[0]["t"] == c.started + 0.5 and not saved[0]["planned"]
    c.stop()


def test_discard(bus_and_session, tmp_path):
    _, _, session = bus_and_session
    c = Capture(plan=PLAN)
    c.start(session, str(tmp_path))
    c.stop()
    folder = c.folder
    c.discard()
    assert not os.path.exists(folder) and c.state == cap.IDLE


def _hour_long_capture(folder, t0=1_700_000_000.0):
    """A stopped, unsaved capture: an hour of one frame a second, fault tagged near the end."""
    os.makedirs(folder)
    with open(os.path.join(folder, cap.CAPTURE_LOG), "w") as f:
        f.write("# CANopener capture\n")
        for s in range(3601):
            f.write(f"({t0 + s:.6f}) can0 18FEF100#00112233445566{s % 256:02X}\n")
    c = Capture("Unit 14", plan=["shuts down", "key on", "restarts"])
    c.folder, c.root = folder, os.path.dirname(folder)
    c.started, c.stopped, c.state = t0, t0 + 3600, cap.STOPPED
    for i, s in enumerate((3000, 3010, 3030)):
        c.tag(i, t0 + s)
    return c, t0


def test_trim_keeps_the_stretch_around_the_timestamps(tmp_path):
    c, t0 = _hour_long_capture(str(tmp_path / ".recording_x"))
    assert c.trim_window(300, 120) == (t0 + 2700, t0 + 3150)
    kept, dropped = c.trim(300, 120)
    assert (kept, dropped) == (451, 3150)
    lines = open(c.log_path).read().splitlines()
    assert lines[0] == "# CANopener capture"                         # comments stay
    assert lines[1].startswith(f"({t0 + 2700:.6f})") and lines[-1].startswith(f"({t0 + 3150:.6f})")
    assert (c.started, c.stopped, c.frames) == (t0 + 2700, t0 + 3150, 451)
    assert [m.t for m in c.markers] == [t0 + 3000, t0 + 3010, t0 + 3030]  # timestamps unchanged
    assert c.meta["trimmed"]["original_start"] == t0 and c.meta["trimmed"]["dropped_frames"] == 3150
    assert json.load(open(os.path.join(c.folder, cap.META_JSON)))["started"] == t0 + 2700   # on disk too
    folder = c.save(str(tmp_path / "saved"))
    summary = open(os.path.join(folder, cap.SUMMARY_TXT)).read()
    assert "Trimmed      to 5 min before the first timestamp and 2 min after the last, from a 1:00:00.0" \
        in summary and "3150 frames cut" in summary
    assert "+05:00.0" in summary                                     # first tag: 5 min into the trimmed log
    assert len(open(os.path.join(folder, cap.LIVE_CSV)).readlines()) < 1000     # ~450 s at 2 rows/s


def test_trim_window_stays_inside_the_recording_and_can_keep_the_full_log(tmp_path):
    c, t0 = _hour_long_capture(str(tmp_path / ".recording_x"))
    assert c.trim_window(3600, 3600) == (t0, t0 + 3600)              # can't reach past either end
    c.trim(60, 10, keep_full=True)
    full = os.path.join(c.folder, cap.FULL_LOG)
    assert os.path.exists(full) and sum(1 for _ in open(full)) == 3602
    assert c.meta["trimmed"]["full_log"] == cap.FULL_LOG
    c.trim(30, 5)                                                     # again: still measured from the original
    assert c.meta["trimmed"]["original_start"] == t0 and c.meta["trimmed"]["full_log"] == cap.FULL_LOG
    assert (c.started, c.stopped) == (t0 + 2970, t0 + 3035)


def test_trim_needs_a_tagged_timestamp_and_a_stopped_capture(tmp_path):
    c, _ = _hour_long_capture(str(tmp_path / ".recording_x"))
    for m in c.markers:
        m.t = None
    assert c.trim_window() is None
    with pytest.raises(ValueError):
        c.trim()
    c.state = cap.RECORDING
    with pytest.raises(RuntimeError):
        c.trim()


def test_a_second_bus_is_recorded_beside_the_first(bus_and_session, tmp_path):
    _, _, session = bus_and_session
    bus2 = VirtualBus()
    sim2 = MachineSimulator(VirtualBackend(bus2), seed=3)
    sim2.start()
    second = Session(VirtualBackend(bus2))
    second.start()
    try:
        c = Capture("two buses")
        c.start(session, str(tmp_path), {"source": "socketcan", "second": {"port": "CAN 2", "bitrate": 500000}},
                second=second)
        time.sleep(1.5)
        c.stop()
    finally:
        second.stop()
        sim2.stop()
    folder = c.save()
    assert cap.SECOND_LOG in os.listdir(folder)
    lines = open(os.path.join(folder, cap.SECOND_LOG)).read().splitlines()
    meta = json.load(open(os.path.join(folder, "capture.json")))["meta"]
    assert len(lines) > 20 and meta["second"]["frames"] == len(lines) and meta["second"]["port"] == "CAN 2"
    assert cap.SECOND_LOG in open(os.path.join(folder, "README.md")).read()


def _booted_with_a_stale_clock(folder, t0=1_700_000_000.0, jump=155_000.0, m0=100.0):
    """Recording since boot on a clock 43 h slow (no battery-backed clock); the network sets it after
    5 s, then 10 more seconds are recorded on the right clock. Seen on the handheld, 2026-12-14."""
    os.makedirs(folder)
    with open(os.path.join(folder, cap.CAPTURE_LOG), "w") as f:
        f.write("# CANopener capture\n")
        for s in range(5):
            f.write(f"({t0 + s:.6f}) can0 7E8#0641000000000000\n")
        for s in range(5, 15):
            f.write(f"({t0 + jump + s:.6f}) can0 7E8#0641000000000000\n")
    with open(os.path.join(folder, cap.MEASUREMENTS_CSV), "w") as f:
        f.write("time,channel,name,value,unit,flag\n")
        f.write(f"{t0 + 1:.6f},obd.battery,Battery,14.3,V,\n{t0 + jump + 9:.6f},obd.battery,Battery,14.2,V,\n")
    c = Capture("Truck", plan=["start"])
    c.folder, c.root = folder, os.path.dirname(folder)
    c.started, c.state, c._clock = t0, cap.RECORDING, t0 - m0
    c.tag(0, t0 + 2)
    return c, t0, jump, m0


def test_a_clock_set_mid_recording_is_noticed_and_the_log_moved_onto_it(tmp_path):
    c, t0, jump, m0 = _booted_with_a_stale_clock(str(tmp_path / ".recording_x"))
    assert c.watch_clock(wall=t0 + 4, mono=m0 + 4) == 0.0                     # steady clock: nothing
    assert c.watch_clock(wall=t0 + jump + 6, mono=m0 + 6) == jump
    assert c.started == t0 + jump and c.markers[0].t == t0 + jump + 2      # length stays right
    assert c.elapsed(now=t0 + jump + 15) == 15
    assert c.watch_clock(wall=t0 + jump + 7, mono=m0 + 7) == 0.0              # once only
    c.state, c.stopped = cap.STOPPED, t0 + jump + 14
    folder = c.save(str(tmp_path / "saved"))
    times = [float(line[1:line.index(")")]) for line in open(os.path.join(folder, cap.CAPTURE_LOG))
             if line.startswith("(")]
    assert times == [t0 + jump + s for s in range(15)]                    # no 43-hour hole
    rows = list(csv.reader(open(os.path.join(folder, cap.MEASUREMENTS_CSV))))
    assert [float(r[0]) for r in rows[1:]] == [t0 + jump + 1, t0 + jump + 9]
    assert os.path.basename(folder) == time.strftime("%Y%m%d_%H%M%S", time.localtime(t0 + jump)) + "_Truck"
    summary = open(os.path.join(folder, cap.SUMMARY_TXT)).read()
    assert "Clock set    +155,000 s while recording" in summary and "0:14.0 long" in summary
    assert len(open(os.path.join(folder, cap.LIVE_CSV)).readlines()) < 100     # not 43 h of empty rows
    c.save()                                                                  # saving again: moved once
    assert float(open(c.log_path).readlines()[1][1:18]) == t0 + jump


def test_a_clock_set_back_is_only_noted(tmp_path):
    c, t0, _jump, m0 = _booted_with_a_stale_clock(str(tmp_path / ".recording_x"))
    assert c.watch_clock(wall=t0 - 3600 + 6, mono=m0 + 6) == -3600
    assert c.started == t0 and c.meta["clock_jumps"][0]["applied"] is True
    c.state = cap.IDLE
    assert c.watch_clock(wall=t0, mono=m0) == 0.0                            # not recording: never


def test_the_summary_says_what_the_watched_second_bus_sent(tmp_path):
    """A capture with a second bus watched (capture-can2.log): its own section, with what it heard,
    the codes it sent by itself and its modules; its frames stay out of the main bus's sections."""
    import os

    from canopener.core import capture as cap
    from canopener.core.capture import Capture
    folder = str(tmp_path / ".recording_2")
    os.makedirs(folder)
    t0 = 1_800_000_000.0
    with open(os.path.join(folder, cap.CAPTURE_LOG), "w") as f:
        f.write("# CANopener capture\n")
        for i in range(20):
            f.write(f"({t0 + i / 2:.6f}) can0 181#0000000000000000\n")
    with open(os.path.join(folder, cap.SECOND_LOG), "w") as f:
        f.write("# CANopener capture\n")
        for i in range(20):
            f.write(f"({t0 + i / 2:.6f}) can1 18FECA00#04FF640001050000\n")      # DM1: SPN 100 FMI 1
    c = Capture("Two buses")
    c.folder, c.root = folder, os.path.dirname(folder)
    c.started, c.stopped, c.state = t0, t0 + 10, cap.STOPPED
    c.meta["second"] = {"port": "CAN 2", "interface": "can1", "bitrate": 250000, "listen_only": True}
    saved = c.save(str(tmp_path / "saved"))
    text = open(os.path.join(saved, cap.SUMMARY_TXT)).read()
    i = text.index("-- Second bus (CAN 2, watched listen-only, 250 kbit/s: capture-can2.log) --")
    part = text[i:text.index("-- ECUs --")]
    assert "20 frames; J1939" in part and "SPN 100" in part and "seen 20x" in part
    assert "00 Engine #1" in part
    main = text[:i]
    assert "SPN 100" not in main                    # not the main bus's code


def test_a_log_started_before_connecting_takes_the_bus_in(bus_and_session, tmp_path):
    """It used to stay empty: "meters only", with REC on the screen."""
    from canopener.core.measure import MeasurementHub
    _bus, _sim, session = bus_and_session
    c = Capture()
    c.start(None, str(tmp_path), {"source": "meters only"}, measurements=MeasurementHub())
    time.sleep(0.2)
    assert c.attach(session, {"source": "SocketCAN can0"}) and not c.attach(session)
    time.sleep(0.5)
    c.stop()
    assert c.frames > 10 and os.path.getsize(c.log_path) > 100
    assert c.meta["source"] == "SocketCAN can0" and c.meta["bus_joined"] >= 0.1
    assert not c.attach(session)                            # only while recording
