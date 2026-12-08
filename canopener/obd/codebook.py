"""The generic trouble-code book: every SAE J2012 code's title, and for each one an explanation,
its usual causes (with how likely each is) and symptoms, the way a consumer scan tool's code help
reads.

The data is obdex (https://github.com/foerbsnavi/obdex), an open database whose 9,533 generic
codes (P0, P2, P3, B0, C0, U0, U3) were each rewritten in its authors' own words from public
regulations, manufacturer bulletins and service documents, with the sources listed. obdex's data
is CC0-1.0 (public domain dedication). ``scripts/gen_obdex.py`` builds the two files in
``obd/data/``: the titles (small, loaded on first use) and the help (loaded only when asked for).

Generic codes only: a maker's own codes (P1xxx, B1xxx, C1xxx, U1xxx ...) mean different things
per maker and are left to a vehicle library or plugin. Some generic numbers are also used by one
maker in its own sense (GM's C0035-C0050 wheel speed circuits, say); obdex's text says so where
it knows.
"""

import gzip
import json
import os
import threading
from dataclasses import dataclass, field

_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
TITLES_FILE = os.path.join(_DIR, "obdex-titles.json.gz")
HELP_FILE = os.path.join(_DIR, "obdex.json.gz")
SOURCE = "obdex (github.com/foerbsnavi/obdex), CC0-1.0"
LIKELIHOOD = {3: "likely", 2: "possible", 1: "less likely", 0: ""}

_lock = threading.Lock()
_titles: dict | None = None
_flags: list[str] = []
_help: dict | None = None


def _read(path: str) -> dict:
    try:
        with gzip.open(path, "rb") as f:
            return json.loads(f.read().decode("utf-8"))
    except (OSError, ValueError):
        return {"codes": {}}


def _load_titles() -> dict:
    global _titles, _flags
    if _titles is None:
        with _lock:
            if _titles is None:
                doc = _read(TITLES_FILE)
                _flags = list(doc.get("flags") or [])
                _titles = doc.get("codes") or {}
    return _titles


def titles() -> dict[str, str]:
    """Every code -> its title."""
    return {k: v[0] for k, v in _load_titles().items()}


def title(code: str) -> str:
    """The code's title ('' when the book doesn't have it)."""
    e = _load_titles().get(code.strip().upper()[:5])
    return e[0] if e else ""


def flags(code: str) -> set[str]:
    """What the book says about the code: 'mil' (lights the check-engine light), 'emissions_relevant',
    'drive_cycle_required' (needs a drive to confirm a repair), 'limp_mode_possible'."""
    e = _load_titles().get(code.strip().upper()[:5])
    return {name for i, name in enumerate(_flags) if e and e[1] & (1 << i)}


def warm():
    """Read the titles now (on a worker thread, so the first code list doesn't wait for it)."""
    _load_titles()


@dataclass
class CodeHelp:
    code: str
    title: str
    description: str = ""
    causes: list[tuple[str, str]] = field(default_factory=list)     # (cause, "likely" / "possible" ...)
    symptoms: list[str] = field(default_factory=list)
    flags: set[str] = field(default_factory=set)
    related: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    reviewed: str = ""

    def lines(self, width: int | None = None) -> list[str]:
        """Plain text for a report or the CLI."""
        out = [f"{self.code}  {self.title}"]
        if self.description:
            out += ["", self.description]
        if self.causes:
            out += ["", "Common causes:"] + [f"  - {c}" + (f" ({how})" if how else "") for c, how in self.causes]
        if self.symptoms:
            out += ["", "What you may notice:"] + [f"  - {s}" for s in self.symptoms]
        if self.related:
            out += ["", "Related codes: " + ", ".join(self.related)]
        out += ["", f"Source: {SOURCE}" + (f", reviewed {self.reviewed}" if self.reviewed else "")]
        out += [f"  {u}" for u in self.sources]
        if not width:
            return out
        import textwrap
        wrapped = []
        for line in out:
            lead = len(line) - len(line.lstrip(" -"))
            wrapped += textwrap.wrap(line, width, subsequent_indent=" " * lead, break_on_hyphens=False) or [""]
        return wrapped


def help_for(code: str) -> CodeHelp | None:
    """The full entry for a generic code, or None when the book doesn't have it. The first call
    reads the help file (a few MB, about a tenth of a second on a PC)."""
    global _help
    code = code.strip().upper()[:5]
    t = title(code)
    if not t:
        return None
    if _help is None:
        with _lock:
            if _help is None:
                _help = _read(HELP_FILE).get("codes") or {}
    e = _help.get(code) or ["", [], [], [], [], ""]
    desc, causes, symptoms, related, sources, reviewed = (list(e) + [""] * 6)[:6]
    causes = sorted(causes or [], key=lambda c: -c[1])
    return CodeHelp(code, t, desc or "", [(c, LIKELIHOOD.get(n, "")) for c, n in causes], list(symptoms or []),
                    flags(code), list(related or []), list(sources or []), reviewed or "")
