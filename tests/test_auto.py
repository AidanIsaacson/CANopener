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
    # and what it found makes a profile that loads
    p = profiles.parse_profile(m.profile_doc("Auto test"), "auto-test", "auto-test.json")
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
    assert ids["Calibration ID"] == "SIMCAL EMR4 0100"                       # DM19
    assert engine.name.endswith("(DEUTZ)") and engine.identified and engine.notes


def test_a_j1939_profile_checked_on_a_calibration_id(sim_session):
    """A J1939 profile's "checked_on" can name a DM19 calibration ID, not only a software ID."""
    session, _sim = sim_session
    time.sleep(1.0)
    doc = {"name": "Checked engine", "protocol": "j1939", "checked_on": {"software": ["SIMCAL EMR4 0100"]}}
    profiles.apply(profiles.parse_profile(doc, "checked-cal", "checked-cal.json"))
    try:
        _, steps = _run(session)
        assert any(s.kind == auto.FOUND and "was checked on this software" in s.text for s in steps)
        profiles.apply(profiles.parse_profile({**doc, "checked_on": {"software": ["SIMCAL EMR4 0200"]}}, "c2"))
        m, steps = _run(session)
        warn = [s for s in steps if s.kind == auto.WARN and "checked on software SIMCAL EMR4 0200" in s.text]
        assert len(warn) == 1 and "SIMCAL EMR4 0100" in warn[0].text and m.cautions == [warn[0].text]
    finally:
        profiles.apply(None)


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


def _zapi_order_picker():
    """Frames as a Hyster R30XM3's nodes answered (2026-12-09, capture 20261209_112629 and the reads
    after it): no heartbeats, names and versions at sub 1 with sub 0 refused, and half the nodes
    refusing the vendor ID too."""
    def text(s):
        return s.encode("latin-1")
    vendor = (0x4950415A).to_bytes(4, "little")
    nodes = {0x08: ("NA  ", "ACE0", vendor), 0x14: ("NA  ", "AE2P", vendor), 0x18: ("ZAPI", "EPS ", None),
             0x19: ("ZAPI", "EPSS", None), 0x20: ("  NA", "CIOM", None), 0x07: ("  NA", "CIOS", None),
             0x40: ("NA  ", "DISP", vendor)}
    out, t = [], 1000.0
    for node, (name, hw, ven) in nodes.items():
        values = {(objects.DEVICE_NAME, 1): text(name), (objects.HARDWARE_VERSION, 1): text(hw)}
        if ven:
            values[(objects.IDENTITY, 1)] = ven
        if node == 0x08:
            values.update({(objects.ERROR_HISTORY, 0): b"\x03", (objects.ERROR_HISTORY, 1): b"\x1f\x00\x1f\x00",
                           (objects.ERROR_HISTORY, 2): bytes(4), (objects.ERROR_HISTORY, 3): bytes(4)})
        if node == 0x40:
            values.update({(objects.ERROR_HISTORY, 0): b"\x01", (objects.ERROR_HISTORY, 1): b"\x3c\x00\x1e\x22"})
        out += _sdo_session(node, values, t)
        t += 0.5
        for index in (objects.DEVICE_NAME, objects.HARDWARE_VERSION):
            out.append(CanFrame(0x580 + node, sdo.abort_answer(index, 0, 0x06090011), extended=False, timestamp=t))
            t += 0.01
    return ReplayMachine(out)


def test_zapi_controllers_say_which_they_are_at_sub_index_1():
    rec = _zapi_order_picker()
    session = Session(rec.backend())
    session.start()
    try:
        # the truck's own display polling node 08 is all that shows this bus is CANopen
        session.feed(CanFrame(0x588, sdo.upload_answer(0x21DF, 0, bytes(4))[0], extended=False, timestamp=time.time()))
        m, steps = _run(session, library=devices.load([devices.BUILTIN_DIR]), sdo_timeout=0.3)
    finally:
        session.stop()
        devices.assign_all({})
    got = {x.address: x.device.id if x.device else None for x in m.modules if x.kind == "canopen"}
    assert got == {0x07: "zapi-cio-second", 0x08: "zapi-ace0", 0x14: "zapi-ace2-pump", 0x18: "zapi-eps",
                   0x19: "zapi-eps-second", 0x20: "zapi-cio-first", 0x40: "zapi-display"}
    assert m.module("canopen", 0x08).matched_by == "hardware version 'ACE0'"
    # an answered read isn't a heartbeat, and empty history slots aren't errors
    assert "no heartbeat" in m.module("canopen", 0x08).how
    assert not any("confirmed by their heartbeat" in s.text for s in steps)
    assert [h.split(";")[0] for h in m.module("canopen", 0x08).history] == ["Zapi 31: Vmn High"]
    # the display's list holds the truck maker's numbers: never read as Zapi's (60 = Capacitor Charge)
    shown = m.module("canopen", 0x40).history
    assert shown == ["Fault 60 in the machine maker's own list, from 30 (34x)"]
    assert m.module("canopen", 0x08).name == "Traction? · Zapi ACE0"     # its messages weren't replayed here
    assert m.module("canopen", 0x14).name == "Hydraulics · Zapi ACE2"
    assert any("Hydraulics · Zapi ACE2" in x for x in m.overview())
    assert m.complete                           # both halves of the CAN I/O module and the steering are there


def test_a_module_with_half_its_processors_missing_is_said():
    """As on the R30XM3 at 11:52 that day: the CAN I/O module's second processor (07) off the bus."""
    rec = _zapi_order_picker()
    del rec.answers[0x07]
    session = Session(rec.backend())
    session.start()
    try:
        session.feed(CanFrame(0x588, sdo.upload_answer(0x21DF, 0, bytes(4))[0], extended=False, timestamp=time.time()))
        m, steps = _run(session, library=devices.load([devices.BUILTIN_DIR]), sdo_timeout=0.3)
    finally:
        session.stop()
        devices.assign_all({})
    assert [g for g in m.gaps] == ["node 20: its other processor (CIOS) isn't answering"]
    assert any(s.kind == auto.WARN and "CIOS" in s.text for s in steps)


def test_hardware_version_needs_the_maker_or_one_of_its_anonymous_names():
    lib = devices.load([devices.BUILTIN_DIR])
    assert lib.match(None, None, "NA", "AE3M")[0].id == "zapi-ace3"          # a Yale NR045's pump: no vendor ID
    assert lib.match(None, None, "", "DISP")[0] is None                      # could be anybody's
    assert lib.match(None, None, "Somebody's", "EPS")[0] is None
    assert lib.match(0x4349, None, "NA", "EPS")[0] is None                   # a Curtis isn't a Zapi
    assert lib.match(0x4950415A, None, "NA", "XYZ")[0].id == "zapi-2uc"      # unknown model: the family
    assert lib.get("zapi-ace0").fault_text(0x3130) == "Capacitor Charge"     # "like": the family's alarms


def test_each_controllers_own_alarms_by_its_makers_number_and_the_machines_log_apart():
    """The R30XM3's histories (2026-12-09): the ACE2 and ACE0 keep Zapi's number and a count, the display
    keeps the truck's log in the truck maker's numbers."""
    from canopener.core import canopen as core_canopen
    lib = devices.load([devices.BUILTIN_DIR])
    session = Session(None)
    now = time.time()

    def history(node, *entries):
        values = {(objects.ERROR_HISTORY, 0): bytes([len(entries)])}
        values |= {(objects.ERROR_HISTORY, i + 1): bytes.fromhex(e) for i, e in enumerate(entries)}
        for f in _sdo_session(node, values, now):
            session.feed(f)
    history(0x08, "1f001f00", "c500c500", "1f001f00", "ea00ea00")
    history(0x14, "00000000", "a331db5b", "a231f801", "a331db01", "a231f802")
    history(0x19, "f700f706", "cf00cf02", "d000d001")
    history(0x40, "3c001e23")
    session.feed(CanFrame(0x088, bytes.fromhex("3c0001ff451c0a00"), extended=False, timestamp=now))
    devices.assign(0x08, lib.get("zapi-ace0"))
    devices.assign(0x14, lib.get("zapi-ace2-pump"))
    devices.assign(0x19, lib.get("zapi-eps-acw"))
    devices.assign(0x40, lib.get("zapi-display"))
    try:
        rows = [(c.status, c.node, c.label, c.text, c.how_often) for c in core_canopen.codes(session)]
        active = core_canopen.codes(session)[0]
        own = active.own_log, active.maker_bytes
    finally:
        devices.assign_all({})
    machine = "Fault 60 in the machine maker's own list"
    assert rows == [
        ("Active", 0x08, "Fault 60", machine, ""),              # never Zapi's 60, Capacitor Charge
        ("Stored", 0x08, "Zapi 31", "Vmn High", "in 2 entries"),
        ("Stored", 0x08, "Zapi 197", "Wrong Slave Ver.", ""),
        ("Stored", 0x08, "Zapi 234", "Drv. Shor. Ev", ""),
        ("Stored", 0x14, "Zapi 219", "Zapi alarm 219 (not in the list for this controller)", "92x in 2 entries"),
        ("Stored", 0x14, "Zapi 248", "No Can Msg.", "3x in 2 entries"),
        ("Stored", 0x19, "Zapi 247", "Can Bus KO", "6x"),
        ("Stored", 0x19, "Zapi 207", "SP Mismatch", "2x"),      # on an ACE controller 207 is Init Vmn Low
        ("Stored", 0x19, "Zapi 208", "Output Mismatch", "1x"),
        ("Stored", 0x40, "Fault 60", machine, "35x from 30")]
    assert own[0] == "Zapi 31 Vmn High" and own[1]


def test_a_new_auto_run_may_replace_an_old_one_until_its_values_are_named(tmp_path, monkeypatch):
    from canopener.core import observed
    monkeypatch.setattr(profiles, "user_dir", lambda: str(tmp_path))
    doc = {"name": "Auto: t", "protocol": "canopen", "auto": {"modules": []},
           "signals": [{"name": "Node 20: 21FB:00", "id": "0x1A0", "start": 0, "length": 2}]}
    path = observed.save_profile(doc)
    p = profiles.parse_profile(json.load(open(path)), "observed-auto-t", path)
    assert p.by_auto and p.replaceable
    assert "auto" not in observed.in_use_target(p).base             # named on: yours from now on
    assert not profiles.parse_profile({k: v for k, v in doc.items() if k != "auto"}, "t").replaceable


def test_a_profile_checked_on_other_software_is_flagged(canopen_bus):
    """A profile's "checked_on" software against what the nodes report (0x100A): matched, other
    software (a warning step, the profile still used), or not read."""
    doc = {"name": "Checked truck", "protocol": "canopen", "checked_on": {"software": ["sim 2.1.0"]}}
    p = profiles.parse_profile(doc, "checked", "checked.json")
    assert p.software == ("sim 2.1.0",)
    assert profiles.software_check(None, ["x"]) is None
    assert profiles.software_check(profiles.parse_profile({"name": "x"}), ["x"]) is None
    assert profiles.software_check(p, ["SIM  2.1.0 (build 7)"])[0] == "ok"       # case, spacing, inside a text
    how, text = profiles.software_check(p, ["SIM 2.0.7", "SIM 2.0.7"])
    assert how == "other" and "this machine reports SIM 2.0.7:" in text
    assert profiles.software_check(p, [])[0] == "unknown"
    base = profiles.parse_profile({"name": "base", "checked_on": {"software": ["1.0"]}}, "base")
    assert profiles.merged(base, profiles.parse_profile({"name": "own"}, "own")).software == ("1.0",)
    profiles.apply(p)
    try:
        _, steps = _run(canopen_bus.session)
        hit = [s for s in steps if "was checked on this software" in s.text]
        assert len(hit) == 1 and hit[0].kind == auto.FOUND        # the traction controller runs SIM 2.1.0
        profiles.apply(profiles.parse_profile({**doc, "checked_on": {"software": ["9.9"]}}, "checked9"))
        _, steps = _run(canopen_bus.session)
        warn = [s for s in steps if "was checked on software 9.9" in s.text]
        assert len(warn) == 1 and warn[0].kind == auto.WARN and "SIM 2.1.0" in warn[0].text
        m, _ = _run(canopen_bus.session)
        assert m.cautions == [warn[0].text] and "profile checked on other software" in m.short()
        assert f"!! {warn[0].text}" in m.report_lines()[:5]
    finally:
        profiles.apply(None)


def test_a_node_that_is_not_operational_or_restarted_is_a_caution(canopen_bus):
    """From heartbeats alone: a pre-operational node, or one whose boot-up came twice, is a WARN step
    and a caution (the Auto card turns amber), and nothing is sent to it for that."""
    s = canopen_bus.session
    with s.lock:
        info = s.canopen.nodes[simco.PUMP]
        info.boots = 2
    m, steps = _run(s)
    warn = [x for x in steps if x.kind == auto.WARN and "restarted 1x while listening" in x.text]
    assert len(warn) == 1 and warn[0].text.startswith("Node ")
    assert m.cautions == [warn[0].text] and "1 node to look at (Details)" in m.short()
    assert "profile checked on other software" not in m.short()


def test_the_jobs_auto_found_go_with_a_log():
    """Machine.roles_meta: each CANopen controller with a job, as a capture's meta["roles"]."""
    from canopener.core import canopen, roles
    m = auto.Machine()
    m.modules = [auto.Module("canopen", 5, role=roles.Role(roles.TRACTION, True)),
                 auto.Module("canopen", 6, role=roles.Role(roles.HYDRAULIC, False)),
                 auto.Module("canopen", 7), auto.Module("j1939", 0x27)]
    got = m.roles_meta()
    assert [(r["src"], r["role"], r["sure"]) for r in got] == [(canopen.node_src(5), "traction", True),
                                                               (canopen.node_src(6), "hydraulic", False)]
