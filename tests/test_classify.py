"""Module kinds (core.classify) and how Auto uses them: made-up frames, shaped like what our captures
showed (a 16-cell LiFePO4 pack: cells in mV four to a message, the pack voltage x0.1, temperatures
offset by 40), not copied from them."""

import struct

from canopener.can.frame import CanFrame
from canopener.canopen import objects, sdo
from canopener.core import auto, classify, devices
from canopener.core.session import Session
from canopener.sim.replay import ReplayMachine


def _bms_streams(n=10):
    cells = [3300 + i for i in range(16)]
    out = {0x111: [], 0x121: [], 0x122: [], 0x123: [], 0x124: [], 0x131: []}
    for k in range(n):
        out[0x111].append(struct.pack("<HhHH", sum(cells) // 100, -12, 0xFFFF, 0xFFFF))
        for j, i in enumerate((0x121, 0x122, 0x123, 0x124)):
            out[i].append(struct.pack("<4H", *[c + (k % 2) for c in cells[j * 4:j * 4 + 4]]))
        out[0x131].append(bytes([40 + 21] * 8))
    return out


def test_bms_cells_pack_and_temperatures_from_the_data_shape():
    kinds = classify.from_traffic(_bms_streams())
    assert set(kinds) == {0x111, 0x121, 0x122, 0x123, 0x124, 0x131}
    assert all(k.kind == "Battery (BMS)" and not k.sure for k in kinds.values())
    assert kinds[0x121].details["cells"] == [(0, "little"), (2, "little"), (4, "little"), (6, "little")]
    assert kinds[0x111].details["pack"][2] == 0.1 and "21-21 °C" in kinds[0x131].why
    sigs = classify.cell_signals(0x121, kinds[0x121])
    assert [s["name"] for s in sigs] == ["Cell 1 voltage?", "Cell 2 voltage?", "Cell 3 voltage?", "Cell 4 voltage?"]


def test_ordinary_traffic_is_not_called_a_battery():
    rpm = {0x181: [struct.pack("<HHHH", 1500 + 40 * k, 7, 3000, 12) for k in range(20)],
           0x281: [bytes([k, 0, 0, 0, 255, 255, 0, 1]) for k in range(20)]}
    assert classify.from_traffic(rpm) == {}


def test_kind_from_the_device_type_and_the_name():
    assert classify.from_identity(0x000001A2).text == "Battery (BMS)"          # CiA 418, sure
    assert classify.from_identity(0x00020191).kind == "I/O module"
    k = classify.from_identity(0, "", "W.Gessmann GmbH")
    assert k.kind == "Control handle" and not k.sure and k.text.endswith("?")
    assert classify.from_identity(0, "", "NA") is None


def _sdo_session(node, values, t):
    """The frames of a tool reading ``values`` from ``node`` (expedited answers)."""
    out = []
    for (index, sub), v in values.items():
        out.append(CanFrame(0x600 + node, sdo.upload_request(index, sub), extended=False, timestamp=t))
        for k, part in enumerate(sdo.upload_answer(index, sub, v)):         # (segments too, for long values)
            out.append(CanFrame(0x580 + node, part, extended=False, timestamp=t + 0.001 * (k + 1)))
        t += 0.05
    return out


def _run(frames, secs=3.0, **kw):
    rec = ReplayMachine(frames)
    backend = rec.backend()
    s = Session(backend)
    s.start()
    try:
        rec.feed_into(s, secs)
        return auto.AutoScan(s, listen=0.0, sdo_timeout=0.15, sweep=False, **kw).run(), backend
    finally:
        s.stop()


def test_auto_groups_the_battery_ids_and_guesses_their_values():
    frames, t = [], 1000.0
    for k in range(25):
        for i, f in _bms_streams(25).items():
            frames.append(CanFrame(i, f[k], extended=False, timestamp=t))
        t += 0.1
    m, backend = _run(frames)
    assert backend.sent == []                                  # no heartbeat: nothing asked
    bms = [x for x in m.modules if x.kind == "traffic"]
    assert len(bms) == 1 and bms[0].name == "Battery (BMS)?" and 0x121 in bms[0].ids
    names = [s["name"] for s in m.signals]
    assert "Cell 16 voltage?" in names and "Pack voltage?" in names
    assert m.value_counts()[1] == len(m.signals) and "guessed from the traffic" in m.summary()


def test_a_controller_that_answers_like_a_known_one_is_flagged_as_a_copy():
    """A node with no vendor ID and a made-up name, but answering at the F4-A's object numbers."""
    lib = devices.load([devices.BUILTIN_DIR])
    f4a = lib.get("curtis-f4a")
    probes = [k for k, v in f4a.objects.items() if v.get("unit") in ("rpm", "V") and k[1] >= 0][:2]
    answers = {(objects.DEVICE_NAME, 0): b"MC-3000", **{p: b"\x10\x00" for p in probes}}
    frames, t = [], 1000.0
    while t < 1003:
        frames.append(CanFrame(0x705, b"\x05", extended=False, timestamp=t))
        t += 0.1
    m, _ = _run(frames + _sdo_session(5, answers, 1003.5), library=lib)
    node = m.module("canopen", 5)
    assert node.device is f4a and node.name.endswith("?") and "copy" in node.matched_by
    devices.assign(5, None)


def test_a_bus_full_of_error_frames_is_said():
    frames = [CanFrame(0x705, b"\x05", extended=False, timestamp=1000 + i * 0.1) for i in range(30)]
    frames += [CanFrame(0, b"", extended=False, timestamp=1000 + i * 0.01, error="bus error") for i in range(200)]
    rec = ReplayMachine(frames)
    s = Session(rec.backend())
    for f in frames:
        s.feed(f)
    m = auto.AutoScan(s, listen=0.0, sweep=False).run()
    assert any("error frames" in g for g in m.gaps)


def test_j1939_telematics_and_add_on_boxes():
    assert classify.from_j1939(0x4A, "Communications unit, cellular").kind == "Telematics unit"
    k = classify.from_j1939(0xF0, "", "", {0xEF00, 0xFF12})
    assert k.kind.startswith("Add-on module") and not k.sure
    assert classify.from_j1939(0x00, "Engine #1", "", {0xF004, 0xFEEE}) is None


def test_ask_anyway_asks_only_the_implied_nodes_and_keeps_the_ones_that_answer():
    frames = [CanFrame(0x185, b"\x01\x02", extended=False, timestamp=1000 + i * 0.05) for i in range(60)]
    frames += [CanFrame(0x186, b"\x01", extended=False, timestamp=1000 + i * 0.05) for i in range(60)]
    answers = {(objects.DEVICE_NAME, 0): b"DRIVE-X"}
    m, backend = _run(frames + _sdo_session(5, answers, 1003.5), ask_anyway=True)
    asked = {f.can_id - 0x600 for f in backend.sent if 0x601 <= f.can_id <= 0x67F}
    assert asked == {5, 6}                                   # just the nodes the IDs point to
    assert [x.address for x in m.modules if x.kind == "canopen"] == [5]
    assert m.module("canopen", 5).device_name == "DRIVE-X" and not m.not_asked


def test_an_add_on_that_claims_an_address_is_still_an_add_on():
    k = classify.from_j1939(0xDC, "SA DC", "47", {0xEE00, 0xFFAA, 0xFFAB})
    assert k is not None and k.kind.startswith("Add-on module")
