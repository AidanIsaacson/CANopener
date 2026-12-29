"""core.places (where a value sits, where numbers start and end) and core.follow (what moves on cue)."""

import math
import random

import pytest

from canopener.can.frame import CanFrame
from canopener.core import changes, fieldwatch, follow, observed, places, profiles


@pytest.mark.parametrize("where, words, value", [
    ("b1", "byte 2", 0x34), ("w0be", "bytes 1-2 (high byte first)", 0x1234), ("w0le", "bytes 1-2", 0x3412),
    ("b1.2", "byte 2 bit 3", 1), ("b1.4:2", "byte 2 bits 5-6", 3), ("b0.4:8", "bytes 1-2, 8 bits from bit 5", 0x41),
    ("m0.4:13", "bytes 1-2, 13 bits from bit 5 (high byte first)", 0x1234),
    ("m0.1:6", "bytes 1-2, 6 bits from bit 2 (high byte first)", 0b100011)])
def test_places_read_and_say_where(where, words, value):
    data = bytes([0x12, 0x34, 0x56])
    p = places.parse(where)
    assert places.extract(where, data) == value and places.place_words(where) == words
    assert places.where_of(p) == where and len(p.covers) == p.bits
    # a profile signal at the same place reads the same
    sig = profiles.parse_signal({"name": "x", "id": "0x204", "na_check": False, **places.profile_keys(where)})
    assert sig.decode(data) == value and changes.signal_place(sig).covers == p.covers
    assert places.extract(where, b"") is None


def test_places_that_arent():
    for bad in ("", "b", "w2", "m3", "m3.4", "b1.8", "nonsense"):
        assert places.parse(bad) is None
    with pytest.raises(ValueError):
        places.profile_keys("nonsense")


def _payloads(n=1500, seed=2):
    """What a car sends: 13 bits of engine speed from byte 0 bit 4 (flags above it), a 7-bit reading beside a
    flag, 11 bits from byte 3 bit 2, two slow bytes side by side, and a rolling counter."""
    rng, out = random.Random(seed), []
    for i in range(n):
        rpm = int(1500 + 900 * math.sin(i / 40) + rng.randrange(-6, 7))
        soot = int(50 + 40 * math.sin(i / 90))
        torque = int(900 + 700 * math.sin(i / 25) + rng.randrange(-4, 5))
        flags = (5 << 13) if i // 300 % 2 else (1 << 13)
        out.append((flags | rpm).to_bytes(2, "big") + bytes([soot << 1 | (i // 200 % 2), 0x40 | torque >> 8,
                                                             torque & 255, int(90 + 8 * math.sin(i / 70)),
                                                             int(80 + 9 * math.cos(i / 55)), i % 16]))
    return out


def test_numbers_are_found_where_they_start_and_end():
    # (the 11 bits have three more above them that were always 0: room to grow into)
    assert {"b2.1:7", "m0.4:13", "m3.5:14"} <= set(places.numbers(_payloads()))
    assert places.numbers([]) == [] and places.numbers([bytes(8)] * 50) == []


def test_the_live_view_shows_them_as_numbers_and_what_is_beside_them_as_flags():
    profiles.apply(None)
    fw = fieldwatch.FieldWatch(clock=lambda: 1016.0)
    for i, d in enumerate(_payloads()):
        fw.feed(CanFrame(0x204, d, False, 1000 + i * 0.01))
    fw.refresh()
    kinds = {f.where: f.kind for f in fw.fields()}
    assert kinds["m0.4:13"] == kinds["b2.1:7"] == kinds["m3.5:14"] == changes.VALUE
    assert kinds["b2.0"] == kinds["b0.7"] == changes.SWITCH and "w0be" not in kinds and "b0" not in kinds
    assert fw.plausible("ID 204 m0.4:13") and fw.plausible("ID 204 b0.7") and not fw.plausible("ID 204 b1.3")
    assert fw.value("ID 204 m0.4:13") == int.from_bytes(_payloads()[-1][:2], "big") & 0x1FFF
    assert fw.last_change("ID 204 b0.7") < fw.last_change("ID 204 m0.4:13") and fw.ever_moved("ID 204 b0.7") == 4
    # named, it goes into a profile and reads there; then the live view knows it by that name
    st, f = fw.stream_field("ID 204 m0.4:13")
    entry = observed.signal_entry(observed.Candidate(st, f, 1.0), "Engine speed", "rpm")
    assert (entry["start"], entry["bit"], entry["bits"], entry["order"]) == (0, 4, 13, "big")
    profiles.apply(profiles.parse_profile(observed.build_profile("Car", [entry], profiles.OBD2)))
    try:
        fw.refresh()
        assert fw.info("ID 204 m0.4:13").known == "Engine speed" and fw.info("ID 204 m0.4:13").scale[2] == "rpm"
        assert not fw.info("ID 204 b0.7").known
    finally:
        profiles.apply(None)


def test_an_id_means_what_canopen_says_only_on_a_bus_that_may_be_canopen():
    profiles.apply(None)
    assert changes.is_housekeeping("11-bit", 0x083, None) and changes.is_housekeeping("11-bit", 0x583, None)
    assert not changes.is_housekeeping("11-bit", 0x083, None, rate=10.0)     # an emergency isn't sent all the time
    profiles.apply(profiles.find(profiles.GENERIC[profiles.OBD2]))
    try:
        assert not changes.is_housekeeping("11-bit", 0x083, None) and not changes.is_housekeeping("11-bit", 0x583, None)
        assert changes.is_housekeeping("11-bit", 0x7E8, None)                # a car's own questions and answers
    finally:
        profiles.apply(None)


def _cues(*spans):
    return [follow.Cue(a, b, on, 0.5) for a, b, on in spans]


def test_judge_wants_it_to_go_back_and_do_it_again():
    key, once, stays = ("11-bit", 0x100, None), ("11-bit", 0x101, None), ("11-bit", 0x102, None)
    cues = _cues((0, 3, False), (3, 6, True), (6, 9, False), (9, 12, True), (12, 15, False))
    held = lambda t: 3.3 < t < 6.4 or 9.2 < t < 12.4  # noqa: E731
    t = [i / 20 for i in range(300)]
    streams = {key: [(x, bytes([2 if held(x) else 1])) for x in t],                  # 1 -> 2: two bits, one switch
               once: [(x, bytes([4 if 3.3 < x < 6.4 else 0])) for x in t],            # only the first time
               stays: [(x, bytes([8 if x > 3.3 else 0])) for x in t]}                 # didn't go back
    got = follow.judge(streams, cues)
    assert [(f.stream, f.where, f.rest, f.held, f.rounds) for f in got] == [(key, "b0.0:2", 1, 2, 2)]
    assert got[0].lag == pytest.approx(0.3, abs=0.11)
    assert {f.stream for f in follow.judge(streams, cues[:3])} == {key, once}
    # a message sent only when it changes keeps its last value
    rare = {key: [(-1.0, b"\0"), (3.4, b"\1"), (6.4, b"\0"), (9.3, b"\1"), (12.3, b"\0")]}
    assert [f.where for f in follow.judge(rare, cues)] == ["b0.0"]
    assert follow.judge(streams, cues[:1]) == [] and follow.judge({key: []}, cues) == []


def test_judge_takes_a_pedal_as_a_number_and_a_byte_of_flags_as_flags():
    key = ("11-bit", 0x204, None)
    cues = _cues((0, 3, False), (3, 6, True), (6, 9, False), (9, 12, True), (12, 15, False))

    def pedal(t):
        for a in (3.2, 9.2):
            if a < t < a + 3:
                return int(100 + 700 * min(1.0, (t - a) * 2))
        return 100 + int(t * 7) % 2
    samples = [(i / 50, (0xA000 | pedal(i / 50)).to_bytes(2, "big") + bytes([1 if pedal(i / 50) > 400 else 0]))
               for i in range(750)]
    got = follow.judge({key: samples}, cues, {key: ["m0.4:13"]}, value=True)
    assert [(f.where, f.number, f.held) for f in got if f.number] == [("m0.4:13", True, 800)]
    assert [f.where for f in got if not f.number] == ["b2.0"]
    flags = [(i / 50, bytes([0x18 if pedal(i / 50) > 400 else 0x81])) for i in range(750)]
    assert all(not f.number for f in follow.judge({key: flags}, cues, {key: ["b0"]}))


def test_chance_doesnt_survive_being_asked_twice():
    """Bits that flick by themselves, cues at a moment of their own: once leaves some, twice next to none."""
    rng = random.Random(11)
    streams = {}
    for i in range(250):
        v, samples = rng.getrandbits(64), []
        for n in range(400):
            if rng.random() < 0.05:
                v ^= 1 << rng.randrange(12)
            samples.append((n / 20, v.to_bytes(8, "big")))
        streams["11-bit", 0x100 + i, None] = samples
    one = _cues((0, 3, False), (3, 7, True), (7, 9.5, False))
    two = one + _cues((9.5, 12.5, True), (12.5, 15, False))
    assert len(follow.judge(streams, two)) <= 1 < 3 <= len(follow.judge(streams, one))


def test_positions_have_to_differ_and_the_first_has_to_come_back():
    lever, lamp = ("11-bit", 0x230, None), ("11-bit", 0x3C3, None)
    cues = [follow.Cue(i * 3, i * 3 + 3, True, 0.5) for i in range(5)]      # P R N D P
    at = lambda t: [0, 1, 2, 3, 0][min(4, int(max(0.0, t - 0.2) // 3))]  # noqa: E731
    t = [i / 20 for i in range(300)]
    streams = {lever: [(x, bytes([0, at(x) << 1, 0])) for x in t],
               lamp: [(x, bytes([1 if at(x) == 1 else 0])) for x in t]}     # the reverse light tells only R
    got = follow.positions(streams, cues)
    assert [(p.stream, p.where, p.values) for p in got] == [(lever, "b1.1:2", (0, 1, 2, 3))]
