"""Where microvibe looks for Hermes' files.

Hermes keeps its state under ``$HERMES_HOME`` when that is set and under
``~/.hermes`` otherwise; every path microvibe assumes goes through here so a
relocated home (profiles, containers, tests) just works.
"""
import os
from pathlib import Path


def hermes_home():
    """The Hermes data directory: ``$HERMES_HOME``, else ``~/.hermes``."""
    return Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))


def expand_path(path):
    """Expand a leading ``~`` in a user-supplied path (as ``--db`` always did)."""
    return Path(os.path.expanduser(str(path)))


def state_db_path():
    """Default location of the SQLite bookkeeping database."""
    return hermes_home() / "state.db"
