"""Values a CANopen module only gives when asked: which ones (Auto), how often (the budget), and
staying out of the machine's own way (core.sdo_stream)."""

import time

from canopener import canopen
from canopener.can.frame import CanFrame
from canopener.canopen import objects, sdo
from canopener.core import auto, devices, live, profiles, sdo_stream
from canopener.core.canopen import node_src
from canopener.core.session import Session
from canopener.sim.replay import ReplayMachine

KEY_V, CAP_V, TEMP = (0x2114, 0), (0x21D1, 0), (0x210F, 0)


def _ace0(node=0x08):
    """A traction controller as the R30XM3's answered (2026-12-09): no current or motor speed here."""
    out, t = [], 1000.0
    for (index, sub), v in {(objects.DEVICE_NAME, 1): b"NA  ", (objects.HARDWARE_VERSION, 1): b"ACE0",
                            (objects.IDENTITY, 1): (0x4950415A).to_bytes(4, "little"), KEY_V: b"\xe7\x0f\x00\x00",
                            CAP_V: b"\x13\x0f\x00\x00", TEMP: b"\x11\x00\x00\x00"}.items():
        out.append(CanFrame(0x580 + node, sdo.upload_answer(index, sub, v)[0], extended=False, timestamp=t))
        t += 0.01
    for index in (objects.DEVICE_NAME, objects.HARDWARE_VERSION):
        out.append(CanFrame(0x580 + node, sdo.abort_answer(index, 0, 0x06090011), extended=False, timestamp=t))
    return ReplayMachine(out)


def _connected():
    session = Session(_ace0().backend())
    session.start()
    session.feed(CanFrame(0x588, sdo.upload_answer(0x21DF, 0, bytes(4))[0], extended=False, timestamp=time.time()))
    return session


def test_auto_asks_each_module_once_and_live_data_goes_on_asking():
    session = _connected()
    try:
        m = auto.AutoScan(session, library=devices.load([devices.BUILTIN_DIR]), listen=0.0, sdo_timeout=0.2).run()
        # only what it answered, by name and unit, grouped under the module
        assert [r["name"] for r in m.reads] == ["Node 08: Key voltage", "Node 08: Capacitor voltage",
                                                "Node 08: Controller temperature"]
        assert "Key voltage 40.7 V" in m.module("canopen", 0x08).values and "3 on request" in m.short()
        p = profiles.parse_profile(m.profile_doc("t"), "t")
        profiles.apply(p)
        model, s = live.LiveData(), sdo_stream.SdoStreamer(session, 125000)
        s.start(sdo_stream.wanted(model, canopen.READS))
        end = time.time() + 5
        while time.time() < end and len(model.order) < 3:
            model.sample(session)
            time.sleep(0.05)
        s.stop()
        got = {model.rows[k].sig.name: round(model.rows[k].value, 2) for k in model.order}
        assert got == {"Node 08: Key voltage": 40.71, "Node 08: Capacitor voltage": 38.59,
                       "Node 08: Controller temperature": 17}
        assert [sec.id for sec in live.sections(model, live.GROUP_SOURCE)] == [f"source:{node_src(0x08)}"]
        # a pick comes first, and most often while only the picks show; the others never stop
        key = next(k for k in model.order if "Capacitor" in model.rows[k].sig.name)
        model.select(key)
        every = {sig.read for sig in canopen.READS}
        cap_v = (0x08, *CAP_V)
        in_list = sdo_stream.wanted(model, canopen.READS)
        assert in_list[0] == cap_v and set(in_list) == every and len(in_list) == len(every)
        shown_alone = sdo_stream.wanted(model, canopen.READS, only_picked=True)
        assert set(shown_alone) == every and shown_alone.count(cap_v) == 4 * (len(shown_alone) // 5)
        # a recorded log gives the same values back, with their history
        log = Session(None)
        for fr in list(session.raw):
            log.feed(fr)
        again = live.LiveData()
        again.load_history(log)
        assert {again.rows[k].sig.name for k in again.order} == set(got)
    finally:
        session.stop()
        profiles.apply(None)
        devices.assign_all({})
    assert canopen.READS == []


def test_the_budget_is_a_small_share_of_the_bus():
    for bitrate in (125000, 250000, 500000, 1000000):
        rate = sdo_stream.allowed(bitrate, 0.4)
        assert 0 < rate * sdo_stream.READ_BITS <= sdo_stream.SHARE * bitrate + 1
    assert sdo_stream.allowed(125000, 0.65) == sdo_stream.allowed(125000, 0.4) / 4      # a busy bus: slower
    assert sdo_stream.allowed(125000, 0.85) == 0                                        # nearly full: not at all


def test_it_keeps_to_the_budget():
    session = _connected()
    sent = session.backend.sent
    try:
        s = sdo_stream.SdoStreamer(session, 125000)
        n = len(sent)
        s.start([(0x08, *KEY_V), (0x08, *TEMP)])
        time.sleep(2.0)
        s.stop()
        asked = len(sent) - n
    finally:
        session.stop()
    assert 10 <= asked <= 2 * sdo_stream.allowed(125000, 0) + 3


def test_the_machines_own_questions_go_first():
    m = sdo_stream.Manners()
    ask = lambda t: m.feed(CanFrame(0x608, sdo.upload_request(0x21DF, 0), extended=False, timestamp=t))     # noqa: E731
    answer = lambda t: m.feed(CanFrame(0x588, bytes(8), extended=False, timestamp=t))                       # noqa: E731
    ask(10.0)
    assert not m.clear_to_ask(0x08, 10.002) and m.clear_to_ask(0x14, 10.002)    # unanswered: wait, others are free
    answer(10.004)
    assert m.clear_to_ask(0x08, 10.01)
    assert m.clear_to_ask(0x08, 11.0)
    for t in (12.1, 14.2, 16.3):                    # every 2.1 s, like the R30XM3's display
        ask(t)
        answer(t + 0.004)
    assert abs(m.next_question(0x08) - 18.4) < 0.01
    assert m.clear_to_ask(0x08, 18.3) and not m.clear_to_ask(0x08, 18.38) and m.clear_to_ask(0x08, 18.5)
    # our own questions aren't the machine's
    m.feed(CanFrame(0x614, sdo.upload_request(0x2114, 0), extended=False, timestamp=20.0, tx=True))
    assert m.clear_to_ask(0x14, 20.001)


def test_a_refused_value_is_dropped_and_a_silent_node_left_alone():
    session = _connected()
    try:
        s = sdo_stream.SdoStreamer(session, 500000)
        s.start([(0x08, 0x2151, 0), (0x08, *KEY_V), (0x30, *KEY_V)])
        time.sleep(1.5)
        s.stop()
        asked = [(f.can_id, f.data[1] | f.data[2] << 8) for f in session.backend.sent]
    finally:
        session.stop()
    assert (0x08, 0x2151, 0) in s.refused and asked.count((0x608, 0x2151)) == 1
    assert asked.count((0x630, 0x2114)) == 1 and asked.count((0x608, 0x2114)) > 5


def test_a_machines_own_inputs_are_only_asked_for_on_that_machine():
    """The R30XM3's switches are objects of its traction controller, but not of every ACE0."""
    ace0 = devices.load([devices.BUILTIN_DIR]).get("zapi-ace0")
    alone = [info["name"] for _, info in ace0.measurements({"ACE0"})]
    picker = {info["name"]: where for where, info in ace0.measurements({"ACE0", "AE2P", "EPS", "EPSS", "CIOM", "DISP"})}
    assert "Key voltage" in alone and not any("switch" in n for n in alone)
    assert {"Lift switch?", "Lower switch?", "Brake switch?", "Gate switch?"} <= set(picker)
    assert picker["Lift switch?"] == (0x213F, 0) and len(picker) == len(alone) + 9
