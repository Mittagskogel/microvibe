"""microvibe — Hermes plugin entry point.

The plugin is a standalone power monitor: tier 1 packaging registers nothing
(tools and hooks are deliberately empty), so ``register()`` is a no-op and
the interesting code lives in the ``microvibe`` package next door, run as
``python3 -m microvibe``. Keeping this module stdlib-only matters: the
loader imports it, and ``hermes plugins validate`` probes it in a bare
interpreter.
"""


def register(ctx):
    """No capabilities yet — a standalone plugin that ships a TUI."""
    return None
