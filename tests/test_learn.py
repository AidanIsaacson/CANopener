"""core.learn: a value a controller gives when asked, found in what it broadcasts. Made-up controllers, shaped
like three Zapi ones on a Hyster-Yale rider (2026-12-29): temperatures side by side, a voltage in finer steps."""

import dataclasses
import json
import random
import threading
import time

import pytest

from canopener.can.frame import CanFrame
from canopener.canopen import objects, sdo
from canopener.core import auto, devices, learn, profiles
from canopener.core.session import Session
from canopener.sim.replay import ReplayMachine

NODES = {1: (20, 16, 3618), 2: (31, 18, 3622), 12: (27, 23, 3605)}      # motor °C, controller °C, battery 0.01 V


def _world(rounds=3, nodes=None):
    streams, answers = {}, []
    for n, (motor, ctrl, volts) in (nodes or NODES).items():
        for k in range(rounds * 10):
            t = k * 0.1
            streams.setdefault((n, 1), []).append((t, bytes([0, 0, 3, 128 * (k % 2)]) + (volts + k % 3).to_bytes(
                2, "little") + bytes(2)))
            streams.setdefault((n, 2), []).append((t, bytes([motor, 0, ctrl, 0, 40 + k % 5, 0, 0, 0])))
        for r in range(rounds):
            t = r * 1.0 + 0.03
            answers += [learn.Answer(t, n, "Motor temperature", motor, unit="°C"),
                        learn.Answer(t, n, "Controller temperature", ctrl, unit="°C"),
                        learn.Answer(t, n, "Key voltage", round(volts / 10), 0.1, unit="V"),
                        learn.Answer(t, n, "Motor speed", 0, 0.3, unit="rpm")]
    return answers, streams


def test_the_same_number_at_the_same_place_in_every_controller():
    answers, streams = _world()
    got = {f.name: f for f in learn.match(answers, streams)}
    assert set(got) == {"Motor temperature", "Controller temperature", "Key voltage"}       # speed 0 says nothing
    m, c, v = got["Motor temperature"], got["Controller temperature"], got["Key voltage"]
    assert (m.pdo, m.start, m.length, m.order, m.nodes) == (2, 0, 2, "little", [1, 2, 12]) and m.sure
    assert (c.pdo, c.start) == (2, 2) and (v.pdo, v.start, v.length) == (1, 4, 2)
    assert v.scale == pytest.approx(0.01) and "3 controllers at the same place" in v.why     # its own finer step
    sig = profiles.parse_signal(v.signal(12))
    assert sig.name == "Key voltage?" and sig.can_id == 0x18C
    assert sig.decode(streams[12, 1][0][1]) == pytest.approx(36.05)
    assert v.signal(12, days=2)["name"] == "Key voltage"            # confirmed by a second session


def test_one_reading_on_its_way_may_miss_and_a_wrong_controller_is_left_out():
    answers, streams = _world(rounds=4)
    late = next(i for i, a in enumerate(answers) if a.name == "Motor temperature" and a.node == 1)
    answers[late] = dataclasses.replace(answers[late], raw=24)
    streams[21, 2] = [(t, bytes([240, 0, 1])) for t, _d in streams[1, 2]]       # a second processor: same maker,
    answers += [learn.Answer(r + .03, 21, "Motor temperature", 20, unit="°C") for r in range(4)]     # its own layout
    f = next(f for f in learn.match(answers, streams) if f.name == "Motor temperature")
    assert f.nodes == [1, 2, 12] and (f.pdo, f.start) == (2, 0)


def test_what_cant_be_told_apart_isnt_named():
    same = {n: (22, 22, v) for n, (_m, _c, v) in NODES.items()}     # both temperatures alike, everywhere
    assert {f.name for f in learn.match(*_world(nodes=same))} == {"Key voltage"}


def test_made_up_answers_are_hardly_ever_believed():
    answers, streams = _world()
    rng, sure, tried = random.Random(3), 0, 0
    for k in range(40):
        by = {}
        fake = [dataclasses.replace(a, raw=round(a.raw * by.setdefault((a.node, a.name), rng.choice(
            (rng.uniform(.4, .8), rng.uniform(1.25, 1.7)))))) for a in answers if a.raw]
        got = learn.match(fake, streams, seed=k)
        sure, tried = sure + sum(f.sure for f in got), tried + 3
    assert sure <= tried * 0.03


def test_a_layout_from_another_truck_has_to_agree_with_the_controllers_own_answer():
    answers, streams = _world()
    here = {"name": "Motor temperature?", "start": 0, "length": 2, "unit": "°C"}
    assert learn.fits(here, 1, 2, answers, streams) is True
    assert learn.fits({**here, "start": 4}, 1, 2, answers, streams) is False
    assert learn.fits({**here, "name": "Motor speed"}, 1, 2, answers, streams) is None      # it said 0
    assert learn.fits(here, 9, 2, answers, streams) is None                                 # never asked


def test_what_was_found_is_kept_per_kind_of_controller(tmp_path):
    file = str(tmp_path / "learned" / "layouts.json")
    f = learn.match(*_world())[0]
    day = 86400.0
    assert learn.remember(f, 0x1234, "AE2M", "108", file=file, now=day * 10) == 1
    assert learn.remember(f, 0x1234, "AE2M", "108", file=file, now=day * 10 + 60) == 1      # the same day
    assert learn.remember(f, 0x1234, "AE2M", "108", file=file, now=day * 12) == 2
    row = learn.known(0x1234, "AE2M", "108", file=file)[0]
    assert row["name"] == f.name and len(row["days"]) == 2 and learn.known(0x1234, "AE2M", "109", file=file) == []
    (tmp_path / "bad.json").write_text("not json")
    assert learn.load(str(tmp_path / "bad.json")) == {}


def _truck():
    """Two traction controllers (hardware 'AE2M'), what they answer and what they send."""
    said, sent = [], []
    for n in (1, 2):
        motor, ctrl, volts = NODES[n]
        values = {(objects.DEVICE_TYPE, 0): b"\x41", (objects.HARDWARE_VERSION, 0): b"AE2M",
                  (objects.SOFTWARE_VERSION, 0): b"108", (objects.IDENTITY, 1): b"Zapi",
                  (0x2110, 0): bytes([motor, 0]), (0x210F, 0): bytes([ctrl]), (0x2151, 0): b"\0\0",
                  (0x21F8, 0): b"\0\0"}
        for (index, sub), v in values.items():
            said.append(CanFrame(0x580 + n, sdo.upload_answer(index, sub, v)[0], False, 1000.0))
        sent.append((0x180 + n, bytes([0, 0, 3, 0]) + volts.to_bytes(2, "little") + bytes(2)))
        sent.append((0x280 + n, bytes([motor, 0, ctrl, 0, 0, 0, 0, 0])))
    sent.append((0x6A3, bytes.fromhex("4095410C00000000")))
    sent.append((0x683, bytes.fromhex("4B95410C00000000")))
    return said, sent


def test_auto_names_them_and_a_second_day_confirms(tmp_path, monkeypatch):
    monkeypatch.setattr(learn, "path", lambda: str(tmp_path / "layouts.json"))
    monkeypatch.setattr(auto, "ROUND_GAP", 0.15)
    said, sent = _truck()
    for day in ("first", "second"):
        s = Session(ReplayMachine(said).backend())
        s.start()
        stop = threading.Event()

        def flow(s=s, stop=stop):
            while not stop.is_set():
                for can_id, d in sent:
                    s.feed(CanFrame(can_id, d, False, time.time()))
                time.sleep(0.02)
        th = threading.Thread(target=flow, daemon=True)
        th.start()
        try:
            time.sleep(0.3)
            steps = []
            m = auto.AutoScan(s, listen=0.0, sdo_timeout=0.05, sweep=False, on_step=steps.append).run()
        finally:
            stop.set()
            th.join()
            s.stop()
        named = {g["name"]: g for g in m.signals if "note" in g}
        mark = "?" if day == "first" else ""
        # two controllers may not be enough to be sure of both; what is named is right, and says why
        assert named and set(named) <= {f"Node {n:02X}: {w} temperature{q}" for n in (1, 2) for w in (
            "Motor", "Controller") for q in ("?", mark)}
        for name, g in named.items():
            assert g["id"] in ("0x281", "0x282") and g["start"] == (0 if "Motor" in name else 2)
            assert "by chance" in g["note"]
        assert any("found in what node(s) 01, 02 broadcast" in x.text for x in steps)
        assert profiles.parse_profile(m.profile_doc())
        doc = learn.load()
        for rows in doc.values():
            for r in rows:
                r["days"] = ["2026-01-01"]
        (tmp_path / "layouts.json").write_text(json.dumps(doc))
    devices.assign_all({})
