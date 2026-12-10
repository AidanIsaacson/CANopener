"""The DPF status in plain words, and the standard regeneration request (CM1), on the J1939 simulator."""

import time

from canopener.core import dpf
from canopener.core.connection import SIMULATOR, open_connection
from canopener.j1939.ids import parse_id


def _wait(cond, timeout=6.0):
    end = time.time() + timeout
    while time.time() < end:
        got = cond()
        if got:
            return got
        time.sleep(0.1)
    return cond()


def test_cm1_payload_sets_only_the_two_switches():
    assert dpf.cm1_data(force=True) == bytes.fromhex("FFFFFFFFFFF4FFFF")
    assert dpf.cm1_data(inhibit=True) == bytes.fromhex("FFFFFFFFFFF1FFFF")
    assert dpf.cm1_data() == bytes.fromhex("FFFFFFFFFFF0FFFF")
    j = parse_id(dpf.cm1_frame(0xF9, force=True).can_id)
    assert (j.pgn, j.sa, j.da, j.priority) == (0xE000, 0xF9, 0xFF, 6)


def test_status_says_why_a_cold_engine_wont_regenerate(sim_session):
    session, _sim = sim_session
    st = _wait(lambda: (s := dpf.status(session)).inhibited is not None and s.soot is not None and s)
    assert st.soot == 82 and st.ash == 14 and st.source == 0x00
    assert st.need.startswith("Regeneration needed: moderate") and st.active == "Needed"
    assert st.inhibited and "the engine isn't warmed up" in st.reasons
    text = "\n".join(st.lines())
    assert "Inhibited because the engine isn't warmed up" in text
    assert "soot 82 %" in text and "DPF lamp on" in text and "Regeneration: not running" in text
    assert any(name == "DPF inlet temp" for name, _v, _u in st.temps)


def test_force_starts_a_regeneration_once_nothing_inhibits_it(sim_session):
    session, sim = sim_session
    sim.warm_c, sim.idle_rpm = 0, 99999                       # warm, at idle
    _wait(lambda: dpf.status(session).inhibited is False)
    lines = []
    r = dpf.request(session, dpf.FORCE, hold=1.0, on_line=lines.append)
    assert r.outcome == "started" and r.ok and r.sent >= 2
    assert r.after.regenerating and r.after.forced == "Active: forced by a switch"
    assert {sa for sa, _d in sim.cm1_seen} == {0xF9}
    assert _wait(lambda: sim.cm1_seen[-1][1][5] == 0xF0, 2)   # the switch let go at the end
    assert any("started a regeneration" in x for x in lines)
    assert "RUNNING (forced by a switch)" in "\n".join(r.after.lines())

    r = dpf.request(session, dpf.STOP, hold=0.5)
    assert r.outcome == "stopped" and not r.after.regenerating


def test_force_while_inhibited_reports_the_reasons(sim_session):
    session, sim = sim_session
    sim.warm_c = 999                                          # never warm
    _wait(lambda: dpf.status(session).inhibited)
    r = dpf.request(session, dpf.FORCE, hold=0.5, watch=1.5)
    assert r.outcome == "inhibited" and not r.ok
    assert "the engine isn't warmed up" in "\n".join(r.lines())


def test_another_cm1_sender_is_named_in_the_warning(sim_session):
    session, _sim = sim_session
    with session.lock:
        session.latest[(dpf.CM1, 0x27)] = (time.time(), dpf.cm1_data())
    st = dpf.status(session)
    assert st.cm1_senders == [0x27]
    assert "already sends CM1" in dpf.warning(dpf.FORCE, st.cm1_senders)
    assert "very hot" in dpf.warning() and "default" not in dpf.warning()
    assert "stop" in dpf.warning(dpf.STOP).lower()


def test_never_sent_in_listen_only():
    conn = open_connection(SIMULATOR, listen_only=True, sim_seed=1)
    try:
        r = dpf.request(conn.session, dpf.FORCE, hold=0.1)
        assert r.sent == 0 and "Listen-only" in r.lines()[0]
        assert conn.simulator.cm1_seen == []
    finally:
        conn.close()


def test_no_dpf_on_the_bus_says_so():
    class Quiet:
        tool_sa = 0xF9

        def latest_for(self, pgn):
            return []

    assert "No DPF data" in dpf.status(Quiet()).lines()[0]
