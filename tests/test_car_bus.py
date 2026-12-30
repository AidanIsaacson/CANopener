"""What a car broadcasts by itself (core.car_bus): the shipped files, the decoding (checked on frames of
our 2019 F-550), and an adapter listening for it between questions."""

import json
import os
import re

import pytest

from canopener.can.frame import CanFrame
from canopener.core import car_bus
from canopener.core.live import ObdLiveData
from canopener.obd import vin

F550 = "1FDUF5GT3KDA00001"      # (the serial number is made up)


def _ford():
    return car_bus.pick(vin.decode(F550))


def test_the_vin_picks_the_model():
    assert _ford().name == "Ford Super Duty"
    for other in ("1FTFW1ET5DFC10312", "1FDUF5GT3BDA00001", "1HGCM82633A004352"):   # an F-150, a 2011, a Honda
        assert car_bus.pick(vin.decode(other)) is None
    assert car_bus.pick(None) is None


def test_shipped_files_say_what_each_value_was_checked_against():
    folder = car_bus.folders()[1]
    for name in os.listdir(folder):
        with open(os.path.join(folder, name), encoding="utf-8") as f:
            doc = json.load(f)
        bus = car_bus.parse(doc)
        assert doc["source"] and len({v.key for v in bus.values}) == len(bus.values)
        for v in bus.values:
            assert v.evidence and re.search(r"20\d\d", v.evidence), v.name
            assert 0 <= v.byte * 8 + 7 - v.bit <= 64 - v.bits, v.name


def test_frames_of_the_truck_decode():
    """Real frames (2026-12-28), and what the truck answered to the same question at the time."""
    live = ObdLiveData()
    live.use_bus(_ford())
    t = 1000.0
    frames = {0x204: "c1df7d04fe000000", 0x202: "0434000060b513b5", 0x156: "8f93000003000000",
              0x171: "3571600000000000", 0x175: "000000004000068b", 0x430: "0b03ff9c66411391",
              0x242: "00392000e1000001", 0x14C: "0000a00000fa0000", 0x042: "0102"}
    live._feed([CanFrame(i, bytes.fromhex(d), False, t) for i, d in frames.items()])
    got = {r.sig.name: r for r in live.rows.values()}
    assert got["Engine speed"].value == pytest.approx(2556)
    assert got["Vehicle speed"].value == pytest.approx(50.45)
    assert got["Engine coolant temp"].value == 83 and got["Engine oil temp"].value == 87
    assert got["Gear"].value == 3 and got["Odometer"].value == 262044 and got["DEF level"].value == 100
    assert got["Battery voltage"].value == pytest.approx(14.06, abs=.01)
    regen = got["DPF regeneration"]
    assert regen.sig.text(regen.value) == "running"
    row = got["Gear"]
    assert live.source_label(row.sa) == "Heard on the bus" and live.ids(row) == ("Bus", "171")
    assert live.matches(row.key, "heard on") and row.key not in live.polled()
    live.use_bus(None)
    n = len(live.rows)
    live._feed([CanFrame(0x165, bytes(8), False, t)])
    assert len(live.rows) == n


def test_the_controls_read_as_they_were_worked():
    """Frames of the parked truck (2026-12-28), one per control as its driver worked it."""
    bus = _ford()
    said = lambda i, d: {v.name: v.text(x) for v, x in bus.feed(CanFrame(i, bytes.fromhex(d), False))}   # noqa: E731
    assert said(0x3B3, "4048001210058002") == {
        "Parking brake": "on", "Driver's door": "closed", "Passenger's door": "closed"}
    assert said(0x3B3, "4048001210050022")["Driver's door"] == "open"
    assert said(0x3B3, "4048001210058012")["Passenger's door"] == "open"
    assert said(0x083, "10e0800000000000") == {"Turn signal switch": "left", "Wiper switch": "off"}
    assert said(0x083, "20e0800000000000")["Turn signal switch"] == "right"
    assert said(0x083, "03e0800000100000")["Wiper switch"] == "low"
    lights = said(0x3C3, "5c8c000000000000")
    assert lights["Headlight switch"] == "on" and lights["High beams"] == "off"
    assert said(0x3C3, "420c000000000000")["High beams"] == "on"
    assert said(0x3C3, "700f000000008000")["Reverse lights"] == "on"
    assert said(0x04C, "306fff8000000000")["Driver's seat belt"] == "buckled"
    assert said(0x230, "e00200009b138800")["Gear lever"] == "R" and said(0x230, "100600009b138800")["Gear lever"] == "D"


def test_all_ones_is_no_value_and_enums_read_as_words():
    v = car_bus.BusValue(0x100, 0, 7, 8, "x")
    assert v.decode(b"\xff") is None and v.decode(b"\x10") == 16 and v.decode(b"") is None
    brake = next(v for v in _ford().values if v.name == "Brake pedal")
    assert brake.text(1) == "released" and brake.text(2) == "pressed" and brake.text(3) is None


def test_the_streamer_listens_between_questions():
    from types import SimpleNamespace

    from canopener.core import obd_stream
    asked, heard = [], []
    client = SimpleNamespace(available=True, read_pid=lambda *a: asked.append(a) or 1, session=None)
    st = obd_stream.ObdStreamer(client)
    st.listen = heard.append
    for _ in range(3):
        st._read((0x7E8, 0x0C))
    assert len(asked) == 3 and heard == [obd_stream.LISTEN_S]       # once, not before every question
    st._listened = 0.0
    st.listen = lambda s: (_ for _ in ()).throw(OSError("gone"))
    st._read((0x7E8, 0x0C))                                         # a lost link shows with the question instead
    assert len(asked) == 4


def test_the_handheld_hears_the_car_once_its_vin_is_known():
    """DeviceContext: the VIN picks the broadcast list, Live and the streamer use it, a step says so, and
    car.listen switches it off."""
    from types import SimpleNamespace

    from canopener.core.settings import Settings
    from canopener.device.context import DeviceContext
    ctx = DeviceContext(Settings())
    try:
        report = SimpleNamespace(vin=F550, vin_info=vin.decode(F550), extended="", modules=[])
        ctx.car = SimpleNamespace(obdb_commands=[], titles=lambda: {0x728: "Instrument cluster"},
                                  obdb_decoder=lambda: None, report=report)
        ctx.session = SimpleNamespace(backend=SimpleNamespace(listen=lambda s: 0))
        ctx.obd_streamer = SimpleNamespace(listen=None, extra=None, recall=lambda m: None)
        ctx._car_extended()
        assert ctx.obd_live.bus.name == "Ford Super Duty" and ctx.obd_streamer.listen is not None
        assert ctx.obd_live.source_label(0x728) == "Instrument cluster (728)"
        assert ctx.obd_live.source_label(0x768) == "ECU 768"
        assert "broadcasts: Ford Super Duty" in ctx.car_steps[-1].text
        ctx.car_set_listen(False)
        assert ctx.obd_live.bus is None and ctx.obd_streamer.listen is None
    finally:
        ctx.session = ctx.obd_streamer = ctx.car = None
        ctx.shutdown()


def test_values_a_profile_names_live_on_the_cars_page():
    """They have no PID: searching the list, a code's PIDs and what to poll must take that."""
    from canopener.core import profiles
    from canopener.core.live import HEARD, ObdLiveData
    from canopener.core.session import Session
    profiles.apply(profiles.parse_profile({"name": "My car", "protocol": "obd2", "signals": [
        {"name": "Brake pedal", "id": "0x123", "start": 0, "length": 1}]}, "my-car"))
    try:
        s, m = Session(None), ObdLiveData()
        s.feed(CanFrame(0x123, bytes(8), False, 1000.0))
        assert m.sample(s)
        (key,) = m.order
        assert key[1] == HEARD and m.matches(key) and m.matches(key, "brake") and not m.matches(key, "0c")
        assert m.find_pids([0x0C]) == [] and m.polled() == [] and m.ids(m.rows[key]) == ("Bus", "123")
    finally:
        profiles.apply(None)
