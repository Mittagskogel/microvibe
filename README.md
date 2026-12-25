# microvibe ⚡☢

Quirky ASCII monitor for how much power your Hermes agents are consuming,
measured in **running microwaves** (1 microwave ≈ 1 kW wall power ≈ 1
serving GPU).

<img width="2866" height="1691" alt="microvibe" src="https://github.com/user-attachments/assets/64982a35-8e98-4b2b-a6fe-65a272b28bfc" />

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

From the repository root, install PyYAML in your Python environment and run the monitor.


```bash
python3 -m pip install -r requirements.txt
python3 tui.py        # q quits
python3 tui.py --selftest   # scripted demo, no DB
```

## How the power estimate works

Data comes from Hermes' own bookkeeping in `~/.hermes/state.db`:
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
factors. Edit `models.yaml` as data lands — no code
changes needed. Only usage recorded in `state.db` contributes to the estimate.

## Files

| file         | role                                              |
|--------------|---------------------------------------------------|
| `tui.py`     | physics + curses rendering (`--selftest` mode)    |
| `usage.py`   | read-only state.db polling → per-group power      |
| `power.py`   | energy model (GPU-seconds, PUE, kW)               |
| `models.yaml`| all editable hardware/model constants             |

## Sharing your screen

Live mode can show recent session titles, session keys or IDs, and activity
descriptions, including completed sessions. Run `python3 tui.py --privacy`
to replace session labels with numbered agents and hide descriptions.
Numbers last until you quit. Model names, activity and power may still be visible.
Use `python3 tui.py --selftest` for a synthetic demo without reading the database.
