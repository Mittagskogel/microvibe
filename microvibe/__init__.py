"""microvibe — how much power are your Hermes agents burning?

This package is the standalone Hermes plugin build of microvibe: a curses
monitor that turns Hermes' own token accounting (`state.db`) into running
microwaves (1 microwave ≈ 1 kW).

Run it with ``python3 -m microvibe`` (see ``microvibe.cli``); everything the
plugin loader needs lives in the repo-root ``__init__.py``, which stays free
of third-party imports so it can be probed by ``hermes plugins validate``.
"""

__version__ = "0.1.0"
