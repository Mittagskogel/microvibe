"""Command line entry point: ``python3 -m microvibe [--selftest]``."""
import argparse
import sys

from .paths import state_db_path
from .power import PowerModel
from .tui import Sim, curses_main, selftest


def build_parser():
    ap = argparse.ArgumentParser(
        description="microvibe — a power monitor for your Hermes agents")
    ap.add_argument("--db", default=str(state_db_path()),
                    help="state.db path (default: $HERMES_HOME/state.db)")
    ap.add_argument("--config", default=None, help="models.yaml path")
    ap.add_argument("--privacy", action="store_true",
                    help="hide session titles, identifiers and activity text")
    ap.add_argument("--selftest", action="store_true")
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)

    if args.selftest:
        return selftest(args)

    try:
        import curses
    except ImportError:
        print("microvibe: curses is not available in this Python; "
              "run --selftest for the scripted demo", file=sys.stderr)
        return 2

    from .usage import UsagePoller

    power = PowerModel(args.config)
    poller = UsagePoller(args.db, power,
                         window_s=power.cfg.get("activity_window_s", 20.0),
                         idle_timeout_s=power.cfg.get("idle_timeout_s", 90.0))
    sim = Sim()
    curses.wrapper(curses_main, sim, poller, args.privacy)
    return 0


if __name__ == "__main__":
    sys.exit(main())
