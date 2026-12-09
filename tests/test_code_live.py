"""core.code_live: a J1939 or CANopen fault code's group of live values."""
import time

import pytest

from canopener.core import code_live, connection, devices, profiles
from canopener.core.live import LiveData
from canopener.j1939.signals import all_signals


def test_every_spn_in_the_groups_is_one_canopener_decodes():
    known = {s.spn for s in all_signals() if s.spn is not None}
    for spn, group in code_live.SPN_GROUPS.items():
        assert spn in known and set(group) <= known, spn
        assert spn not in group and len(set(group)) == len(group), spn


def test_the_order_is_the_code_then_the_profile_then_the_group_then_engine_speed():
    p = profiles.parse_profile({"name": "x", "watch": {"spns": {"100": [513, "Boom angle"]},
                                                       "emcy": {"0xFF01": "Pump temperature"}}})
    assert p.watch_spns == {100: (513, "Boom angle")} and p.watch_emcy == {0xFF01: ("Pump temperature",)}
    want = code_live.j1939_spns(100, 18, p)
    assert want[:3] == [100, 513, "Boom angle"] and want[3:5] == [175, 98] and want[-1] == 190
    assert code_live.BATTERY not in want                        # FMI 18 isn't a voltage fault
    assert code_live.j1939_spns(97, 3)[-3:] == [168, 158, 190]   # FMI 3 is: the supply voltages too
    assert code_live.j1939_spns(190) == [190, 513, 92, 91, 515]  # engine speed only once
    base = profiles.parse_profile({"name": "b", "watch": {"spns": {"97": [94]}}})
    assert profiles.merged(base, p).watch_spns == {97: (94,), 100: (513, "Boom angle")}
    with pytest.raises(profiles.ProfileError):
        profiles.parse_profile({"name": "x", "watch": {"spns": {"oil": [1]}}})


def _model(kind, seconds, profile=None):
    if profile:
        profiles.apply(profiles.find(profile))
    conn = connection.open_connection(kind)
    m = LiveData()
    end = time.time() + seconds
    while time.time() < end:
        m.sample(conn.session)
        time.sleep(0.2)
    conn.close()
    return m


def test_j1939_codes_on_the_simulator():
    m = _model(connection.SIMULATOR, 3)
    names = lambda rel: [m.rows[k].sig.name for k in rel.keys]  # noqa: E731
    oil = code_live.resolve(m, code_live.Code(spn=100, fmi=18, sa=0))
    assert names(oil)[0] == "Oil pressure" and {"Oil temp", "Coolant temp"} <= set(names(oil))
    assert names(oil)[-1] == "Engine speed" and "Oil filter diff. pressure" in oil.missing
    assert "Oil pressure" in oil.why and not oil.guess
    batt = code_live.resolve(m, code_live.Code(spn=168, fmi=4, sa=0))
    assert {"Charging system voltage", "Keyswitch voltage"} <= set(names(batt)) and "supply voltages" in batt.why
    oem = code_live.resolve(m, code_live.Code(spn=520205, fmi=11, sa=0))     # a maker's code: engine speed only
    assert names(oem) == ["Engine speed"] and oem.missing == []


def test_canopen_codes_by_class_by_profile_and_by_device():
    m = _model(connection.CANOPEN_SIM, 2.5, "sim-canopen")
    names = lambda rel: [m.rows[k].sig.name for k in rel.keys]  # noqa: E731
    temp = code_live.resolve(m, code_live.Code(node=1, emcy=0x4210))
    assert names(temp) == ["Controller temperature", "Motor temperature"] and temp.guess
    assert "best guess" in temp.why
    assert names(code_live.resolve(m, code_live.Code(node=1, emcy=0x3210))) == ["Battery voltage (traction)"]
    comms = code_live.Code(node=2, emcy=0x8130)
    assert code_live.resolve(m, comms).keys == [] and not code_live.can_show(comms)

    p = profiles.parse_profile({"name": "x", "watch": {"emcy": {"0x8130": ["Pump speed", "No such value"]}}})
    rel = code_live.resolve(m, comms, p)
    assert names(rel) == ["Pump speed"] and rel.missing == ["No such value"] and not rel.guess
    assert code_live.can_show(comms, p)

    dev = devices.Device(id="made-up", name="Made-up controller", maker="Nobody", vendor=None, source="a test",
                         faults={"0x4210": {"name": "Too hot", "watch": ["Motor temperature"]}})
    devices.assign(1, dev)
    try:
        assert devices.assigned(1) is dev
        rel = code_live.resolve(m, code_live.Code(node=1, emcy=0x4210))
        assert names(rel) == ["Motor temperature"] and not rel.guess and "device" in rel.why
    finally:
        devices.assign(1, None)
    assert devices.assigned(1) is None
