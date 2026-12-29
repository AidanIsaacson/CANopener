"""Plain-text reports from a ScanResult (shown in the GUI, printed by the CLI, saved to disk)."""

import datetime

from ..j1939.addresses import sa_name
from ..j1939.constants import is_proprietary, pgn_label
from ..j1939.fields import hexs
from ..j1939.signals import all_signals, id_signals
from ..j1939.spn import spn_name
from . import canopen, profiles, units
from .scan import ScanResult
from .session import Session


def _when(t: float) -> str:
    return datetime.datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S")


def code_table(result: ScanResult) -> list[str]:
    lines = ["FAULT CODES", "-" * 100]
    for r in result.rows:
        lines.append(f"{r.status:<13} {sa_name(r.sa):<26} SPN {r.spn_label:<14} FMI {r.fmi:<3} "
                     f"OC {r.oc_text:<4} {r.spn_text} - {r.fmi_text}   [{r.lamps}]")
    for q in result.quiet:
        lines.append(f"{q.status:<13} {sa_name(q.sa):<26} no codes reported   [{q.lamps}]")
    if not result.rows and not result.quiet and profiles.speaks_j1939() and not result.j1939_skipped:
        lines.append("(no DM responses received)")
    if result.unsure:
        lines.append(f"(whether there are codes isn't known: {result.unsure})")
    return lines


def canopen_codes(result: ScanResult) -> list[str]:
    lines = []
    for c in result.canopen:
        reg = f"   register {c.register_text}" if c.register is not None else ""
        extra = f"   extra {c.extra_text}" if c.maker_bytes.strip(b"\0") else ""
        more = f" ({c.how_often})" if c.how_often else ""
        more += f"; its own log: {c.own_log}" if c.own_log else ""
        more += "; read earlier, it doesn't answer now" if c.earlier else ""
        lines.append(f"{c.status:<13} {canopen.source_name(c.src):<26} {c.label:<9}  {c.text}{more}{reg}{extra}")
    for e in result.canopen_errors:
        lines.append(f"  (no answer: {e})")
    return lines


def canopen_survey(session: Session) -> list[str]:
    """Every CANopen node heard, what's known about it, and the other 11-bit IDs."""
    lines = []
    for info in session.canopen_nodes():
        lines.append(f"  {canopen.source_name(canopen.node_src(info.node))}: {canopen.node_summary(info)}")
        for label, text in canopen.node_details(info)[1:]:
            lines.append(f"      {label:<34} {text}")
    nodes = {n.node for n in session.canopen_nodes()}
    other = [(cid, st) for cid, st in sorted(session.std_stats_copy().items())
             if canopen.cob.node_of(cid) not in nodes and canopen.cob.classify(cid)[0] not in ("nmt", "sync")]
    if other:
        lines.append("  Other 11-bit IDs:")
        for cid, st in other:
            rate = f"{st.rate:.1f}/s" if st.rate else ""
            lines.append(f"      ID {cid:03X}  x{st.count:<7} {rate:>8}  {canopen.cob.label(cid)}")
    return lines


def _caveat(sig) -> str:
    return f"  ! {sig.caveat}" if sig.caveat else ""


def live_snapshot(session: Session, system: str = units.METRIC, since: float = 0.0) -> list[str]:
    lines = []
    with session.lock:
        std = dict(session.latest_std)
    for cid, sigs in id_signals().items():
        got = std.get(cid)
        if not got or got[0] < since:
            continue
        for sig in sigs:
            v = sig.decode(got[1])
            if v is not None:
                lines.append(f"  {sig.name:<28} {units.fmt(v, sig.unit, sig.decimals, system):<14} "
                             f"[{canopen.source_name(canopen.id_src(cid))}]" + _caveat(sig))
    for sig in all_signals():
        if sig.can_id is not None:
            continue
        src = [s for s in session.latest_for(sig.pgn)
               if s[1] >= since and sig.accepts(s[0])]
        if not src:
            continue
        sa, t, d = src[0]
        v = sig.decode(d)
        if v is not None:
            lines.append(f"  {sig.name:<28} {units.fmt(v, sig.unit, sig.decimals, system):<14} [{sa_name(sa)}]"
                         + _caveat(sig))
    return lines


def bus_survey(session: Session) -> list[str]:
    lines = []
    by_sa: dict[int, list] = {}
    for (sa, pgn), st in session.stats_copy().items():
        by_sa.setdefault(sa, []).append((pgn, st))
    ecus = {e.sa: e for e in session.ecu_list()}
    for sa in sorted(by_sa):
        e = ecus.get(sa)
        claim = f"   NAME: {e.name.summary()}" if e and e.name else ""
        lines.append(f"  {sa_name(sa)}{claim}")
        for pgn, st in sorted(by_sa[sa], key=lambda x: x[0]):
            rate = f"{st.rate:.1f}/s" if st.rate else ""
            lines.append(f"      PGN {pgn:05X} ({pgn:>6})  x{st.count:<7} {rate:>8}  {pgn_label(pgn)}")
    return lines


def build_report(result: ScanResult, session: Session | None = None, *, full: bool = False,
                 system: str = units.METRIC) -> str:
    L = [f"=== {result.title} - {_when(result.finished)} ==="]
    if result.source:
        L.append(f"Source: {result.source}")
    if not result.offline and result.listen_only:
        L.append("Listen-only mode: no requests sent, only broadcast data (DM1, live data) shown.")
    if result.tx_error:
        L.append(f"!! Transmit error: {result.tx_error} (nothing ACKing on the bus? wrong bitrate?)")
    if result.retried:
        L.append("Retried directly at each ECU: " + ", ".join(pgn_label(p) or f"{p:04X}" for p in result.retried))
    L.append("")

    L += code_table(result)
    if profiles.speaks_canopen():
        L += canopen_codes(result) or ["(no CANopen errors reported)"]
    L.append("")

    if result.j1939_skipped:
        if profiles.speaks_j1939():
            L.append("No J1939 traffic on this bus (only CANopen): no J1939 requests were sent.")
    else:
        L.append("-- Responses --")
        for _, label, outcome in result.response_summary():
            L.append(f"  {label:<42} {outcome}")
    L.append("")

    lamps = result.lamps()
    if lamps:
        L.append("-- Warning lamps (from DM1) --")
        for sa, lp in lamps.items():
            L.append(f"  {sa_name(sa):<28} {lp}")
        L.append("")

    for sa, r in result.readiness().items():
        L.append(f"-- DM5 readiness {sa_name(sa)}: {r.active if r.active is not None else 'n/a'} active, "
                 f"{r.previously_active if r.previously_active is not None else 'n/a'} previously active, "
                 f"OBD: {r.obd_text}")
    if result.readiness():
        L.append("")

    for sa, (frames, raw) in result.freeze_frames().items():
        L.append(f"-- Freeze frames (DM4) from {sa_name(sa)} --")
        if not frames:
            L.append(f"  none / undecodable: {hexs(raw)}")
        for f in frames:
            dt = f.dtc
            L.append(f"  SPN {dt.spn} FMI {dt.fmi} ({spn_name(dt.spn)}), OC {dt.oc}")
            L.append(f"     rpm {units.fmt(f.rpm, 'rpm', 0)}, load {units.fmt(f.load_pct, '%', 0)}, "
                     f"coolant {units.fmt(f.coolant_c, '°C', 0, system)}, "
                     f"boost {units.fmt(f.boost_kpa, 'kPa', 0, system)}, "
                     f"speed {units.fmt(f.speed_kmh, 'km/h', 1, system)}, torque mode {f.torque_mode}")
            if f.extra:
                L.append(f"     manufacturer data: {hexs(f.extra)}")
        L.append("")

    info = result.info()
    if info:
        L.append("-- Machine / ECU info --")
        for it in info:
            L.append(f"  {it.label:<18} [{sa_name(it.sa)}] {it.text}")
        L.append("")

    if session is not None and (full or result.offline):
        L.append("-- Live data snapshot --")
        snap = live_snapshot(session, system, 0.0 if result.offline else result.started)
        L += snap or ["  (no standard live PGNs seen - key on / engine running?)"]
        L.append("")

        if profiles.speaks_j1939() and (session.has_j1939 or not session.has_canopen):
            L.append("-- Bus survey (source addresses and PGNs seen this session) --")
            L += bus_survey(session)
            L.append("")
        co = canopen_survey(session) if profiles.speaks_canopen() else []
        if co:
            L.append("-- CANopen nodes and 11-bit IDs --")
            L += co
            L.append("")

        prop = [(p, sa, d) for (p, sa), (t, d) in sorted(result.responses.items()) if is_proprietary(p)]
        if prop:
            L.append("-- Proprietary frames (latest payload) --")
            for p, sa, d in prop:
                L.append(f"  PGN {p:05X} from {sa_name(sa):<26} {hexs(d)}")
            L.append("")

        h = session.health
        if h.rx_errors:
            L.append(f"-- Bus errors: {h.rx_errors} error frame(s), last: {h.last_error}")
            L.append("")

    return "\n".join(L).rstrip() + "\n"


def build_obd_report(sniffer, system: str = units.METRIC) -> str:
    """What the OBD-II traffic said (an ``obd.ObdSniffer``): modules, codes, MIL and readiness,
    freeze frame, test results and the latest live values."""
    from .. import obd
    sn = sniffer
    L = [f"=== OBD-II - {_when(max([r.t for r in sn.values.values()] + [t for t, _ in sn.events] or [0]))} ==="]
    for ecu, items in sorted(sn.info.items()):
        L.append(f"{sn.label(ecu)}")
        L += [f"  {name}: {value}" for name, value in items.items()]
    L += ["", "TROUBLE CODES", "-" * 100]
    codes = [(ecu, kind, c) for ecu, kinds in sorted(sn.dtcs.items()) for kind, cs in kinds.items() for c in cs]
    L += [f"{kind:<10} {sn.label(ecu):<18} {c}  {obd.describe_dtc(c)}" for ecu, kind, c in codes] or ["(none)"]
    for ecu, st in sorted(sn.readiness.items()):
        L += ["", f"-- Readiness {sn.label(ecu)}: MIL {'ON' if st.mil else 'off'}, {st.dtc_count} confirmed code(s)"]
        L += [f"  {m.name:<28} {m.state}" for m in st.monitors if m.supported]
    for ecu in sorted(sn.freeze):
        L += ["", f"-- Freeze frame {sn.label(ecu)}"]
        for r in sn.freeze_rows(ecu):
            for name, v, u in (r.values or [(r.name, r.text, "")]):
                L.append(f"  {name:<40} {units.fmt(v, u, 1, system) if isinstance(v, float) and u else v}")
    if sn.results:
        L += ["", "-- On-board test results (Mode 06)"]
        for (ecu, _, _), t in sorted(sn.results.items()):
            L.append(f"  {sn.label(ecu):<18} {t.monitor:<24} {t.test:<34} {t.value:g} {t.unit} "
                     f"[{t.minimum:g}..{t.maximum:g}] {'PASS' if t.passed else 'FAIL'}")
    if sn.values:
        L += ["", "-- Live values (latest)"]
        for (ecu, _pid, name), r in sorted(sn.values.items(), key=lambda kv: (kv[0][0], kv[0][1])):
            v = units.fmt(r.value, r.unit, 2, system) if isinstance(r.value, float) and r.unit else r.value
            L.append(f"  {sn.label(ecu):<18} {name:<44} {v}")
    if sn.events:
        L += ["", "-- Events"] + [f"  {_when(t)}  {text}" for t, text in sn.events]
    return "\n".join(L) + "\n"
