#!/usr/bin/env python3
"""Poll Hermes' state.db and convert usage deltas into per-group power.

Groups are (agent_source, model) pairs, e.g. ('mattermost',
'RCP-AIaaS/zai-org/GLM-5.3-Flash') or ('subagent',
'RCP-AIaaS/moonshotai/Kimi-K3.1-Pro').

The poller emits:
  events : [('poof', group), ('unplug', group), ('resume', group)]
  state  : {group: {'kw_marginal', 'kw_reserved', 'microwaves', 'active',
                    'sessions', 'tdp_w', 'provider_label'}}
"""
import math
import os
import sqlite3
import time
from collections import defaultdict, deque


class UsagePoller:
    def __init__(self, db_path, power, window_s=20.0, idle_timeout_s=90.0,
                 history_s=86400.0, min_activity=0.02):
        self.db_path = os.path.expanduser(db_path)
        self.power = power
        self.window_s = window_s
        self.idle_timeout_s = idle_timeout_s
        self.history_s = history_s
        self.min_activity = min_activity  # GPU-equivalents considered "on"

        self.con = sqlite3.connect("file:%s?mode=ro" % self.db_path, uri=True)
        self.con.row_factory = sqlite3.Row

        self.last_totals = {}          # (sid, model) -> (in,out,cr,rt)
        self.gpu_hist = defaultdict(deque)   # group -> [(ts, gpu_s)]
        self.last_active = {}          # group -> ts
        self.plugged = {}              # group -> True while we have boxes out
        self.state = {}                # group -> dict (see module docstring)
        self.source_of = {}            # sid -> source
        self.open_sids = set()         # sids without ended_at

    # ------------------------------------------------------------------ poll
    def poll(self, now=None):
        now = now if now is not None else time.time()
        events = []

        # 1. sessions seen in the last day
        rows = self.con.execute(
            "SELECT id, source, model, started_at, ended_at, parent_session_id "
            "FROM sessions WHERE started_at > ?", (now - self.history_s,)).fetchall()
        sid_source = {}
        sid_parent = {}             # sid -> parent_session_id
        open_by_group = defaultdict(int)
        session_model = {}
        for r in rows:
            sid = r["id"]
            model = r["model"] or "unknown"
            sid_source[sid] = r["source"] or "?"
            sid_parent[sid] = r["parent_session_id"]
            session_model[sid] = model
            if r["ended_at"] is None:
                group = (r["source"] or "?", model)
                open_by_group[group] += 1
        self.source_of = sid_source
        # build subagent group -> parent source mapping
        self.parent_source_of = {}
        for sid, source in sid_source.items():
            if source != "subagent":
                continue
            pid = sid_parent.get(sid)
            if pid and pid in sid_source:
                self.parent_source_of[(source, session_model[sid])] = sid_source[pid]

        # 2. usage totals for those sessions, aggregated per (sid, model)
        if session_model:
            marks = ",".join("?" * len(session_model))
            rows = self.con.execute(
                "SELECT session_id, model,"
                " SUM(input_tokens) i, SUM(output_tokens) o,"
                " SUM(cache_read_tokens) c, SUM(reasoning_tokens) r"
                " FROM session_model_usage WHERE session_id IN (%s)"
                " GROUP BY session_id, model" % marks,
                tuple(session_model)).fetchall()
            agg = defaultdict(lambda: [0, 0, 0, 0])
            for r in rows:
                a = agg[(r["session_id"], r["model"] or "unknown")]
                a[0] += r["i"] or 0
                a[1] += r["o"] or 0
                a[2] += r["c"] or 0
                a[3] += r["r"] or 0
            for (sid, model), cur in agg.items():
                prev = self.last_totals.get((sid, model))
                self.last_totals[(sid, model)] = tuple(cur)
                if prev is None:
                    continue  # baseline only; historical tokens are not a burst
                d_in = max(0, cur[0] - prev[0])
                d_out = max(0, cur[1] - prev[1])
                d_cr = max(0, cur[2] - prev[2])
                d_rt = max(0, cur[3] - prev[3])
                if d_in + d_out + d_cr + d_rt == 0:
                    continue
                gpu_s = self.power.gpu_seconds(model, d_out, d_rt, d_in, d_cr)
                source = sid_source.get(sid, "?")
                group = (source, model)
                self.gpu_hist[group].append((now, gpu_s))
                self.last_active[group] = now

        # 3. prune the sliding window
        for group, dq in self.gpu_hist.items():
            cutoff = now - self.window_s
            while dq and dq[0][0] < cutoff:
                dq.popleft()

        # 4. per-group state + events
        new_state = {}
        for group in set(self.gpu_hist) | set(open_by_group):
            tdp, pue, plabel = self.power.provider_spec(group[1])
            u = sum(g for _, g in self.gpu_hist.get(group, ())) / self.window_s
            kw_marginal = u * tdp * pue / 1000.0
            gpus_reserved = int(math.ceil(u)) if u >= self.min_activity else 0
            kw_reserved = gpus_reserved * tdp * pue / 1000.0
            microwaves = int(math.ceil(kw_reserved)) if kw_reserved > 0 else 0
            idle_for = now - self.last_active.get(group, -1e18)
            active = (open_by_group.get(group, 0) > 0
                      and (u >= self.min_activity or idle_for < self.idle_timeout_s))
            if active and microwaves < 1:
                microwaves = 1  # keep-alive: recently-active agent stays plugged in
            new_state[group] = {
                "kw_marginal": kw_marginal,
                "kw_reserved": kw_reserved,
                "microwaves": microwaves if active else 0,
                "active": active,
                "sessions": open_by_group.get(group, 0),
                "tdp_w": tdp,
                "provider_label": plabel,
                "parent_source": self.parent_source_of.get(group),
            }
            was_plugged = self.plugged.get(group, False)
            if open_by_group.get(group, 0) == 0 and was_plugged:
                events.append(("poof", group))
                self.plugged[group] = False
            elif not active and was_plugged:
                events.append(("unplug", group))
                self.plugged[group] = False
            elif active and not was_plugged:
                events.append(("resume", group))
                self.plugged[group] = True
        self.state = new_state
        return events, new_state


class FakePoller:
    """Scripted poller for --selftest: no database, deterministic drama."""

    def __init__(self, window_s=20.0):
        self.window_s = window_s
        self.script = []          # [(t, events, state)]
        self.fired = 0
        self.state = {}

    def add(self, t, events, state):
        self.script.append((t, events, state))

    def poll(self, now=None):
        while self.fired < len(self.script) and self.script[self.fired][0] <= now:
            _, events, state = self.script[self.fired]
            self.fired += 1
            self.state = state
            if events:
                return events, state
        return [], self.state
