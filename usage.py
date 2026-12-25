#!/usr/bin/env python3
"""Poll Hermes' state.db and convert usage deltas into per-group power.

Groups are (agent_source, model) pairs, e.g. ('mattermost',
'RCP-AIaaS/zai-org/GLM-5.3-Flash') or ('subagent',
'RCP-AIaaS/moonshotai/Kimi-K3.1-Pro').

The poller emits:
  events : [('poof', group), ('unplug', group), ('resume', group)]
  state  : {group: {'kw_marginal', 'kw_reserved', 'microwaves', 'active',
                    'sessions', 'tdp_w', 'provider_label'}}

It also keeps a per-session detail view for the TUI outlet rack:

  poller.agents : [{'session_id', 'source', 'model', 'title', 'blurb',
                    'kw', 'microwaves', 'active', 'color_key', 'children'}]

one entry per top-level (non-subagent) session active in the last day,
most-recently-active first, with its subagent sessions nested under
'children'.  Both views come from the same polling passes.
"""
import math
import os
import sqlite3
import time
from collections import defaultdict, deque

TITLE_MAX = 28   # chars of a session title shown on an outlet card
BLURB_MAX = 42   # chars of last-activity text shown under it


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

        self.current_model = {}
        self.started_at = None
        self.last_totals = {}          # (sid, model) -> (in,out,cr,rt)
        self.gpu_hist = defaultdict(deque)   # group -> [(ts, gpu_s)]
        self.gpu_hist_sid = defaultdict(deque)  # (sid, model) -> [(ts, gpu_s)]
        self.last_active = {}          # group -> ts
        self.plugged = {}              # group -> True while we have boxes out
        self.state = {}                # group -> dict (see module docstring)
        self.source_of = {}            # sid -> source
        self.agents = []               # per-session detail (see module docstring)

    # ------------------------------------------------------------------ poll
    def poll(self, now=None):
        now = now if now is not None else time.time()
        events = []

        # 1. sessions in play: started in the last day, active in the last day
        #    (a long-lived chat still counts while it talks), or subagents
        #    still open.  Strictly a superset of the old started_at-only cut,
        #    so nothing that used to show in state[] disappears.
        rows = self.con.execute(
            "SELECT id, source, model, session_key, title, last_activity_at,"
            " last_activity_description, started_at, ended_at,"
            " parent_session_id"
            " FROM sessions"
            " WHERE started_at > ?"
            "    OR COALESCE(last_activity_at, started_at) > ?"
            "    OR (source = 'subagent' AND ended_at IS NULL)",
            (now - self.history_s, now - self.history_s)).fetchall()
        sid_source = {}
        sid_parent = {}             # sid -> parent_session_id
        open_by_group = defaultdict(int)
        session_model = {}
        sid_row = {}                # sid -> row (title/blurb/activity)
        agent_sids = []
        child_sids = []
        open_sids = set()
        for r in rows:
            sid = r["id"]
            model = r["model"] or "unknown"
            source = r["source"] or "?"
            sid_source[sid] = source
            sid_parent[sid] = r["parent_session_id"]
            session_model[sid] = model
            sid_row[sid] = r
            if r["ended_at"] is None:
                open_sids.add(sid)
            if source == "subagent":
                child_sids.append(sid)
            else:
                agent_sids.append(sid)
        previous_sources = self.source_of
        self.source_of = sid_source

        # resolve every subagent to the top-level agent that owns it by
        # walking the parent chain (a subagent may spawn subagents)
        def root_agent(sid):
            seen = set()
            while sid and sid not in seen:
                seen.add(sid)
                if sid_source.get(sid, "subagent") != "subagent":
                    return sid
                sid = sid_parent.get(sid)
            return None             # broken chain: parent row not in window

        agent_of = {sid: root_agent(sid) for sid in child_sids}

        # build subagent group -> parent source mapping (one level, as before:
        # a subagent parented by another subagent keeps parent_source
        # 'subagent'; only the agents tree walks the full chain)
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
                    # Never replay an old session entering the query window.
                    # New models in a session already observed are live usage.
                    if self.started_at is None or (
                            sid not in previous_sources and
                            (sid_row[sid]["started_at"] or 0) < self.started_at):
                        continue
                    prev = (0, 0, 0, 0)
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
                self.gpu_hist_sid[(sid, model)].append((now, gpu_s))
                self.last_active[group] = now

        # 3. prune the sliding window
        cutoff = now - self.window_s
        for dq in self.gpu_hist.values():
            while dq and dq[0][0] < cutoff:
                dq.popleft()
        for dq in self.gpu_hist_sid.values():
            while dq and dq[0][0] < cutoff:
                dq.popleft()

        if self.started_at is None:
            self.started_at = now

        buckets = defaultdict(list)     # sid -> [(model, gpu_s in window)]
        for (sid, model), dq in self.gpu_hist_sid.items():
            tot = sum(g for _, g in dq)
            if tot:
                buckets[sid].append((model, tot))
        # Match the session card's dominant model, including during idle grace.
        for sid in open_sids:
            if buckets.get(sid):
                self.current_model[sid] = max(buckets[sid], key=lambda item: item[1])[0]
            model = self.current_model.get(sid, session_model[sid])
            open_by_group[(sid_source[sid], model)] += 1

        # 4. per-group state + events
        new_state = {}
        for group in set(self.gpu_hist) | set(open_by_group):
            tdp, pue, plabel = self.power.provider_spec(group[1])
            u = sum(g for _, g in self.gpu_hist.get(group, ())) / self.window_s
            idle_for = now - self.last_active.get(group, -1e18)
            active = (open_by_group.get(group, 0) > 0
                      and (u >= self.min_activity or idle_for < self.idle_timeout_s))
            kw_marginal, kw_reserved, microwaves = self._power_fields(
                u, tdp, pue, active)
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

        self.agents = self._build_agents(
            agent_sids, child_sids, agent_of, sid_row, buckets, open_sids)
        return events, new_state

    # ------------------------------------------------------------ agents tree
    def _power_fields(self, u, tdp, pue, active):
        """(kw_marginal, kw_reserved, microwaves) for GPU-equivalent load `u`.

        The one formula, shared by state[group] and the per-session cards, so
        the outlet rack can never drift from the physics in state[].
        """
        kw_marginal = u * tdp * pue / 1000.0
        gpus_reserved = int(math.ceil(u)) if u >= self.min_activity else 0
        kw_reserved = gpus_reserved * tdp * pue / 1000.0
        microwaves = int(math.ceil(kw_reserved)) if kw_reserved > 0 else 0
        if active and microwaves < 1:
            microwaves = 1           # keep-alive: recently-active agent stays on
        return kw_marginal, kw_reserved, microwaves if active else 0

    def _session_card(self, sid, sid_row, buckets, open_sids):
        """One agent/child row: title, blurb, power, from cached poll data."""
        r = sid_row[sid]
        source = r["source"] or "?"
        title = (r["title"] or "").strip()
        if not title:
            title = r["session_key"] or sid
        blurb = (r["last_activity_description"] or "").strip()
        active = sid in open_sids
        # a session can bill under several models (a mid-session model switch):
        # each (sid, model) bucket keeps its own rates, then the kW add up
        kw = 0.0
        microwaves = 0
        top_model, top_gpu_s = None, 0.0
        for model, gpu_s in buckets.get(sid, ()):
            tdp, pue, _ = self.power.provider_spec(model)
            kw_b, _, mw_b = self._power_fields(
                gpu_s / self.window_s, tdp, pue, active)
            kw += kw_b
            microwaves += mw_b
            if gpu_s > top_gpu_s:
                top_model, top_gpu_s = model, gpu_s
        # `model` names the model carrying the load right now (what the TUI
        # colors and anchors a cable on); sessions.model is only a fallback,
        # since it records the model at session start and goes stale on switch
        return {
            "session_id": sid,
            "source": source,
            "model": top_model or self.current_model.get(sid) or r["model"] or "unknown",
            "title": title[:TITLE_MAX],
            "blurb": blurb[:BLURB_MAX],
            "kw": kw,
            "microwaves": microwaves,
            "active": active,
            "color_key": source,
            "children": [],
        }

    def _child_card(self, sid, sid_row, buckets, open_sids):
        """A subagent row: same shape as an agent card minus 'children'."""
        card = self._session_card(sid, sid_row, buckets, open_sids)
        del card["children"]
        return card

    def _build_agents(self, agent_sids, child_sids, agent_of, sid_row,
                      buckets, open_sids):
        """Top-level agents with their subagent children, freshest first."""
        def fresh(sid):
            r = sid_row[sid]
            return r["last_activity_at"] or r["started_at"] or 0.0

        agents = [self._session_card(sid, sid_row, buckets, open_sids)
                  for sid in agent_sids]
        by_sid = {c["session_id"]: c for c in agents}

        orphans = []
        for sid in child_sids:
            child = self._child_card(sid, sid_row, buckets, open_sids)
            owner = by_sid.get(agent_of.get(sid))
            if owner is None:
                orphans.append(child)
            else:
                owner["children"].append(child)
        for c in agents:
            c["children"].sort(key=lambda ch: fresh(ch["session_id"]),
                               reverse=True)

        # Do not associate missing parents with unrelated sessions.
        for child in orphans:
            child["children"] = []
        agents.extend(orphans)
        agents.sort(key=lambda c: fresh(c["session_id"]), reverse=True)
        return agents


class FakePoller:
    """Scripted poller for --selftest: no database, deterministic drama."""

    def __init__(self, window_s=20.0):
        self.window_s = window_s
        self.script = []          # [(t, events, state)]
        self.fired = 0
        self.state = {}
        self.agents = []          # no DB: the TUI draws its own fake cards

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
