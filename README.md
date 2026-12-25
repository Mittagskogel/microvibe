# microvibe ⚡☢

Quirky ASCII monitor for how much power your Hermes agents are consuming,
measured in **running microwaves** (1 microwave ≈ 1 kW wall power ≈ 1
serving GPU).

Solid-body (box2D-lite) physics: microwaves drop in from the top when an
agent's load spins up, bounce, stack, and dangle catenary cables to an
outlet rack on the right. The rack lists one line per working **agent**
(`⚡title  kW T`), a dim blurb underneath saying what it is up to, and
each **subagent** indented below its parent on a `└` branch with its own
blurb; a dotted rule separates agents. When an agent finishes, its
microwaves poof into particles. A recently-active agent keeps one
keep-alive microwave for `idle_timeout_s`, then unplugs. Only *live* token
flow counts — historical usage is baseline, never replayed, so a freshly
opened display starts empty and fills as agents work.

## Watch it

```bash
git clone https://github.com/Mittagskogel/microvibe && cd microvibe
python3 -m pip install -r requirements.txt
python3 -m microvibe             # q quits
python3 -m microvibe --selftest  # scripted demo, no DB
```

`python3 -m microvibe` reads `$HERMES_HOME/state.db` by default
(`~/.hermes/state.db` when `HERMES_HOME` is unset); point it elsewhere with
`--db PATH`, and swap the hardware constants with `--config path/to/models.yaml`.
`--selftest` prints seeded, byte-identical plain-text frames and exits 0, so it
works over `ssh -T` with no TTY and no database.

## Install as a plugin

```bash
hermes plugins install Mittagskogel/microvibe
```

The repo root is the plugin directory: `plugin.yaml` (manifest v2, `kind:
standalone`) plus `__init__.py`, whose `register()` is deliberately a no-op —
this is tier 1, so microvibe declares no tools, hooks or middleware and adds
nothing to the agent's context. Installing only puts the code where Hermes can
find it; run the monitor itself with `python3 -m microvibe` from the checkout
(or install the `microvibe/` package on your `PYTHONPATH`).

Check it the way the plugin catalog does:

```bash
hermes plugins validate .
```

## How the power estimate works

Data comes from Hermes' own bookkeeping in `$HERMES_HOME/state.db`
(`~/.hermes/state.db` by default):
`session_model_usage` (token deltas per session/model, polled every 2 s)
and `sessions.started_at/ended_at` (agent on/off events). Power state is
keyed by `(agent_source, model)` pairs — `cli`, `subagent`, `cron`,
… — while the outlet rack is laid out from the poller's `agents` list
(one card per live session, subagents nested under their parent).

Per model, from `models.yaml`:

```
decode  tok/s/GPU = 8 · mem_bw · mfu_mem / (active_params · bits_per_weight)
prefill tok/s/GPU = peak_flops · mfu_compute / (2 · total_params)
```

Each poll's token deltas are converted to **GPU-seconds**
(out + reasoning + 0.15·cache-read via decode rate; input via prefill
rate), giving GPU-equivalent utilization `u = GPU-s / wall-s` over a
sliding 20 s window. With facility PUE applied:

- **marginal kW** = `u · GPU TDP · PUE` — true marginal wall draw (header)
- **reserved kW** = `ceil(u) · GPU TDP · PUE` — capacity the pool keeps warm
- **microwaves** = `ceil(reserved kW)`, min 1 while recently active

## Hardware (user-provided 2026-12-14)

| provider        | GPU                 | TDP (assumed cap) | PUE  |
|-----------------|---------------------|-------------------|------|
| riken           | GB200 NVL4 (B200)   | 1200 W            | 2.0  |
| cscs_inference  | GH200 (H100-class)  | 600 W             | 1.2  |
| swissai (RCP)   | Blackwell, unknown  | 1200 W (guess)    | 1.2 (guess) |

Refs: https://github.com/RIKEN-RCCS/AI-for-Science-Supercomputer ,
https://docs.cscs.ch/services/inference/api/

⚠ **Still placeholders:** model parameter counts (`params_b`/`active_b`),
exact GPU TDP/bandwidth caps, swissai details, and the mfu_* utilization
factors. Edit `microvibe/models.yaml` (or pass `--config`) as data lands — no
code changes needed. Only usage recorded in `state.db` contributes to the estimate.

## Files

| file                     | role                                          |
|--------------------------|-----------------------------------------------|
| `plugin.yaml`            | Hermes plugin manifest (v2, `kind: standalone`)|
| `__init__.py`            | plugin `register()` — a no-op at tier 1       |
| `microvibe/__main__.py`  | `python3 -m microvibe` entry point            |
| `microvibe/cli.py`       | argparse: `--db`, `--config`, `--selftest`    |
| `microvibe/tui.py`       | physics + curses rendering (`--selftest` mode)|
| `microvibe/usage.py`     | read-only state.db polling → per-group power  |
| `microvibe/power.py`     | energy model (GPU-seconds, PUE, kW)           |
| `microvibe/paths.py`     | `HERMES_HOME`-aware path helpers              |
| `microvibe/models.yaml`  | all editable hardware/model constants         |

## Sharing your screen

Live mode can show recent session titles, session keys or IDs, and activity
descriptions, including completed sessions. Run `python3 -m microvibe --privacy`
to replace session labels with numbered agents and hide descriptions.
Numbers last until you quit. Model names, activity and power may still be visible.
Use `python3 -m microvibe --selftest` for a synthetic demo without reading the database.
