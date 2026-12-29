"""Auto-Connect: one button that listens first, connects, and says what the bus looks like.

Unless something was set by hand, connecting is the same every time: listen (listen-only, so the
machine is never disturbed) until steady traffic is heard, which finds the bitrate (and, with two
ports, the busier bus), connect at that, then compare the traffic with every profile on the unit.
This holds the parts both front-ends share:

* ``manual(settings, two_ports)``: what has been set by hand, in words ("250k", "listen-only"):
  then the button connects with those instead, and says so. ``reset`` puts them back to Auto.
* ``suggest_for(...)``: a few seconds into the connection, a known profile that fits the bus
  better than the one in use (``core.profile_match``), and the values other profiles know for the
  traffic that's still undecoded (``core.suggest``), relative to that profile when there is one.
* ``identify(session)``: what kind of machine the traffic says this is (J1939, CANopen, both, or
  11-bit traffic nothing here recognises), and ``generic_for`` the generic profile to switch to
  when the one in use is a generic one for another kind.
* ``ask_vehicle(iface)``: for a port that stays silent when listened to (most newer cars only
  talk when a tool asks): the standard OBD-II "which PIDs do you support?" request at 500k, then
  250k, the way ISO 15765-4 has a scan tool find a car. It transmits, so a front-end asks first
  (``ASK_WARNING``).

No Qt, no Pygame.
"""

from dataclasses import dataclass, field

from . import interfaces, profile_match, profiles, suggest
from .connection import SOCKETCAN, open_connection

AUTO = {"can.source": SOCKETCAN, "can.bitrate": 0, "can.listen_only": False, "can.main_auto": True}


def manual(settings, two_ports: bool = False) -> list[str]:
    """What's been dialled in by hand (empty: Auto-Connect does it all)."""
    out = []
    if (settings.get("can.source") or SOCKETCAN) != SOCKETCAN:
        out.append("not the CAN adapter")
    bitrate = int(settings.get("can.bitrate") or 0)
    if bitrate:
        out.append(f"{bitrate // 1000}k")
    if settings.get("can.listen_only"):
        out.append("listen-only")
    if two_ports and not settings.get("can.main_auto"):
        out.append("main bus picked by hand")
    return out


def reset(settings):
    """Back to Auto-Connect: the bitrate found by listening, normal mode, the busier port."""
    for key, value in AUTO.items():
        settings.set(key, value)


@dataclass
class Suggestion:
    """What Auto-Connect found worth offering once connected."""

    profile: object = None                          # a profile_match.Match that fits better, or None
    borrowed: list = field(default_factory=list)    # suggest.Borrowed, relative to that profile

    @property
    def empty(self) -> bool:
        return self.profile is None and not self.borrowed

    @property
    def values(self) -> int:
        return sum(len(b.good) for b in self.borrowed)

    def entries(self) -> list[dict]:
        return [e for b in self.borrowed for e in b.entries()]

    def sources(self) -> list[str]:
        return sorted({b.profile_name for b in self.borrowed})

    def summary(self) -> str:
        bits = []
        if self.profile is not None:
            m = self.profile
            bits.append(f"it looks like {m.profile.name} ({m.matched} of {m.total} of its messages here)")
        if self.borrowed:
            bits.append(f"{self.values} more value(s) are known from {', '.join(self.sources())}")
        return "; ".join(bits)


def same_kind(candidates: list, protocol: str | None) -> list:
    """The profiles worth comparing with a bus of this kind: a car's OBD-II answers aren't a
    machine's broadcast, so a J1939 or CANopen profile is never offered for a car, nor the other way
    round. ``protocol`` None (not known yet): everything but OBD-II."""
    if protocol == profiles.OBD2:
        return [p for p in candidates if p.protocol == profiles.OBD2]
    if protocol is None:
        return [p for p in candidates if p.protocol != profiles.OBD2]
    j1939, co = profiles.speaks_j1939(protocol), profiles.speaks_canopen(protocol)
    return [p for p in candidates if p.protocol != profiles.OBD2
            and ((j1939 and profiles.speaks_j1939(p.protocol)) or (co and profiles.speaks_canopen(p.protocol)))]


def suggest_for(session, watch, candidates: list, active) -> Suggestion:
    """The profile to offer (when one fits clearly better than ``active``) and the values other
    profiles know beyond it. ``watch``: the connection's ``core.fieldwatch.FieldWatch``."""
    matches = profile_match.similar(candidates, profiles.present_pgns(session))
    best = profile_match.better_than_active(matches, active)
    if best is not None and best.share < profile_match.GOOD_SHARE:
        best = None
    base = best.profile if best is not None else active
    try:
        borrowed = suggest.from_watch(watch, candidates, base) if watch is not None else []
    except Exception:                               # a suggestion is a nicety: never break a connection
        borrowed = []
    return Suggestion(best, borrowed)


# ----------------------------------------------------------------------------
# What kind of machine is this?
@dataclass(frozen=True)
class Identity:
    protocol: str | None        # profiles.J1939 / CANOPEN / J1939_CANOPEN, or None (not recognised yet)
    text: str                   # a few words: "J1939 machine", "CANopen machine (3 nodes)", ...
    std_only: bool = False      # only 11-bit traffic, and none of it CANopen: a car's own bus, or a
    #                             machine of its own kind (an OBD-II question may tell)


J1939_MIN_FRAMES = 20           # 29-bit frames before calling it J1939 (a stray few could be anything)


def identify(session) -> Identity:
    """What the traffic heard so far says this machine speaks. Listening only: nothing is sent."""
    if session is None:
        return Identity(None, "")
    with session.lock:
        pgns = {pgn for pgn, _sa in session.latest}
        std = len(session.latest_std)
    j1939 = session.j1939_frames >= J1939_MIN_FRAMES and len(pgns) >= 2
    nodes = sum(not n.alarms_only for n in session.canopen_nodes()) if session.has_canopen else 0
    proof = session.canopen.proof
    many = f" ({nodes} node{'s' * (nodes > 1)})" if nodes else ""
    if j1939 and (nodes or proof):
        return Identity(profiles.J1939_CANOPEN, f"J1939 + CANopen machine{many}")
    if j1939:
        return Identity(profiles.J1939, "J1939 machine")
    if nodes or proof:
        return Identity(profiles.CANOPEN, f"CANopen machine{many}")
    if std:
        return Identity(None, "11-bit CAN traffic", std_only=True)
    return Identity(None, "")


def generic_for(identity: Identity, active) -> str | None:
    """The generic profile to switch to, when the profile in use is a generic one (or none) for
    another kind of machine. A profile someone picked for a machine is left alone."""
    if identity.protocol is None:
        return None
    if active is not None and active.id not in profiles.GENERIC.values():
        return None
    current = active.protocol if active is not None else profiles.J1939
    if current == identity.protocol:
        return None
    return profiles.GENERIC.get(identity.protocol)


# ----------------------------------------------------------------------------
# A silent port: ask it (OBD-II), with a yes first
ASK_BITRATES = (500000, 250000)
ASK_WARNING = ("Nothing on this port talks by itself, which is normal for most newer cars: they only "
               "answer a scan tool's questions.\n\n"
               "This asks the standard OBD-II question every car answers (which values it supports), at "
               "500k and then 250k. It only reads: nothing on the vehicle is changed.\n\n"
               "Key on (engine running is fine). Takes about 5 seconds.")


@dataclass
class AskResult:
    connection: object = None   # an open core.connection.Connection that answered, or None
    bitrate: int = 0
    addressing: object = None   # obd.Addressing that worked (11- or 29-bit)
    why: str = ""               # nothing answered: in words


def ask_vehicle(iface: str, bitrates=ASK_BITRATES, *, bring_up=None, opener=None, client_factory=None,
                progress=None) -> AskResult:
    """The standard OBD-II tester start (ISO 15765-4): at each bitrate, bring ``iface`` up in normal
    mode and ask Mode 01 PID 00 (11-bit, then 29-bit). The first that answers stays open and is
    returned; the others are closed again. ``progress(text)`` says what it's doing."""
    from .obd import ObdClient
    bring_up = bring_up or interfaces.bring_up
    opener = opener or (lambda name, br: open_connection(SOCKETCAN, name, bitrate=br))
    client_factory = client_factory or ObdClient
    tried = []
    for br in bitrates:
        label = f"{br // 1000}k"
        if progress:
            progress(f"Asking the vehicle at {label}")
        ok, msg = bring_up(iface, br, False)
        if not ok:
            tried.append(f"{label}: couldn't set the adapter ({msg})")
            continue
        try:
            conn = opener(iface, br)
        except OSError as e:
            tried.append(f"{label}: {e}")
            continue
        client = client_factory(conn.session)
        try:
            addr = client.detect_addressing()
        finally:
            client.close()
        if addr is not None:
            return AskResult(conn, br, addr)
        err = conn.session.health.tx_error
        conn.close()
        tried.append(f"{label}: no answer" + (f" ({err})" if err else ""))
    return AskResult(why="Nothing answered the OBD-II question (" + "; ".join(tried) + "). Is the key on? "
                         "Is this the vehicle's diagnostic port?")
