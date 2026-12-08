"""Auto (core.auto): it works out a machine by itself, says every step, and only reads.

Against the simulators (the CANopen one describes its PDOs, made up and marked so in sim/canopen.py)
and a recorded-machine stand-in (sim.replay) built from frames written here, not a real capture.
Real captures are checked with scripts/auto_replay.py (they live outside this public repo).
"""

import json
import time

import pytest

from canopener.can.frame import CanFrame
from canopener.canopen import objects, sdo
from canopener.core import auto, connection, devices, profiles
from canopener.core.session import Session
from canopener.sim import canopen as simco
from canopener.sim.replay import ReplayMachine


@pytest.fixture
def canopen_bus():
    conn = connection.open_connection(connection.CANOPEN_SIM)
    time.sleep(1.6)             # every node's heartbeat at least once
    yield conn
    conn.close()


def _run(session, **kw):
    steps = []
    kw.setdefault("listen", 0.0)
    m = auto.AutoScan(session, on_step=steps.append, **kw).run()
    return m, steps


def test_canopen_sim_identity_pdo_maps_and_who_sends_what(canopen_bus):
    m, steps = _run(canopen_bus.session)
    assert m.protocol == profiles.CANOPEN and m.complete
    nodes = {x.address: x for x in m.modules if x.kind == "canopen"}
    assert set(nodes) == {simco.TRACTION, simco.PUMP, simco.BATTERY}
    trac = nodes[simco.TRACTION]
    assert trac.answered and trac.device_name == "SIM TRACTION CONTROLLER"
    # its transmit PDOs, exactly as the simulator describes them
    assert [len(p.mapped) for p in trac.tpdos] == [len(x) for x in simco.PDO_MAPS[simco.TRACTION]]
    assert trac.tpdos[0].mapped[0] == trac.tpdos[0].mapped[0].from_value((0x2001 << 16) | (1 << 8) | 16)
    # the pump's receive PDO: it consumes the traction controller's TPDO2
    pump = nodes[simco.PUMP]
    tpdo2 = simco.cob.TPDO[1] + simco.TRACTION
    assert [p.can_id for p in pump.rpdos] == [tpdo2]
    assert m.ids[tpdo2].sender == trac.key and m.ids[tpdo2].sure and m.ids[tpdo2].receivers == [pump.key]
    # values laid out by the maps: no padding, nothing past 64 bits
    assert m.signals and all(s["id"].startswith("0x") for s in m.signals)
    assert not any("0001:" in s["name"] for s in m.signals)
    # every step was said, the last one being the summary
    assert steps[-1].kind == auto.DONE and steps[-1].text == m.summary()
    assert any("asking what it is" in s.text for s in steps)


def test_profile_doc_parses_and_decodes(canopen_bus):
    m, _ = _run(canopen_bus.session)
    doc = m.profile_doc("Auto test")
    p = profiles.parse_profile(doc, "auto-test", "auto-test.json")
    assert p.protocol == profiles.CANOPEN and len(p.signals) == len(m.signals)


def test_listen_only_sends_nothing_and_says_what_it_couldnt_ask():
    conn = connection.open_connection(connection.CANOPEN_SIM, listen_only=True)
    try:
        time.sleep(1.6)
        before = conn.session.tx_count
        m, steps = _run(conn.session)
        assert conn.session.tx_count == before
        assert not m.complete and any("listen-only" in g for g in m.gaps)
        assert {x.address for x in m.modules} == {simco.TRACTION, simco.PUMP, simco.BATTERY}
        assert any(s.kind == auto.WARN and "Listen-only" in s.text for s in steps)
    finally:
        conn.close()


def test_j1939_sim_lists_modules_and_asks_the_standard_ids(sim_session):
    session, _sim = sim_session
    time.sleep(1.0)
    m, _ = _run(session)
    assert m.protocol == profiles.J1939
    engine = m.module("j1939", 0x00)
    assert engine is not None and not any(x.kind == "canopen" for x in m.modules)
    ids = dict(engine.identity)
    assert ids["Make"] == "DEUTZ" and ids["Model"] and "Software" in ids     # component ID + software ID
    assert engine.name.endswith("(DEUTZ)") and engine.identified and engine.notes


def _frames(t0=1000.0, secs=3.0):
    """A made-up machine: node 05 sends heartbeats and a TPDO1; ID 1F1 belongs to nobody we know."""
    out, t = [], t0
    while t < t0 + secs:
        out.append(CanFrame(0x705, b"\x05", extended=False, timestamp=t))
        out.append(CanFrame(0x185, b"\x01\x02\x03\x04", extended=False, timestamp=t + 0.01))
        out.append(CanFrame(0x1F1, b"\x00" * 8, extended=False, timestamp=t + 0.02))
        t += 0.1
    return out


def _sdo_session(node, values, t):
    """The frames of a tool reading ``values`` from ``node`` (expedited answers only)."""
    out = []
    for (index, sub), v in values.items():
        out.append(CanFrame(0x600 + node, sdo.upload_request(index, sub), extended=False, timestamp=t))
        out.append(CanFrame(0x580 + node, sdo.upload_answer(index, sub, v)[0], extended=False, timestamp=t + 0.001))
        t += 0.01
    return out


def test_replayed_machine_answers_what_it_answered_and_the_library_names_it(tmp_path):
    lib_dir = tmp_path / "devices"
    lib_dir.mkdir()
    (lib_dir / "test.json").write_text(json.dumps({
        "vendor": "0x00001234", "maker": "Made-up Co", "source": "this test",
        "devices": [{"id": "x", "name": "Made-up drive", "match": {"product": ["0x42"]},
                     "objects": {"0x2001:1": {"name": "Speed", "unit": "rpm"}}}]}))
    answers = {(objects.IDENTITY, 1): (0x1234).to_bytes(4, "little"),
               (objects.IDENTITY, 2): (0x42).to_bytes(4, "little"),
               (0x1800, 1): (0x185).to_bytes(4, "little"), (0x1A00, 0): b"\x01",
               (0x1A00, 1): ((0x2001 << 16) | (1 << 8) | 16).to_bytes(4, "little")}
    rec = ReplayMachine(_frames() + _sdo_session(5, answers, 1003.5))
    backend = rec.backend()
    session = Session(backend)
    session.start()
    try:
        rec.feed_into(session, 3.0)
        m, _ = _run(session, library=devices.load([str(lib_dir)]), sdo_timeout=0.15, sweep=False)
    finally:
        session.stop()
    node = m.module("canopen", 5)
    assert node.device is not None and node.name == "Made-up drive" and node.matched_by.startswith("product")
    assert [p.can_id for p in node.tpdos] == [0x185]
    assert m.signals[0]["name"] == "Node 05: Speed" and m.signals[0]["unit"] == "rpm"
    assert m.ids[0x185].sure and m.ids[0x1F1].sure is False         # nobody's map has 1F1: a guess
    assert "Made-up drive" in "\n".join(m.report_lines())


def test_plain_11bit_traffic_is_never_asked_anything():
    """No heartbeat: the IDs may only look like CANopen. Auto listens, says why it didn't ask."""
    frames = [CanFrame(0x185, b"\x01", extended=False, timestamp=1000 + i * 0.05) for i in range(60)]
    rec = ReplayMachine(frames)
    backend = rec.backend()
    session = Session(backend)
    session.start()
    try:
        rec.feed_into(session, 3.0)
        m, steps = _run(session)
    finally:
        session.stop()
    assert backend.sent == []
    assert any(s.kind == auto.GUESS and "no heartbeat" in s.text for s in steps)
    assert not m.complete


def test_stop_keeps_what_was_found(canopen_bus):
    scan = auto.AutoScan(canopen_bus.session, listen=0.0)
    scan.on_step = lambda st: scan.stop() if "asking what it is" in st.text else None
    m = scan.run()
    assert m.stopped and not m.complete and m.modules


def test_builtin_device_library_loads_and_knows_curtis():
    lib = devices.load([devices.BUILTIN_DIR])
    assert not lib.problems
    assert lib.maker(0x4349) == "Curtis Instruments"
    assert lib.match(0x4349, 0x0005F4D2)[0].id == "curtis-f4a"
    assert lib.match(0x4349, 0, "1220E-2401")[0].id == "curtis-1220e"
    assert all(d.source for d in lib.devices)            # every entry cites where it came from


def test_handheld_auto_button_runs_auto_after_connecting():
    from canopener.core.settings import Settings
    from canopener.device.context import DeviceContext
    ctx = DeviceContext(Settings(), start_meters=False)
    try:
        ctx.apply_profile("generic-canopen")
        ctx._auto_pending = True                # what the Auto button sets before connecting
        ctx.connect(connection.CANOPEN_SIM)
        assert ctx.wait_idle() and ctx.live
        end = time.time() + 60          # (a few seconds normally)
        while time.time() < end and ctx.auto_result is None:
            ctx.tick()
            time.sleep(0.05)
        m = ctx.auto_result
        assert m is not None and len([x for x in m.modules if x.kind == "canopen"]) == 3
        assert ctx.auto_lines and ctx.auto_report and open(ctx.auto_report).read().startswith("CANopener Auto")
        assert ctx.profile_name().startswith("Auto:")             # the nodes' own PDO layout is in use
    finally:
        ctx.shutdown()


def test_library_decodes_curtis_and_zapi_codes():
    """From the manuals: Curtis F-series codes are the flash pattern as hex digits (0xFFA9 = flash
    10-9), the 1232E-38E chart's decimal codes, Zapi's CANopen column (standard codes, else
    0xFF00 + Zapi's own alarm number)."""
    lib = devices.load([devices.BUILTIN_DIR])
    f4a = lib.get("curtis-f4a")
    assert f4a.fault_text(0xFFA9) == "Coil supply fault" and f4a.fault(0xFFA9)["flash"] == "10-9"
    assert f4a.fault_text(0xFF12) == "Controller overcurrent"
    assert "turn the key off and on" in f4a.fault_detail(0xFF12)
    assert f4a.object(0x352F, 0)["name"] == "Motor RPM"
    os30 = lib.match(0x4349, None, "1236E-6321")[0]
    assert os30.id == "curtis-123xe" and os30.fault_text(0xFF12) == "Controller overcurrent"
    zapi = lib.match(0x4950415A, 0, "")[0]                    # Zapi nodes answer "NA": the vendor decides
    assert zapi.id == "zapi-2uc" and zapi.fault_text(0x6010) == "Watchdog"
    assert zapi.fault_text(0xFFEF) == "Controller mismatch"
    assert all(d.source for d in lib.devices)


def test_codes_screen_text_follows_the_device_assigned_to_the_node():
    from canopener import canopen as co
    from canopener.core.canopen import CanopenCode
    lib = devices.load([devices.BUILTIN_DIR])
    code = CanopenCode("Stored", 0x26, 0xFFA9)
    assert code.text == co.emcy.describe(0xFFA9)                 # unknown device: the CiA 301 class
    devices.assign(0x26, lib.get("curtis-f4a"))
    try:
        assert code.text == "Coil supply fault"
    finally:
        devices.assign(0x26, None)
    # a profile's "devices" does the same, and replaces what was there
    doc = {"name": "t", "protocol": "canopen", "devices": {"0x26": "curtis-f4a"}}
    profiles.apply(profiles.parse_profile(doc, "t"))
    try:
        assert code.text == "Coil supply fault"
    finally:
        profiles.apply(None)
    assert code.text == co.emcy.describe(0xFFA9)


def test_charset_hex_digits_reads_segment_display_bytes():
    from canopener.j1939 import signals
    assert signals.decode_text(b"\x00\x07\x06", 0, 3, signals.HEX_DIGITS) == "076"
    assert signals.decode_text(b"km\x00\x00\x00\x09", 0, 6, signals.HEX_DIGITS) == "km0009"
    assert signals.decode_text(b"\x0b\x0d", 0, 2, signals.HEX_DIGITS) == "bd"      # lower case, as on the display
    assert signals.decode_text(b"\x00\x07\x06", 0, 3) == ".."                    # plain ASCII: unreadable
    with pytest.raises(profiles.ProfileError):
        profiles.parse_profile({"name": "x", "signals": [{"name": "n", "id": "0x100", "start": 0, "length": 2,
                                                          "charset": "hex-digits"}]}, "x")


def test_a_known_display_is_decoded_from_its_manual_layout():
    """A made-up machine with a node that answers like a Curtis 3140 (vendor 0x4349, name '3140'): what
    it's sent on 273 (its PDO1_RX: command word, three characters, backlight) is decoded from the library."""
    frames, t = [], 1000.0
    while t < 1003:
        frames.append(CanFrame(0x773, b"\x05", extended=False, timestamp=t))
        frames.append(CanFrame(0x273, bytes([0x00, 0x41, 0x00, 0x07, 0x06, 100, 0, 0]), extended=False,
                               timestamp=t + 0.01))
        t += 0.1
    answers = {(objects.IDENTITY, 1): (0x4349).to_bytes(4, "little"), (objects.DEVICE_NAME, 0): b"3140"}
    rec = ReplayMachine(frames + _sdo_session(0x73, answers, 1003.5))
    session = Session(rec.backend())
    session.start()
    try:
        rec.feed_into(session, 3.0)
        m, _ = _run(session, library=devices.load([devices.BUILTIN_DIR]), sdo_timeout=0.15, sweep=False)
    finally:
        session.stop()
    assert m.module("canopen", 0x73).device.id == "curtis-3140"
    assert m.ids[0x273].sure and m.ids[0x273].receivers == ["Node 73"]
    p = profiles.parse_profile(m.profile_doc("t"), "t")
    data = bytes([0x00, 0x41, 0x00, 0x07, 0x06, 100, 0, 0])
    got = {s.name.split(": ", 1)[1]: s.decode(data) for s in p.signals if s.can_id == 0x273}
    assert got["Display big characters"] == "076" and got["Display backlight"] == 100
    point = next(s for s in p.signals if s.name.endswith("decimal point"))
    assert dict(point.enum)[got["Display decimal point"]] == "On"
