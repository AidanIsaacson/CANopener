"""An electric truck's battery voltage: which battery it is, and an alarm when it's too low (core.pack_voltage)."""

import time

import pytest

from canopener.can.frame import CanFrame
from canopener.core import pack_voltage as pv
from canopener.core import profiles
from canopener.core.session import Session

KEY = ("k", 1)


def _run(volts, watch=None, setting="auto", t0=1000.0, every=0.2, name="Battery voltage"):
    """Feed one value over time; (watch, [(when, "sound" or "over")])."""
    w, out = watch or pv.PackWatch(), []
    for i, v in enumerate(volts):
        t, had = t0 + i * every, w.alarm is not None
        if w.update({KEY: pv.Reading(name, v, t)}, t, setting):
            out.append((round(t - t0, 1), "sound"))
        if had and w.alarm is None:
            out.append((round(t - t0, 1), "over"))
    return w, out


@pytest.mark.parametrize("rest,nominal", [
    (25.4, 24), (38.0, 36), (36.2, 36), (31.0, 36), (50.8, 48), (13.8, 0), (83.0, 0)])
def test_the_first_seconds_say_which_battery(rest, nominal):
    w, out = _run([rest] * 25)
    assert w.found == nominal and not out


def test_a_36_volt_truck_sagging_under_30():
    # as a Hyster-Yale rider with a weak battery did, raising its mast (2026-12-29): 34.4 V, down to 27.1
    w, out = _run([34.4] * 20 + [31.0] * 5 + [28.0, 27.1, 27.5, 28.4] + [33.8] * 60)
    assert w.found == 36 and [e for _t, e in out] == ["sound", "over"]          # it doesn't become a 24 V truck
    start, end = out[0][0], out[1][0]
    assert 5.0 < start < 6.0 and end - start >= pv.SHOW - 0.8                   # up long enough to be seen
    w, _out = _run([34.4] * 20 + [28.0, 27.1, 28.4])
    head, why = w.text()
    assert head == "Battery low: 28.4 V (lowest 27.1 V)" and "36 V truck (34 V when connected)" in why
    assert w.low == w.marked == {KEY}


def test_what_is_not_an_alarm():
    assert not _run([38.0] * 20 + [30.4] * 30)[1]                   # working hard, still over the limit
    assert not _run([38.0] * 20 + [28.0] + [37.0] * 20)[1]          # one odd reading
    assert not _run([38.0] * 20 + [0.0] * 20)[1]                    # the key turned off
    assert not _run([38.0] * 20 + [25.0] * 20, setting=0)[1]        # switched off
    assert not _run([26.2] * 20 + [23.5] * 20)[1]                   # a healthy 24 V stacker at 246 A


def test_slow_readings_and_a_battery_set_by_hand():
    assert [e for _t, e in _run([38.0] * 5 + [29.0] * 3, every=1.0)[1]] == ["sound"]      # (asked for, once a second)
    w, out = _run([41.0] * 20 + [39.0] * 5, setting=48)             # a 48 V battery already down when connected
    assert out and "set in Settings" in w.text(48)[1]


def test_it_sounds_once_for_a_battery_that_stays_low_and_not_at_every_dip():
    assert [e for _t, e in _run([36.0] * 20 + [28.0] * 200)[1]] == ["sound"]
    w, out = _run([36.0] * 20 + ([28.0] * 5 + [36.0] * 5) * 12)
    assert [e for _t, e in out] == ["sound"] and w.alarm is not None            # one alarm, still up
    old = {KEY: pv.Reading("Battery voltage", 28.0, 1000.0)}                    # nobody's reading it any more
    for i in range(60):
        w.update(old, 1100.0 + i * .2)
    assert w.alarm is None and not w.low


def test_dismissed_it_is_quiet_for_five_minutes_and_silent_after():
    w, out = _run([36.0] * 20 + [28.0] * 10)
    assert len(out) == 1 and w.notice()[0]
    w.dismiss()
    assert w.notice() == ("", "") and w.low                                     # (Live still shows it in red)
    # it recovers and dips again within the five minutes: nothing
    w, out = _run([36.0] * 40 + [28.0] * 20, w, t0=1010.0)
    assert ("sound" not in [e for _t, e in out]) and w.alarm is not None and w.notice() == ("", "")
    # still low when they're over, or low again: the notice is back, without the sound
    w, out = _run([28.0] * 10, w, t0=1000.0 + pv.QUIET + 10)
    assert not out and w.notice()[0].startswith("Battery low")
    w, out = _run([36.0] * 60 + [28.0] * 10, w, t0=1400.0)
    assert [e for _t, e in out] == ["over"] and w.notice()[0]
    w.reset()                                                                   # another connection: as new
    w, out = _run([36.0] * 20 + [28.0] * 10, w, t0=1500.0)
    assert [e for _t, e in out] == ["sound"] and w.notice()[0]


@pytest.mark.parametrize("name,yes", [
    ("Battery voltage", 1), ("Keyswitch voltage", 1), ("Key voltage", 1), ("Battery voltage (display's reading) ?", 1),
    ("Lowest cell voltage", 0), ("Capacitor voltage", 0), ("Nominal Voltage", 0), ("Charging system voltage", 0),
    ("Empty Volts Per Cell", 0), ("Measured voltage of 12V supply.", 0)])
def test_which_values_count(name, yes):
    assert pv.is_pack(name, "V") == bool(yes) and not pv.is_pack(name, "A")


TRUCK = {"name": "Truck", "protocol": "canopen", "signals": [
    {"name": "Battery voltage", "id": "0x181", "start": 4, "length": 2, "scale": 0.01, "unit": "V", "decimals": 2},
    {"name": "Motor speed", "id": "0x181", "start": 0, "length": 2, "unit": "rpm"}],
    "reads": [{"name": "Keyswitch voltage", "node": "0x01", "index": "0x2114", "length": 2, "scale": 0.1, "unit": "V"}]}


def _say(s, volts, t=None):
    s.feed(CanFrame(0x181, bytes(4) + round(volts * 100).to_bytes(2, "little") + bytes(2), False, t or time.time()))


@pytest.fixture
def truck():
    profiles.apply(profiles.parse_profile(TRUCK, "truck"))
    yield
    profiles.apply(None)


def test_readings_from_the_bus(truck):
    s = Session(None)
    _say(s, 36.2)
    s.feed(CanFrame(0x701, b"\x05", False, time.time()))
    s.feed(CanFrame(0x581, bytes.fromhex("4B14210066010000"), False, time.time()))      # 0x2114 = 358
    assert {r.name: round(r.volts, 2) for r in pv.readings(s).values()} == \
        {"Battery voltage": 36.2, "Keyswitch voltage": 35.8}
    s.feed(CanFrame(0x0CF00400, bytes([0, 0, 0, 0, 0x20, 0, 0, 0]), True, time.time()))
    assert not pv.readings(s)                           # an engine: its starter pulls lower than this
