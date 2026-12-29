"""Which profile a machine gets, and looking after the ones on the unit.

The profiles Auto makes by itself: one per machine, kept up to date, out of the way.

Auto (``core.auto``) turns what a machine's modules say about themselves into a profile so Live data can use it.
A run on the same machine updates that machine's profile; it doesn't add another. What makes it the same
machine is its modules: which node numbers there are, and what each says it is (vendor, product,
hardware). Two trucks of one model share it, which is right: they're laid out alike.

* ``save(machine)``: write it, or update the one there is. A run that got fewer answers than the last one
  doesn't lose what was known.
* ``older_copies()`` / ``tidy()``: the ones from before (one per run, named by the time), moved to ``older/`` in the
  profile folder: nothing is deleted.
* ``picker(found, ...)``: what a list of profiles to pick from should show, and what goes behind one line.
* ``choose(...)``: with the profile on Auto, which one the machine on this bus gets.
* ``rename`` / ``remove`` / ``move`` / ``hide``: editing the list. A profile that's removed goes to ``older/`` too.

No Qt, no Pygame.
"""

import hashlib
import os
import time
from dataclasses import dataclass

from . import labeling, observed, profile_match, profiles

SAME = 0.8              # share of the smaller machine's modules that have to be the same
OLDER = "older"         # folder, inside the profile folder, that tidied ones go to


def fingerprint(machine) -> list[str]:
    """What tells this kind of machine from another: each module that answered, and what it said it is."""
    return sorted(f"{m.address:02X} {m.vendor or 0:08X} {m.product or 0:X} {m.hardware}".strip()
                  for m in machine.modules if m.kind == "canopen" and m.answered)


def _same(a: list, b: list) -> bool:
    small = min(len(a), len(b))
    return small > 0 and len(set(a) & set(b)) >= SAME * small and (small > 1 or len(a) == len(b))


def machine_name(machine) -> str:
    """'Hyster-Yale + Zapi machine, 12 modules': the makers it named, else what it speaks."""
    makers = []
    for m in machine.modules:
        maker = m.device.maker if m.device is not None else ""
        if maker and maker not in makers:
            makers.append(maker)
    n = len(machine.modules)
    kind = f"{' + '.join(sorted(makers)[:3])} machine" if makers else machine.protocol_text.split(" (")[0] or "Machine"
    return f"Auto: {kind}, {n} module{'s' * (n != 1)}"


def _docs() -> list[tuple[str, dict]]:
    """(path, document) of every profile in the user's folder, newest first."""
    folder = profiles.user_dir()
    names = os.listdir(folder) if os.path.isdir(folder) else []
    paths = [os.path.join(folder, n) for n in names if n.endswith(".json")]
    out = [(p, doc) for p in paths if (doc := observed._raw_doc(p)) is not None]
    return sorted(out, key=lambda x: -os.path.getmtime(x[0]))


def _named(sig: dict) -> bool:
    return not observed.OBJECT_NUMBER.search(str(sig.get("name", "")))


def _merged(old: list, new: list) -> list:
    """This run's values; and, for messages it says less about than the last run did, that run's."""
    ids: dict = {}
    for which, sigs in ((0, old), (1, new)):
        for s in sigs:
            ids.setdefault(s.get("id"), ([], []))[which].append(s)
    out = []
    for before, now in ids.values():
        out += now if now and sum(map(_named, now)) >= sum(map(_named, before)) else before
    return out


def save(machine) -> str | None:
    """Auto's profile for this machine, written or brought up to date. Its path, or None when the machine
    gave nothing to decode."""
    doc = machine.profile_doc(machine_name(machine))
    if doc is None:
        return None
    prints, today = fingerprint(machine), time.strftime("%Y-%m-%d")
    path, first, runs = None, today, 0
    for p, old in _docs():
        auto = old.get("auto")
        if not isinstance(auto, dict) or not _same(auto.get("fingerprint") or [], prints):
            continue
        path, first, runs = p, auto.get("first", today), int(auto.get("runs", 0))
        doc["signals"] = _merged(old.get("signals", []), doc["signals"])
        where = lambda r: (r.get("node"), r.get("index"), r.get("sub"))  # noqa: E731
        asked = {where(r) for r in doc.get("reads", [])}
        doc["reads"] = doc.get("reads", []) + [r for r in old.get("reads", []) if where(r) not in asked]
        for k in ("nodes", "devices"):
            doc[k] = {**old.get(k, {}), **doc.get(k, {})}
        if auto.get("renamed"):                         # somebody gave it a name of its own
            doc["name"], doc["auto"]["renamed"] = old["name"], True
        if len(auto["fingerprint"]) > len(prints):      # fewer answered this time: it's still the bigger machine
            prints, doc["name"] = auto["fingerprint"], old.get("name", doc["name"])
        break
    doc["auto"].update(fingerprint=prints, first=first, last=today, runs=runs + 1)
    if path is None:
        mark = hashlib.sha1("|".join(prints or [doc["name"]]).encode()).hexdigest()[:6]
        path = os.path.join(profiles.user_dir(), f"observed-{observed.slug(doc['name'].split(',')[0])}-{mark}.json")
    return observed.save_profile(doc, path)


# --- the ones from before ------------------------------------------------------------------------
def _nodes(doc: dict) -> set:
    """The node numbers an Auto profile is about."""
    said = [t.split(" · ")[0].strip() for t in (doc.get("auto") or {}).get("modules", []) if isinstance(t, str)]
    return {t for t in said if t.startswith(("Node ", "Address "))}


def older_copies() -> list[str]:
    """Paths of Auto's profiles that a newer one of the same machine makes pointless. Never one that's in use,
    that another profile builds on, or in which somebody named something."""
    docs = _docs()
    used = {str(d.get("extends") or "") for _p, d in docs}
    active = profiles.active()
    if active is not None:
        used |= {active.id, active.extends}
    out, newer = [], []
    for path, doc in docs:
        if not isinstance(doc.get("auto"), dict):
            continue
        nodes = _nodes(doc)
        pid = os.path.splitext(os.path.basename(path))[0]
        mine = pid not in used and not any("observed" in s for s in doc.get("signals", []))
        if mine and nodes and any(nodes <= n for n in newer):
            out.append(path)
        else:
            newer.append(nodes)
    return out


def tidy(paths: list[str] | None = None) -> int:
    """Move them out of the way, into ``older/`` beside them. How many."""
    n = 0
    for path in older_copies() if paths is None else paths:
        folder = os.path.join(os.path.dirname(path), OLDER)
        os.makedirs(folder, exist_ok=True)
        os.replace(path, os.path.join(folder, os.path.basename(path)))
        n += 1
    return n


# --- a list to pick from -------------------------------------------------------------------------
def picker(found: list, active=None, fits=(), simulator: bool = False) -> tuple[list, list]:
    """(the profiles worth a line of their own, the ones behind 'Machines Auto worked out'): the one in use, the
    ones that fit this bus, then your own and the built-in ones. The simulator's only with the simulator."""
    first = [active] if active is not None else []
    first += [m.profile for m in fits if m.profile.id not in {p.id for p in first}][:3]
    seen = {p.id for p in first}
    rest = [p for p in found if p.id not in seen and (simulator or not p.id.startswith("sim-"))]
    autos, rest = [p for p in rest if p.by_auto], [p for p in rest if not p.by_auto]
    if not profiles.list_prefs()[0]:                # in no order of your own yet: yours before the built-in ones
        rest.sort(key=lambda p: p.builtin)
    return first + rest, autos


# --- the profile a machine gets ------------------------------------------------------------------
@dataclass(frozen=True)
class Choice:
    pid: str | None = None      # the profile to switch to (None: keep the one in use)
    text: str = ""              # what to tell the technician, "" when there's nothing to say


def choose(protocol: str, candidates: list, present: dict, active=None, auto: bool = True) -> Choice:
    """The profile for the machine on this bus, which speaks ``protocol``: one of your own made for it (most of
    its own messages are here, ``present`` as ``profiles.present_pgns`` makes it), else the generic one, which Auto
    then fills in. One made for another machine doesn't stay: its names would sit on the wrong values. With
    ``auto`` off the profile is pinned: it's only spoken about."""
    here, own = profile_match.presence(active, present) if active is not None else (0, 0)
    stranger = own >= profile_match.MIN_MATCHED and here < profile_match.STRANGER * own
    if not auto:
        return Choice(None, f"{active.name} is pinned, but it's for another machine ({here} of its {own} messages are "
                            "here). Profile > Auto picks one for each machine") if stranger else Choice()
    mine = [m for m in profile_match.similar(candidates, present)
            if m.share >= profile_match.GOOD_SHARE and not m.profile.by_auto and not m.profile.builtin]
    if mine:
        p = mine[0].profile
        return Choice() if active is not None and p.id == active.id else \
            Choice(p.id, f"Using {p.name}: it was made for this machine")
    generic = profiles.GENERIC[protocol]
    if stranger:
        return Choice(generic, f"{active.name} is for another machine ({here} of its {own} messages are here): "
                               "not used")
    if active is None or active.protocol != protocol and active.id != generic:
        return Choice(generic)
    return Choice()


# --- editing the list ----------------------------------------------------------------------------
def built_on(p) -> list[str]:
    """The names of the profiles that build on this one."""
    return [str(d.get("name") or "?") for _path, d in _docs() if d.get("extends") == p.id]


def why_not_removed(p) -> str:
    """Why this profile can't be deleted, in words; "" when it can."""
    if not labeling.is_editable(p):
        return f"{p.name} comes with the app or a plugin: it can be hidden, not deleted."
    users = built_on(p)
    if users:
        return f"{', '.join(users[:3])} {'is' if len(users) == 1 else 'are'} built on it: delete that first."
    return ""


def remove(p) -> bool:
    """Take a profile of your own off the list. Its file goes to ``older/``, so it can be brought back."""
    if why_not_removed(p):
        return False
    tidy([labeling.path_for(p.id)])
    order, disabled = profiles.list_prefs()
    if p.id in order or p.id in disabled:
        profiles.save_list_prefs([i for i in order if i != p.id], disabled - {p.id})
    return True


def rename(p, name: str) -> bool:
    """Give a profile of your own another name. One Auto made keeps it when Auto runs again."""
    if not labeling.is_editable(p) or not name.strip():
        return False
    doc = labeling.read_doc(p.id)
    doc["name"] = name.strip()
    if isinstance(doc.get("auto"), dict):
        doc["auto"]["renamed"] = True
    labeling.write_doc(p.id, doc)
    return True


def move(found: list, pid: str, by: int) -> bool:
    """Move a profile up (-1) or down (1) the list, hidden ones included. False at an end."""
    ids = [p.id for p in profiles.arrange(found, include_disabled=True)]
    if pid not in ids:
        return False
    i = ids.index(pid)
    if not 0 <= i + by < len(ids):
        return False
    ids.insert(i + by, ids.pop(i))
    profiles.save_list_prefs(ids, profiles.list_prefs()[1])
    return True


def hide(pid: str, on: bool = True):
    """Leave a profile out of the list to pick from (and out of matching), or bring it back."""
    order, disabled = profiles.list_prefs()
    profiles.save_list_prefs(order, disabled | {pid} if on else disabled - {pid})
