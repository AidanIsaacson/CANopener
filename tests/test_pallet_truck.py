"""A pallet truck whose controller sends no EMCY, keeps its fault log in object 0x1004, and shares its bus with a
telematics box that asks the same nodes (shaped like a Zapi COMBIACX walkie recorded on 2026-11-03; the bytes are
made up apart from its alarm numbers, identity and the shape of the messages)."""

import json
import threading
import time

import pytest

from canopener.can.frame import CanFrame
from canopener.canopen import nmt, objects, sdo
from canopener.core import auto, canopen, devices, manners, profiles, scan
from canopener.core.session import Session
from canopener.sim.replay import ReplayMachine

T0 = 1000.0
AXM = {(objects.DEVICE_TYPE, 0): bytes(4), (objects.DEVICE_NAME, 0): b"\0\0NA", (objects.HARDWARE_VERSION, 0): b"AXM ",
       (objects.SOFTWARE_VERSION, 0): b"0.58", (0x1004, 0): b"\x02\0\0\0", (0x1004, 1): bytes.fromhex("F8000801"),
       (0x1004, 2): bytes.fromhex("D1000901")}
AXS = {**AXM, (objects.HARDWARE_VERSION, 0): b"AXS ",
       (0x1004, 0): b"\x01\0\0\0", (0x1004, 1): bytes.fromhex("D1000901")}


def _f(can_id, data, t):
    return CanFrame(can_id, bytes(data), extended=False, timestamp=t)


def _traffic(alarm="000000000011", secs=3.0):
    out = []
    for i in range(int(secs / 0.05)):
        t = T0 + i * .05
        out += [_f(0x1E0, bytes(8), t), _f(0x388, bytes(8), t + .001)]
        if i % 5 == 0:
            out += [_f(0x700 + n, [nmt.OPERATIONAL], t + .002) for n in (8, 9, 0x60, 0x70)]
        if i % 20 == 0:
            out += [_f(0x288, bytes.fromhex(alarm), t + .003), _f(0x289, bytes(5), t + .004)]
    return out


def _answers(node, values, t):
    out = []
    for (index, sub), v in values.items():
        out.append(_f(0x600 + node, sdo.upload_request(index, sub), t))
        out += [_f(0x580 + node, p, t + .001 * (k + 1)) for k, p in enumerate(sdo.upload_answer(index, sub, v))]
        t += .05
    return out


@pytest.fixture
def truck():
    """(session, what it's been sent) on the recorded truck, with the profile that knows it in use."""
    made = []

    def make(alarm="000000000011", profile="zapi-combiacx"):
        rec = ReplayMachine(_traffic(alarm) + _answers(8, AXM, 1003.5) + _answers(9, AXS, 1004.5))
        backend = rec.backend()
        s = Session(backend)
        s.start()
        made.append(s)
        profiles.apply(profiles.find(profile))
        rec.feed_into(s, 3.0)
        return s, backend
    yield make
    for s in made:
        s.stop()
    profiles.apply(None)
    devices.assign_all({})


def _rows(result):
    return {(c.status, c.node, c.label): c.text for c in result.canopen}


def test_its_fault_log_and_the_alarm_it_broadcasts(truck):
    s, _b = truck("0300F8436011")
    r = scan.run_scan(s, scan.FULL, 0.1)
    rows = _rows(r)
    # active: the broadcast number, and the node it's about; stored: from 0x1004, each module's own, once
    assert rows["Active", 8, "Zapi 248"].startswith("No Can Msg. (about Node 60")
    assert rows["Stored", 8, "Zapi 248"] == "No Can Msg." and rows["Stored", 9, "Zapi 209"] == "Param Restore"
    assert len(rows) == 3 and r.active_count == 1 and not r.unsure
    stored = next(c for c in r.canopen if c.status == "Stored")
    assert "1004" in stored.where_text and stored.number_text == "Zapi 248"
    # the alarm goes: only what's stored is left
    s.feed(_f(0x288, bytes(6), time.time()))
    assert {c.status for c in canopen.codes(s)} == {"Stored"}


def test_an_alarm_not_heard_lately_is_not_active(truck):
    s, _b = truck("4000E4330011")
    assert [c.text for c in canopen.codes(s) if c.status == "Active"] == ["Tiller Open"]
    s.feed(_f(0x708, [nmt.OPERATIONAL], time.time() + 60))
    assert not [c for c in canopen.codes(s) if c.status == "Active"]


def test_no_list_of_errors_is_not_no_errors(truck):
    s, _b = truck(profile="generic-canopen")            # nothing says where this one keeps its codes
    r = scan.run_scan(s, scan.STORED, 0.1)
    assert not r.canopen and r.canopen_no_list and "none keeps its codes" in r.unsure or r.canopen_silent and r.unsure


def test_auto_names_it_and_its_codes_stay_named_under_another_profile(truck):
    s, _b = truck(profile="generic-canopen")
    m = auto.AutoScan(s, listen=0.0, sdo_timeout=0.1).run()
    got = {mod.address: mod.device.id for mod in m.modules if mod.device is not None}
    assert got == {8: "zapi-combiacx", 9: "zapi-combiacx-second"}
    profiles.apply(profiles.find("generic-j1939-canopen"))              # (a profile that names no devices)
    assert devices.assigned(8) is None
    auto.keep_devices(m)
    assert devices.assigned(8).id == "zapi-combiacx"
    assert ("Stored", 8, "Zapi 248") in _rows(scan.run_scan(s, scan.STORED, 0.1))


def test_somebody_elses_answer_is_not_ours(truck):
    """The telematics box asks node 08 too: its answer, and a stuck sender's empty refusals, come in between."""
    s, b = truck()
    send = b.send

    def busy(frame):
        s.feed(_f(0x588, bytes.fromhex("43031001E400E400"), time.time()))
        s.feed(_f(0x588, bytes.fromhex("8000000000000000"), time.time()))
        threading.Timer(0.03, send, (frame,)).start()
    b.send = busy
    client = canopen.CanopenClient(s, timeout=0.5)
    assert client.upload(8, objects.HARDWARE_VERSION, 0) == b"AXM "
    client.close()


def test_asking_waits_for_the_other_askers_answer_and_a_clear_warns_about_it(truck):
    s, b = truck()
    assert not canopen.others_asking(s, [8])
    ask = sdo.upload_request(objects.ERROR_HISTORY, 1)
    for ago in (4.2, 2.1):
        s.feed(_f(0x608, ask, time.time() - ago))
        s.feed(_f(0x588, bytes.fromhex("4303100100000000"), time.time() - ago + .003))
    assert manners.of(s).others() == [8] and not canopen.others_asking(s, [9])
    assert canopen.warning_clear_nodes([8], s).startswith("Something else on this machine keeps asking")
    client, t = canopen.CanopenClient(s, timeout=0.5), time.time()
    s.feed(_f(0x608, ask, t))                                           # its question is open ...
    threading.Timer(0.1, s.feed, (_f(0x588, bytes.fromhex("4303100100000000"), t + .1),)).start()
    client.upload(8, objects.HARDWARE_VERSION, 0)
    assert 0.09 < time.time() - t < 0.45                                # ... so ours came after its answer
    client.close()


def test_a_bus_jammed_with_orders_is_said_in_words(truck):
    s, _b = truck()
    assert not canopen.jam(s)
    now = time.time()
    for i in range(120):                                # eight bytes, as the truck's stuck sender sent it
        s.feed(_f(0x000, bytes.fromhex("8000000000000000"), now + i * .016))
    s.feed(_f(0x708, [nmt.PRE_OPERATIONAL], now + 2))
    text = canopen.jam(s)
    assert text.startswith("The bus is jammed") and "unplug the telematics box" in text
    assert sum("pre-operational" in e.lower() for _t, e in s.canopen.events if e.startswith("NMT")) == 1
    m = auto.AutoScan(s, listen=0.0, sdo_timeout=0.1).run()
    assert text in m.cautions
    s.feed(_f(0x708, [nmt.PRE_OPERATIONAL], now + 9))
    assert not canopen.jam(s)                           # over


def test_a_plugins_device_file_builds_on_the_built_in_entry(tmp_path, monkeypatch, truck):
    from canopener import plugins
    doc = {"vendor": "0x4950415A", "maker": "Zapi", "anonymous": ["NA"], "devices": [
        {"id": "zapi-combiacx", "name": "Zapi COMBIACX", "like": "zapi-combiacx", "match": {"hardware": ["AXM"]},
         "faults": {"zapi:150": {"name": "Starting", "zapi": 150}},
         "clear_by": {"object": "0x1004:0", "values": [0], "size": 1, "name": "fault log",
                       "known": "as we saw it done"}}]}
    (tmp_path / "z.json").write_text(json.dumps(doc))
    monkeypatch.setattr(plugins, "extra_device_dirs", lambda: [str(tmp_path)])
    lib = devices.load()
    d = lib.get("zapi-combiacx")
    assert d.log == 0x1004 and d.alarm.cob(8) == 0x288
    assert [d.fault_text(n, n) for n in (66, 150, 228, 74)] == [
        "Battery Low", "Starting", "Tiller Open",
        lib.get("zapi-2uc").numbers[74]]
    assert 0x6970615A in lib.vendors[0x4950415A].also                   # the built-in file's other vendor ID
    devices.assign(8, d)
    assert "as we saw it done" in canopen.warning_clear(8)
    s, b = truck()
    devices.assign(8, d)
    client = canopen.CanopenClient(s, timeout=0.2)
    with pytest.raises(canopen.SdoError):               # (the recorded truck doesn't take writes)
        client.clear_error_history(8)
    client.close()
    assert bytes.fromhex("2F04100000000000") in [bytes(f.data) for f in b.sent]


def test_text_with_zeros_in_front():
    assert objects.as_text(b"\0\0NA") == "NA" and objects.as_text(b"\0\0") == ""
    assert objects.as_text(b"AXM \0x") == "AXM"
