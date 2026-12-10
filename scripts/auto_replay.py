#!/usr/bin/env python3
"""Run Auto (core.auto) against recorded machines: each capture folder (or candump log) given is
replayed into a Session, its nodes answer what they answered in the recording
(sim.replay), and Auto's report is printed. For checking Auto against every machine we've
logged, without the machine:

    scripts/auto_replay.py ~/captures/*/            # the summary line of each
    scripts/auto_replay.py -v CAPTURE              # the whole report
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from canopener.can.logfile import read_log  # noqa: E402
from canopener.core import auto  # noqa: E402
from canopener.core.session import Session  # noqa: E402
from canopener.sim.replay import ReplayMachine  # noqa: E402


def run(path: str, secs: float, listen_only: bool, verbose: bool, answers: bool = False) -> auto.Machine:
    log = os.path.join(path, "capture.log") if os.path.isdir(path) else path
    machine = ReplayMachine(read_log(log))
    backend = machine.backend()
    if listen_only:
        backend.can_transmit = False
    session = Session(backend)
    session.start()
    try:
        machine.feed_into(session, secs, answers)
        scan = auto.AutoScan(session, listen=0.0, sdo_timeout=0.15)
        result = scan.run()
    finally:
        session.stop()
    print(f"{os.path.basename(os.path.normpath(path))}: {result.summary()}"
          f"  [{len(backend.sent)} frame(s) sent, {'complete' if result.complete else '; '.join(result.gaps)}]")
    if verbose:
        print("\n".join("    " + x for x in result.report_lines()))
    return result


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("captures", nargs="+")
    ap.add_argument("-s", "--secs", type=float, default=5.0, help="seconds of traffic to replay first")
    ap.add_argument("-l", "--listen-only", action="store_true")
    ap.add_argument("-a", "--answers", action="store_true",
                    help="replay the nodes' SDO answers too (a machine with no heartbeats, whose display reads them)")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    for p in a.captures:
        run(p, a.secs, a.listen_only, a.verbose, a.answers)
    return 0


if __name__ == "__main__":
    sys.exit(main())
