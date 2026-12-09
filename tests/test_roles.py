"""Which controller is traction and which is hydraulics (core.roles). The speeds here are made up in
the shape of our captures (named in the module's docstring), which live outside this repo."""

from canopener.canopen import cob
from canopener.core import roles
from canopener.core.roles import HYDRAULIC, STEERING, TRACTION, Controller


def _trip(*moves, secs=60, period=0.05):
    """A motor's raw speed over time: at rest, with a ramp up and down for each (start, end, top)."""
    out = []
    for i in range(int(secs / period)):
        t, v = i * period, 0
        for a, b, top in moves:
            if a <= t < b:
                v = int(top * min(1.0, (t - a) / 2, (b - t) / 2))
        out.append((t, v))
    return out


DRIVE = ((5, 15, 9000), (30, 40, -7000))
LIFT = ((18, 26, -10000), (45, 55, 9000))


def _zapi(node, **kw):
    return Controller(node, zapi=True, motor=True, **kw)


def test_drive_motors_turn_together_and_a_pump_turns_alone():
    drive, other, pump = _trip(*DRIVE), _trip(*((a, b, v * .9) for a, b, v in DRIVE)), _trip(*LIFT)
    assert roles.compare(drive, other) == "together"
    assert roles.compare(drive, pump) == roles.compare(pump, drive) == "apart"
    assert roles.compare(drive, []) == "" and roles.compare(_trip(), _trip()) == ""          # nothing moved


def test_a_parked_truck_by_names_and_numbers():
    """The R30XM3: the ACE0 doesn't say what it drives."""
    got = roles.decide([_zapi(0x08, ids=(0x388, 0x488)), _zapi(0x14, role=HYDRAULIC, said="AE2P"),
                        Controller(0x18, zapi=True, role=STEERING, said="EPS"),
                        Controller(0x19, zapi=True, partner=0x18)])
    assert (got[0x08].role, got[0x08].sure) == (TRACTION, True)
    assert "388" in got[0x08].why and "module 2" in got[0x08].why
    assert got[0x14].text == "Hydraulics" and "AE2P" in got[0x14].why
    assert got[0x19].role == STEERING


def test_the_motor_decides_where_the_number_would_be_wrong():
    """The NR045's pump sits at node 10, which is half of a traction pair in Zapi's numbering."""
    known = _zapi(0x08, role=TRACTION, said="AET2", speed=_trip(*DRIVE))
    parked = roles.decide([_zapi(0x08, role=TRACTION, said="AET2"), _zapi(0x10)])[0x10]
    assert parked.text == "Hydraulics?"                 # only because the other one is traction: a guess
    moved = roles.decide([known, _zapi(0x10, speed=_trip(*LIFT))])[0x10]
    assert moved.text == "Hydraulics" and "stands still" in moved.why


def test_a_traction_pair_and_a_pump_with_no_names():
    got = roles.decide([_zapi(0x08, speed=_trip(*DRIVE)), _zapi(0x0C, speed=_trip(*DRIVE)), _zapi(0x10),
                        _zapi(0x14, speed=_trip(*LIFT))])
    assert [got[n].text for n in (0x08, 0x0C, 0x10, 0x14)] == ["Traction", "Traction", "Traction?", "Hydraulics"]


def test_nothing_to_go_on_stays_unknown():
    got = roles.decide([Controller(0x21, motor=True), Controller(0x22, motor=True)])
    assert all(r.role == "" and not r.sure for r in got.values())
    # clues evenly split: no answer rather than a coin toss
    r = roles.Role(clues=[roles.Clue(TRACTION, 2, "a"), roles.Clue(HYDRAULIC, 2, "b")])
    roles._settle(r)
    assert r.role == ""


def test_the_speed_is_found_in_either_layout_and_noise_isnt_one():
    trip = _trip(*DRIVE)
    streams = {0x388: [(t, b"\x81\x64" + v.to_bytes(2, "big", signed=True) + bytes(4)) for t, v in trip],
               0x190: [(t, v.to_bytes(2, "little", signed=True) + bytes(6)) for t, v in trip],
               0x394: [(t, bytes([1, i * 37 % 251, i * 91 % 256, i * 53 % 256]) + bytes(4))
                       for i, (t, _v) in enumerate(trip)]}
    assert roles.speed_of(streams, 0x08, cob.TPDO) == trip
    assert roles.speed_of(streams, 0x10, cob.TPDO) == trip
    assert roles.speed_of(streams, 0x14, cob.TPDO) == []
