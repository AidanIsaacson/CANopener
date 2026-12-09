#!/usr/bin/env python3
"""Check CANopener's OBDb reader (``canopener/core/obdb.py``) against an OBDb model's own test cases.

Each OBDb vehicle repository (github.com/OBDb/<Make-Model>) keeps recorded answers with the values
they must decode to, per model year: ``tests/test_cases/<year>/commands/<command id>.yaml``, each
``response`` being an adapter's printout of the answer frames (header, then the bytes). This reads
the model's signalset for that year, decodes every response with CANopener's code and compares::

    python scripts/obdb_conformance.py ~/src/OBDb/Toyota-Sienna [~/src/OBDb/Subaru-Impreza ...]

Needs PyYAML (``pip install pyyaml``); the app itself doesn't. Prints each mismatch and a summary
per model; exits 1 if anything decoded differently.
"""

import argparse
import math
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from canopener.core import obdb  # noqa: E402
from canopener.obd.isotp import IsoTpReassembler  # noqa: E402

HEX = re.compile(r"^[0-9A-Fa-f]+$")


def frames(response: str, extended: bool) -> list[tuple[int, bytes]]:
    """The answer frames in an adapter printout: [(CAN ID, data)]. Lines that aren't frames
    (OK, NO DATA, a prompt) are skipped."""
    out = []
    for line in str(response).splitlines():
        text = line.replace(" ", "").strip()
        if not text or not HEX.match(text):
            continue
        width = 8 if extended else 3
        if len(text) <= width or (len(text) - width) % 2:
            continue
        out.append((int(text[:width], 16), bytes.fromhex(text[width:])))
    return out


def answer(cmd: obdb.Command, response: str) -> bytes | None:
    """The command's answer, reassembled from the frames on its answer ID (the last one, when the
    printout holds several, as OBDb's own tests take it)."""
    reasm, last = IsoTpReassembler(), None
    for can_id, data in frames(response, cmd.target.extended):
        if can_id != cmd.target.response_id:
            continue
        if cmd.target.rx_address is not None:
            if not data or data[0] != cmd.target.rx_address:
                continue
            data = data[1:]
        done = reasm.feed(can_id, data)
        if done is not None and done[1] and done[1][:len(cmd.echo)] == cmd.echo:
            last = done[1]
    return last


def same(want, got) -> bool:
    if want is None or got is None:
        return want is got
    if isinstance(want, (int, float)) and isinstance(got, (int, float)):
        return math.isclose(float(want), float(got), rel_tol=1e-4, abs_tol=1e-3)
    return str(want) == str(got)


def check_repo(repo: str, verbose: bool = False) -> dict:
    import yaml
    v3 = os.path.join(repo, "signalsets", "v3")
    cases_dir = os.path.join(repo, "tests", "test_cases")
    stats = {"values": 0, "ok": 0, "bad": 0, "no_command": 0, "no_answer": 0, "unknown_signal": 0}
    for year_name in sorted(os.listdir(cases_dir)):
        if not year_name.isdigit():
            continue
        year = int(year_name)
        sigset = obdb.load(v3, year)
        by_id = {c.id: c for c in sigset.commands}
        folder = os.path.join(cases_dir, year_name, "commands")
        if not os.path.isdir(folder):
            continue
        for name in sorted(os.listdir(folder)):
            with open(os.path.join(folder, name), encoding="utf-8") as f:
                doc = yaml.safe_load(f) or {}
            cid = str(doc.get("command_id") or name[:-5]).upper()
            cmd = by_id.get(cid)
            for case in doc.get("test_cases") or []:
                want = case.get("expected_values") or {}
                if cmd is None:
                    stats["no_command"] += len(want)
                    continue
                data = answer(cmd, case.get("response", ""))
                if data is None:
                    stats["no_answer"] += len(want)
                    if verbose:
                        print(f"  {year} {cid}: no answer found in {case.get('response')!r}")
                    continue
                got = {s.id: v for s, v in cmd.values(data)}
                for sid, w in want.items():
                    stats["values"] += 1
                    if sid not in got:
                        stats["unknown_signal"] += 1
                        if verbose:
                            print(f"  {year} {cid}: {sid} isn't one of this command's signals")
                        continue
                    if same(w, got[sid]):
                        stats["ok"] += 1
                    else:
                        stats["bad"] += 1
                        print(f"  {year} {cid} {sid}: expected {w!r}, CANopener decoded {got[sid]!r}")
    return stats


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("repos", nargs="+", help="OBDb vehicle repository checkouts")
    ap.add_argument("-v", "--verbose", action="store_true", help="also list answers that couldn't be found")
    a = ap.parse_args(argv)
    failed = False
    for repo in a.repos:
        print(f"{os.path.basename(os.path.abspath(repo))}:")
        s = check_repo(repo, a.verbose)
        print(f"  {s['ok']}/{s['values']} values decoded as OBDb's tests expect, {s['bad']} differently, "
              f"{s['unknown_signal']} signals not in the signalset; skipped: {s['no_command']} values of commands "
              f"not in it (OBDb's generic ones), {s['no_answer']} with no answer found")
        failed = failed or s["bad"] > 0
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
