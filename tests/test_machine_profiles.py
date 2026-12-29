"""core.machine_profiles: Auto keeps one profile per machine instead of adding one every time it runs."""

import json
import os
import types

import pytest

from canopener.core import machine_profiles, observed, profile_match, profiles
from canopener.core.auto import Machine, Module

ZAPI = types.SimpleNamespace(maker="Zapi", id="zapi", name="Zapi ACE2", fallback=False)


def _machine(nodes=(1, 2, 3), names=("Motor temperature",), vendor=0x1234, hardware="AE2M"):
    m = Machine()
    m.protocol, m.protocol_text = profiles.CANOPEN, "CANopen machine (3 nodes)"
    for n in nodes:
        m.modules.append(Module("canopen", n, vendor=vendor, hardware=hardware, answered=True, name="Zapi ACE2",
                                device=ZAPI))
        m.signals += [{"name": f"Node {n:02X}: {name}", "id": f"0x{0x280 + n:03X}", "start": 2 * i, "length": 2}
                      for i, name in enumerate(names)]
    return m


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(profiles, "user_dir", lambda: str(tmp_path))
    yield tmp_path
    profiles.apply(None)


def _files(folder):
    return sorted(p.name for p in folder.glob("*.json"))


def test_running_auto_again_updates_the_machines_profile(folder):
    first = machine_profiles.save(_machine())
    assert machine_profiles.save(_machine()) == first and len(_files(folder)) == 1
    doc = json.loads(open(first).read())
    assert doc["name"] == "Auto: Zapi machine, 3 modules" and doc["auto"]["runs"] == 2
    assert "2026" not in os.path.basename(first)                    # named for the machine, not the minute
    assert profiles.parse_profile(doc).by_auto


def test_a_run_with_fewer_answers_loses_nothing(folder):
    path = machine_profiles.save(_machine(nodes=(1, 2, 3, 4, 5)))
    assert machine_profiles.save(_machine(nodes=(1, 2), names=("2110:00",))) == path
    doc = json.loads(open(path).read())
    assert doc["name"].endswith("5 modules") and len(doc["auto"]["fingerprint"]) == 5
    assert {s["name"] for s in doc["signals"]} == {f"Node {n:02X}: Motor temperature" for n in range(1, 6)}
    # and a run that knows more adds it
    machine_profiles.save(_machine(nodes=(1, 2, 3, 4, 5), names=("Motor temperature", "Controller temperature")))
    assert len(json.loads(open(path).read())["signals"]) == 10


def test_another_machine_gets_its_own(folder):
    a = machine_profiles.save(_machine())
    assert machine_profiles.save(_machine(vendor=0x9999)) != a      # the same node numbers, other modules
    assert machine_profiles.save(_machine(nodes=(0x20, 0x21, 0x22))) != a
    assert len(_files(folder)) == 3
    empty = _machine()
    empty.signals = []
    assert machine_profiles.save(empty) is None


def _old(folder, stamp, nodes, **more):
    doc = {"name": f"Auto: CANopen machine ({stamp})", "protocol": "canopen", "signals": [
        {"name": "Node 01: 2110:00", "id": "0x281", "start": 0, "length": 2}],
        "auto": {"modules": [f"Node {n:02X} · x" for n in nodes]}, **more}
    path = observed.save_profile(doc)
    os.utime(path, (stamp, stamp))
    return os.path.splitext(os.path.basename(path))[0]


def test_older_copies_are_put_away_but_nothing_somebody_uses(folder):
    _old(folder, 1000, (1, 2))
    named = _old(folder, 1100, (1, 2), signals=[{"name": "Horn", "id": "0x281", "start": 0, "length": 1,
                                                 "observed": {"sure": "checked"}}])
    base = _old(folder, 1200, (1, 2, 3))
    other = _old(folder, 1300, (0x20,))
    active = _old(folder, 1400, (1, 2))
    newest = _old(folder, 2000, (1, 2, 3, 4))
    observed.save_profile({"name": "Mine", "extends": base, "signals": []})
    profiles.apply(profiles.find(active))
    old = [os.path.splitext(os.path.basename(p))[0] for p in machine_profiles.older_copies()]
    # (the rest: something named in it, built on, in use, or another machine)
    assert old == ["observed-auto-canopen-machine-1000"]
    assert machine_profiles.tidy() == 1 and not machine_profiles.older_copies()
    assert (folder / "older" / "observed-auto-canopen-machine-1000.json").exists()
    left = {p.id for p in profiles.available_profiles()[0]}
    assert {named, base, other, active, newest} <= left and "observed-auto-canopen-machine-1000" not in left


def test_the_list_to_pick_from_is_short(folder):
    for i in range(5):
        machine_profiles.save(_machine(vendor=0x100 + i))
    observed.save_profile({"name": "My truck", "protocol": "canopen", "signals": []})
    found = profiles.available_profiles()[0]
    mine = next(p for p in found if p.name == "My truck")
    fits = [profile_match.Similar(next(p for p in found if p.by_auto), 3, 3)]
    top, autos = machine_profiles.picker(found, mine, fits)
    assert [p.id for p in top[:2]] == [mine.id, fits[0].profile.id] and len(autos) == 4
    assert not any(p.id.startswith("sim-") for p in top + autos)
    assert any(p.id.startswith("sim-") for p in machine_profiles.picker(found, simulator=True)[0])
