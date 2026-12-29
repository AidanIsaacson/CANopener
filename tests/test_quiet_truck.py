"""A CANopen truck that sends no heartbeats (shaped like a Hyster-Yale rider read on 2026-12-29, the bytes made
up apart from its error codes and identities): Auto has to recognise it by its modules' own questions, a fault
code must never get lost, and "no codes" may only be said when a module said so."""

import time

import pytest

from canopener.can.frame import CanFrame
from canopener.canopen import CanopenSniffer, objects, sdo
from canopener.core import auto, autoconnect, capture_report, devices, profiles, roster, scan, suggest
from canopener.core.capture import Capture
from canopener.core.session import Session
from canopener.sim.replay import ReplayMachine

T0 = 1000.0
ALARM = bytes.fromhex("2C23810E00000000")               # 0x232C = 9004, as the truck shows it


def _f(can_id, data, t):
    return CanFrame(can_id, bytes(data), extended=False, timestamp=t)


def _talk(t):
    """The supervisor reading an object from another module on IDs of its own (6A3 asks, 683 answers)."""
    return [_f(0x6A3, bytes.fromhex("4095410C00000000"), t), _f(0x683, bytes.fromhex("4B95410C00000000"), t + .002)]


def _traffic(secs=3.0, talk=True, alarms=()):
    out = []
    for i in range(int(secs / 0.05)):
        t = T0 + i * 0.05
        out += [_f(0x181, [0, 0, 1, 0, 0x25, 0x0E, 0, 0], t), _f(0x201, [0] * 8, t + .004)]
        out += [_f(0x183, [i & 255] * 8, t + .005)] if i % 10 == 0 else []
        out += _talk(t + .01) if talk else []
    out += [_f(0x083, ALARM, T0 + a) for a in alarms]
    return sorted(out, key=lambda f: f.timestamp)


def _answers(node, values, t):
    out = []
    for (index, sub), v in values.items():
        out.append(_f(0x600 + node, sdo.upload_request(index, sub), t))
        out += [_f(0x580 + node, p, t + .001 * (k + 1)) for k, p in enumerate(sdo.upload_answer(index, sub, v))]
        t += .05
    return out


VSM = {(objects.DEVICE_TYPE, 0): (0x195).to_bytes(4, "little"), (objects.IDENTITY, 2): b"\x31\0\0\0",
       (objects.IDENTITY, 1): (0x504943).to_bytes(4, "little"), (objects.ERROR_HISTORY, 0): b"\x02",
       (objects.ERROR_HISTORY, 1): bytes.fromhex("2C23000C"), (objects.ERROR_HISTORY, 2): bytes.fromhex("10320001")}
ZAPI = {(objects.DEVICE_TYPE, 0): b"\x41", (objects.DEVICE_NAME, 0): b"  NA", (objects.HARDWARE_VERSION, 0): b"AE2M",
        (objects.IDENTITY, 1): b"Zapi", (objects.ERROR_HISTORY, 0): b"\x01",
        (objects.ERROR_HISTORY, 1): bytes.fromhex("26FF2608")}


@pytest.fixture
def on_canopen():
    profiles.apply(profiles.find("generic-canopen"))
    yield
    profiles.apply(None)
    devices.assign_all({})


def test_auto_knows_the_bus_by_its_modules_own_questions_and_asks_them(on_canopen):
    rec = ReplayMachine(_traffic() + _answers(3, VSM, 1003.5) + _answers(1, ZAPI, 1004.5))
    backend = rec.backend()
    lost = []                                           # the first question to node 01 gets no answer
    send = backend.send

    def lossy(frame):
        if frame.can_id == 0x601 and not lost:
            lost.append(frame)
            return None
        return send(frame)
    backend.send = lossy
    s = Session(backend)
    s.start()
    try:
        rec.feed_into(s, 3.0)
        assert autoconnect.identify(s).protocol == profiles.CANOPEN
        steps = []
        m = auto.AutoScan(s, listen=0.0, sdo_timeout=0.15, sweep=False, on_step=steps.append).run()
        assert any("this is a CANopen bus" in x.text and "6A3 asks, 683 answers" in x.text for x in steps)
        assert lost and {x.address for x in m.modules if x.answered} == {1, 3} and not m.not_asked
        vsm, drive = m.module("canopen", 3), m.module("canopen", 1)
        assert vsm.name == "Hyster-Yale supervisor (VSM)" and drive.name.startswith("Zapi ACE2") and drive.identified
        # and the codes read after it: the truck's own numbers, not the standard's words for them
        r = scan.run_preset(s, "full", sleep=lambda _t: None)
        rows = {(c.node, c.label): c for c in r.canopen}
        assert rows[3, "Hyster 9004"].times == 12 and (3, "Hyster 12816") in rows
        assert "device output side" not in rows[3, "Hyster 9004"].text
        assert rows[1, "Zapi 38"].text == "Contactor Open" and not r.unsure and set(r.canopen_answered) >= {1, 3}
    finally:
        s.stop()


def test_a_fault_from_a_module_nothing_has_confirmed_is_never_lost():
    s = CanopenSniffer()
    for f in _traffic(20.0, talk=False, alarms=(2.0, 9.0, 9.5)):        # no proof of CANopen, and plenty of traffic
        s.feed(f.can_id, f.data, f.timestamp)
    assert [(e.node, e.emcy.code) for e in s.emcy_log] == [(3, 0x232C)] * 3 and s.nodes[3].alarms_only
    assert [round(e.t - T0, 1) for e in s.emcy_log] == [2.0, 9.0, 9.5]
    s = CanopenSniffer()                                                # on a bus known to be CANopen: at once
    for f in _traffic(3.0, alarms=(2.0,)):
        s.feed(f.can_id, f.data, f.timestamp)
    assert s.proof and [e.emcy.code for e in s.emcy_log] == [0x232C]


def test_a_cars_message_on_an_emergency_id_is_no_fault():
    s = CanopenSniffer()
    for i in range(400):                                # a stalk switch, 20 times a second, that would pass for one
        s.feed(0x083, bytes([0, 0x23, 1, 0, 0, 0, 0, 0]), T0 + i * .05)
        s.feed(0x084, bytes([5, 0, 0, 0, 0, 0, 0, 0]), T0 + i * .05) if i % 100 == 0 else None     # no error code
    assert not s.emcy_log and not s.nodes and not s.proof


def test_no_codes_is_only_said_when_a_module_said_so(on_canopen):
    s = Session(ReplayMachine(_traffic(talk=False)).backend())
    s.start()
    try:
        r = scan.run_preset(s, "full", sleep=lambda _t: None)
        assert not r.code_count and "No module has been asked" in r.unsure
        from canopener.core import report
        assert any("isn't known" in x for x in report.code_table(r))
        s.feed(_f(0x703, [5], time.time()))              # a node, which then doesn't answer
        r = scan.run_preset(s, "full", sleep=lambda _t: None)
        assert r.canopen_silent == [3] and r.unsure == "No module answered when asked for its codes."
        r.canopen_answered = [3]
        assert not r.unsure
    finally:
        s.stop()


def test_a_code_read_before_the_module_stopped_answering_says_so(on_canopen):
    s = Session(ReplayMachine([]).backend())
    s.start()
    try:
        now = time.time()
        for f in _answers(1, ZAPI, now):
            s.feed(f)
        r = scan.run_preset(s, "full", sleep=lambda _t: None)
        assert r.canopen_silent == [1] and [c.earlier for c in r.canopen] == [True]
    finally:
        s.stop()


def test_the_logs_summary_lists_the_faults_the_modules_sent(on_canopen):
    frames = _traffic(20.0, alarms=(2.0, 9.0))
    a = capture_report._Analysis(Capture(), "metric")
    a.t0 = frames[0].timestamp
    for f in frames:
        a.feed(f)
    text = capture_report.summary_text(a)
    section = text.split("-- Fault codes seen in this capture --")[1].split("\n--")[0]
    assert "EMCY 232C" in section and "sent 2x" in section and "none" not in section


def test_modules_that_only_answer_dont_go_quiet_and_a_motor_controller_may_rest(on_canopen):
    lib = devices.library()
    devices.assign(1, lib.get("zapi-ace2-m"))
    s = Session(None)
    for f in _traffic(4.0) + _answers(0x62, ZAPI, T0 + 1) + _answers(1, ZAPI, T0 + 1) + _answers(3, VSM, T0 + 1):
        s.feed(f)
    for i in range(200):                                # 01 and 03 stop; the bus goes on
        s.feed(_f(0x201, [0] * 8, T0 + 4 + i * .05))
    by = {m.node: m for m in roster.check(s).modules}
    assert by[0x62].status == roster.ON                 # it only ever spoke when asked
    assert by[1].status == roster.RESTING and not by[1].problem and "main contactor" in by[1].text
    assert by[3].status == roster.QUIET and by[3].problem
    text = roster.check(s).summary()
    assert "Resting: Node 01" in text and "Went quiet: Node 03" in text


def test_a_simulators_values_are_never_offered_for_a_real_machine():
    sims = [p for p in profiles.available_profiles()[0] if p.id.startswith("sim-")]
    assert sims
    streams = {("11-bit", s.can_id, None): [bytes(8)] * 5 for p in sims for s in p.signals if s.can_id}
    assert suggest.suggest(streams, sims, None) == []


def test_a_maker_can_have_two_vendor_ids_and_a_module_its_own_code_numbers():
    lib = devices.load([devices.BUILTIN_DIR])
    assert lib.maker(0x6970615A) == lib.maker(0x4950415A) == "Zapi"
    assert lib.match(0x6970615A, None, "NA", "AEP2")[0].name == "Zapi ACE2"
    d = lib.get("hyster-yale-vsm")
    assert d.label(0x8103) == "Hyster 33027" and "33027" in d.fault_text(0x8103)
