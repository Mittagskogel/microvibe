#!/usr/bin/env python3
"""Microwave Farm — quirky ASCII power monitor for your Hermes agents.

Every running agent group gets microwaves (1 microwave ≈ 1 serving GPU ≈
~1 kW) that drop in from the top, bounce, stack, and dangle cables to an
outlet rack grouped by agent and model. Agents finishing = poof.

Run:   python3 tui.py                 (reads ~/.hermes/state.db)
       python3 tui.py --selftest      (scripted demo, no DB needed)
Quit:  q
"""
import argparse
import math
import os
import random
import sys
import time
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import curses
except ImportError:  # selftest on curses-less machines
    curses = None

from power import PowerModel            # noqa: E402
from usage import UsagePoller, FakePoller  # noqa: E402

G = 34.0            # gravity, cells/s^2
BOX_W, BOX_H = 14.0, 6.0
PLATES = "-\\|/"
POOF_CHARS = "*+x°·o'"

MW_ART = (
    "┌────────────┐",
    "│            │",
    "│    {plate}      ▒│",
    "│            │",
    "│  ╧╧╧╧╧╧╧╧  │",
    "└────────────┘",
)


class Box:
    _n = 0

    def __init__(self, group, x, y, vx=0.0, vy=0.0):
        Box._n += 1
        self.id = Box._n
        self.group = group
        self.x = float(x)
        self.y = float(y)
        self.vx = float(vx)
        self.vy = float(vy)
        self.wobble = 0.0
        self.t = random.random() * 4.0
        self.settled = False
        self.snow_on_top = [0.0] * int(BOX_W)  # per-column snow on box top
        self.hot = False           # set by apply() from state

    @property
    def center(self):
        return (self.x + BOX_W / 2, self.y + BOX_H / 2)


class Particle:
    def __init__(self, x, y, big=False):
        ang = random.uniform(0, 2 * math.pi)
        spd = random.uniform(2, 11 if big else 7)
        self.x, self.y = x, y
        self.vx, self.vy = math.cos(ang) * spd, math.sin(ang) * spd - 4
        self.life = 1.0
        self.ch = random.choice(POOF_CHARS)
        self.color = "poof"


class Snowflake:
    __slots__ = ("x", "y", "vy", "sway", "sway_phase", "ch")

    def __init__(self, W, H, floor_y, init_random=True):
        self.x = random.uniform(0, W)
        self.y = random.uniform(0, floor_y) if init_random else -random.uniform(0, 5)
        self.vy = random.uniform(0.3, 1.2)
        self.sway = random.uniform(0.2, 0.8)
        self.sway_phase = random.uniform(0, 6.28)
        self.ch = random.choice("·.,❄*")


class Sim:
    def __init__(self, play_w=80, floor_y=22):
        self.play_w = play_w
        self.floor_y = floor_y
        self.boxes = []
        self.particles = []
        self.snowflakes = []
        self.trees = []
        self.stars = []
        self.snow_depth = []    # accumulated snow per column (in rows)
        self._scenery_key = None

    def _ensure_scenery(self, W, H, floor_y, panel_x):
        """Generate static scenery (trees, stars, hills, ground) once per terminal size."""
        key = (W, H, floor_y, panel_x)
        if self._scenery_key == key:
            return
        self._scenery_key = key
        rng = random.Random(42)  # deterministic scenery
        play_w = panel_x - 1

        # ground heightmap: smooth hills via sum of sines, ±1 row
        # Negative gh = ground rises above floor_y; positive = dips below
        self.ground_h = []
        for x in range(panel_x):
            h = (0.6 * math.sin(x * 0.07 + 0.3)
                 + 0.3 * math.sin(x * 0.13 + 1.5)
                 + 0.15 * math.sin(x * 0.23 + 3.0))
            self.ground_h.append(max(-2, min(1, round(h * 1.0))))

        # background hill layers (far → near: far=highest on screen, near=lowest)
        self.hill_layers = []
        for layer in range(3):
            # layer 0=far (highest, smallest amplitude), 2=near (lowest, largest)
            base = floor_y - 14 + layer * 4   # far at floor_y-14, near at floor_y-6
            amp = 1.3 + layer * 0.6           # far=1.3, near=2.5
            freq = 0.06 + (2 - layer) * 0.025 # far has lower freq (wider hills)
            phase = layer * 2.1
            ch = "░▒▓"[layer]               # far=light, near=dense
            color = "hill_far" if layer == 0 else "hill_mid" if layer == 1 else "hill_near"
            profile = []
            for x in range(panel_x):
                y = base + amp * math.sin(x * freq + phase)
                profile.append(round(y))
            self.hill_layers.append((profile, ch, color))

        # trees sit on the hilly ground
        self.trees = []
        n_trees = max(2, min(6, play_w // 18))
        for i in range(n_trees):
            tx = rng.randint(3, max(4, play_w - 8))
            th = rng.randint(4, 7)
            trunk_h = rng.randint(1, 2)
            snow = [[rng.random() < 0.35 for _ in range(2 * (lv + 2) + 1)]
                    for lv in range(th)]
            self.trees.append((tx, th, trunk_h, snow))

        self.stars = []
        for _ in range(max(5, W // 12)):
            self.stars.append((rng.randint(0, panel_x - 2), rng.randint(1, max(2, floor_y // 3)),
                               rng.choice("✦⋆+")))
        # snowflakes
        target = max(15, min(50, (panel_x * floor_y) // 60))
        self.snowflakes = [Snowflake(W, H, floor_y) for _ in range(target)]
        # snow depth per column (float, accumulates slowly, melts near hot boxes)
        self.snow_depth = [0.0] * panel_x

    # ------------------------------------------------------------- dynamics
    def step(self, dt):
        for b in self.boxes:
            b.vy += G * dt
            b.x += b.vx * dt
            b.y += b.vy * dt
            b.wobble *= 0.90
            b.t += dt
        for _ in range(3):
            for b in self.boxes:
                if b.y + BOX_H >= self.floor_y:
                    # compute effective floor including snow depth
                    bx0 = max(0, int(b.x))
                    bx1 = min(len(self.snow_depth), int(b.x + BOX_W))
                    sd = max(self.snow_depth[c] for c in range(bx0, bx1)) if bx1 > bx0 else 0
                    effective_floor = self.floor_y - sd
                    if b.y + BOX_H >= effective_floor:
                        b.y = effective_floor - BOX_H
                        # crush fractional snow to integer (no bounce on ground)
                        if b.vy > 0:
                            for c in range(bx0, bx1):
                                self.snow_depth[c] = float(int(self.snow_depth[c]))
                            b.vy = 0.0
                        b.vx *= 0.90
                if b.x < 1:
                    b.x = 1.0
                    b.vx = abs(b.vx) * 0.3
                if b.x + BOX_W > self.play_w - 1:
                    b.x = self.play_w - 1 - BOX_W
                    b.vx = -abs(b.vx) * 0.3
                if b.y < -40:
                    b.y = -40.0
            n = len(self.boxes)
            for i in range(n):
                a = self.boxes[i]
                for j in range(i + 1, n):
                    c = self.boxes[j]
                    ox = min(a.x + BOX_W, c.x + BOX_W) - max(a.x, c.x)
                    oy = min(a.y + BOX_H, c.y + BOX_H) - max(a.y, c.y)
                    if ox <= 0.4 or oy <= 0.4:
                        continue
                    upper, lower = (a, c) if a.y < c.y else (c, a)
                    if oy <= ox:
                        upper.y = lower.y - BOX_H
                        if upper.vy > 1.0:
                            imp = min(1.0, upper.vy / 9.0)
                            upper.wobble = max(upper.wobble, imp)
                            lower.wobble = max(lower.wobble, imp * 0.6)
                            lower.vy += upper.vy * 0.15
                        upper.vy = -upper.vy * 0.18 if upper.vy > 0 else upper.vy
                        if abs(upper.vy) < 1.0:
                            upper.vy = 0.0
                        upper.vx *= 0.94
                    else:
                        left, right = (a, c) if a.x < c.x else (c, a)
                        push = (ox - 0.4) / 2.0
                        left.x -= push
                        right.x += push
                        left.vx = -abs(left.vx) * 0.4 - 1.0
                        right.vx = abs(right.vx) * 0.4 + 1.0
                        left.wobble = max(left.wobble, 0.4)
                        right.wobble = max(right.wobble, 0.4)
        for p in self.particles:
            p.vy += G * 0.35 * dt
            p.x += p.vx * dt
            p.y += p.vy * dt
            p.life -= dt * 1.1
        self.particles = [p for p in self.particles if p.life > 0 and p.y < self.floor_y + 1]

        # snowflakes drift down with gentle sway
        # Build frozen-column set for settled boxes (snow stops depositing there)
        frozen_cols = set()
        box_tops = {}  # col -> (box, top_y) for snow-on-top landing
        for b in self.boxes:
            if b.settled:
                for c in range(int(b.x), int(b.x + BOX_W)):
                    if 0 <= c < len(self.snow_depth):
                        frozen_cols.add(c)
                        box_tops[c] = (b, b.y)

        for s in self.snowflakes:
            s.y += s.vy * dt * 8
            s.sway_phase += dt * 1.5
            s.x += math.sin(s.sway_phase) * s.sway * dt * 3
            col = int(s.x)
            if 0 <= col < len(self.snow_depth):
                gh = self.ground_h[col] if hasattr(self, 'ground_h') and col < len(self.ground_h) else 0
                ground_y = self.floor_y + gh - 1
                if col in box_tops:
                    # snow lands on top of a settled box
                    box, box_top = box_tops[col]
                    if s.y >= box_top - 0.5:
                        rel_col = col - int(box.x)
                        if 0 <= rel_col < len(box.snow_on_top):
                            if box.hot:
                                if random.random() < 0.6:
                                    self.particles.append(Particle(
                                        col + random.uniform(0, 1),
                                        box_top - 0.5, False))
                                    self.particles[-1].color = "steam"
                                    self.particles[-1].ch = random.choice("'·~")
                                    self.particles[-1].life = 0.6
                            else:
                                box.snow_on_top[rel_col] = min(box.snow_on_top[rel_col] + 0.04, 3.0)
                        s.y = -random.uniform(0, 3)
                        s.x = random.uniform(0, self.play_w)
                        s.ch = random.choice("·.,❄*")
                elif col not in frozen_cols and s.y >= ground_y - self.snow_depth[col] - 0.5:
                    # deposit on ground (not under a settled box)
                    self.snow_depth[col] = min(self.snow_depth[col] + 0.04, 4.0)
                    s.y = -random.uniform(0, 3)
                    s.x = random.uniform(0, self.play_w)
                    s.ch = random.choice("·.,❄*")
            elif s.y >= self.floor_y - 0.5:
                s.y = -random.uniform(0, 3)
                s.x = random.uniform(0, self.play_w)
                s.ch = random.choice("·.,❄*")

        # melt snow_on_top on hot boxes (per-column)
        for b in self.boxes:
            if b.settled and b.hot:
                for i in range(len(b.snow_on_top)):
                    if b.snow_on_top[i] > 0:
                        b.snow_on_top[i] = max(0.0, b.snow_on_top[i] - dt * 0.5)
                        if random.random() < dt * 4:
                            self.particles.append(Particle(
                                b.x + i + random.uniform(0, 1),
                                b.y - 0.5, False))
                            self.particles[-1].color = "steam"
                            self.particles[-1].ch = random.choice("'·~")
                            self.particles[-1].life = 0.6

        # snap settled boxes to integer positions so their cables don't jitter
        for b in self.boxes:
            was_settled = b.settled
            b.settled = abs(b.vx) < 0.15 and abs(b.vy) < 0.15
            if b.settled:
                b.x = round(b.x)
                b.y = round(b.y)
                b.vx = 0.0
                b.vy = 0.0

    # ------------------------------------------------------------- events
    def poof_group(self, group, big=True):
        kept = []
        for b in self.boxes:
            if b.group == group:
                cx, cy = b.center
                for _ in range(12 if big else 5):
                    self.particles.append(Particle(
                        cx + random.uniform(-2, 2), cy + random.uniform(-1, 1), big))
            else:
                kept.append(b)
        self.boxes = kept

    def remove_one(self, group, big=False):
        mine = [i for i, b in enumerate(self.boxes) if b.group == group]
        if not mine:
            return
        b = self.boxes.pop(random.choice(mine))
        cx, cy = b.center
        for _ in range(9 if big else 4):
            self.particles.append(Particle(
                cx + random.uniform(-2, 2), cy + random.uniform(-1, 1), big))

    def apply(self, events, state):
        for ev, group in events:
            if ev == "poof":
                self.poof_group(group, big=True)
            elif ev == "unplug":
                self.poof_group(group, big=False)
        for group, st in state.items():
            hot = st.get("kw_marginal", 0) > 2.0
            for b in self.boxes:
                if b.group == group:
                    b.hot = hot
            count = sum(1 for b in self.boxes if b.group == group)
            target = st["microwaves"]
            while count > target:
                self.remove_one(group)
                count -= 1
            while count < target:
                x = random.uniform(2, max(4.0, self.play_w - BOX_W - 3))
                self.boxes.append(Box(group, x, -BOX_H - 0.5,
                                      vx=random.uniform(-2.5, 2.5),
                                      vy=random.uniform(2, 7)))
                count += 1


# ----------------------------------------------------------------- rendering

SOURCE_COLORS = {
    "mattermost": "mw_yellow",
    "subagent":   "mw_cyan",
    "cron":       "mw_green",
    "compute":    "mw_magenta",
    "kanban":     "mw_blue",
}
SOCKET_COLORS = {
    "mattermost": "socket_mm",
    "subagent":   "socket_sa",
    "cron":       "socket_cr",
    "compute":    "socket_co",
    "kanban":     "socket_kb",
}


def source_color(source):
    return SOURCE_COLORS.get(source, "mw_white")


def socket_color(source):
    return SOCKET_COLORS.get(source, "socket")


def render_grid(W, H, sim, state, t_now):
    grid = [[(" ", None)] * W for _ in range(H)]
    floor_y = min(sim.floor_y, H - 2)
    panel_w = min(30, max(18, W // 4))
    panel_x = W - panel_w

    def put(x, y, ch, color=None):
        xi, yi = int(round(x)), int(round(y))
        if 0 <= xi < W and 0 <= yi < H:
            grid[yi][xi] = (ch, color)

    def put_text(x, y, s, color=None):
        for k, ch in enumerate(s):
            if x + k < W:
                put(x + k, y, ch, color)

    # ── winter wonderland backdrop ──────────────────────────────────
    sim._ensure_scenery(W, H, floor_y, panel_x)

    # stars
    for sx, sy, sch in sim.stars:
        put(sx, sy, sch, "star")

    # background hill silhouettes (far → near, receding)
    for profile, ch, color in sim.hill_layers:
        for x in range(panel_x):
            y = profile[x]
            if 2 <= y < floor_y - 3:
                put(x, y, ch, color)

    # pine trees on the near background hill (layer 2 = ▓)
    near_profile = sim.hill_layers[2][0] if sim.hill_layers else None
    for tx, th, trunk_h, snow in sim.trees:
        if near_profile and tx < len(near_profile):
            base_y = near_profile[tx]
        else:
            base_y = floor_y - 6
        for ty in range(trunk_h):
            put(tx, base_y - ty, "┤" if ty == trunk_h - 1 else "║", "trunk")
        fol_bottom = base_y - trunk_h
        for level in range(th):
            w = level + 2
            yy = fol_bottom - th + 1 + level
            if yy < 2:
                break
            for dx in range(-w, w + 1):
                idx = dx + w
                if level == th - 1 and dx == 0:
                    put(tx + dx, yy, "▲", "tree")
                elif abs(dx) == w:
                    put(tx + dx, yy, "/" if dx < 0 else "\\", "tree")
                elif snow[level][idx]:
                    put(tx + dx, yy, "·", "tree_snow")
                else:
                    put(tx + dx, yy, "▒", "tree")
        if th > 0:
            put(tx, fol_bottom - th, "✧", "snow")

    # falling snow (in front of hills/trees, behind microwaves)
    for s in sim.snowflakes:
        if 0 <= int(s.x) < panel_x and int(s.y) >= 0 and int(s.y) < floor_y:
            put(s.x, s.y, s.ch, "snow")

    # hilly snowy ground + accumulated snow depth (block elements)
    # ▁▂▃▄▅▆▇█ = U+2581..U+2588, fractional fill per row
    SNOW_BLOCKS = " ▁▂▃▄▅▆▇█"
    for x in range(panel_x):
        gh = sim.ground_h[x]
        gy = floor_y + gh - 1
        sd = sim.snow_depth[x] if x < len(sim.snow_depth) else 0
        # snow surface rises with accumulated depth
        full_rows = int(sd)
        frac = sd - full_rows
        sy = gy - full_rows
        if 0 <= sy < H - 1:
            # top row: fractional block
            frac_idx = int(frac * 8) if frac > 0.01 else 0
            if frac_idx > 0:
                put(x, sy, SNOW_BLOCKS[frac_idx], "snow")
            else:
                put(x, sy, "▁", "snow")
            # full rows below
            for dy in range(1, full_rows + 1):
                yy = sy + dy
                if yy <= gy and yy < H - 1:
                    put(x, yy, "█" if dy < full_rows else "▇", "snow")
    # floor line under the outlet panel
    for x in range(panel_x, W):
        put(x, floor_y, "═", "floor")

    # outlet rack: frame
    for x in range(panel_x, W):
        put(x, 2, "═", "panel")
    put(panel_x, 2, "╔", "panel")
    put(W - 1, 2, "╗", "panel")
    for y in range(3, floor_y):
        put(panel_x, y, "║", "panel")
        put(W - 1, y, "║", "panel")
    put_text(panel_x + 2, 2, " OUTLETS ", "panel")

    # sockets, grouped by display source (subagents nested under parent)
    # Build display ordering: non-subagent sources as headers, subagents indented
    # under their parent source.
    sources_order = []          # list of (display_source, [(group, st), ...])
    own_groups = defaultdict(list)   # source -> [(group, st)]
    subagent_groups = defaultdict(list)  # parent_source -> [(group, st)]
    for group in sorted(state):
        st = state[group]
        source = group[0]
        if source == "subagent":
            psrc = st.get("parent_source") or "agent"
            subagent_groups[psrc].append((group, st))
        else:
            own_groups[source].append((group, st))
    # build ordered list: for each source that has own groups or subagent children
    all_sources = sorted(set(list(own_groups.keys()) + list(subagent_groups.keys())))
    for src in all_sources:
        entries = own_groups.get(src, [])
        children = subagent_groups.get(src, [])
        sources_order.append((src, entries, children))

    socket_of = {}
    row = 4
    for src, entries, children in sources_order:
        if row >= floor_y - 2:
            put_text(panel_x + 1, row, "…", "panel")
            break
        put_text(panel_x + 1, row, src[:panel_w - 2], "panel")
        row += 1
        for group, st in entries:
            if row >= floor_y - 2:
                put_text(panel_x + 1, row, "…", "panel")
                break
            short = short_model(group[1])[:panel_w - 11]
            line = "⚡%-*s%4.1f" % (panel_w - 11, short, st["kw_marginal"])
            scol = socket_color(group[0])
            put_text(panel_x + 1, row, line, scol if st["microwaves"] else "panel")
            socket_of[group] = (panel_x, row)
            row += 1
        for group, st in children:
            if row >= floor_y - 2:
                put_text(panel_x + 1, row, "…", "panel")
                break
            short = short_model(group[1])[:panel_w - 14]
            line = "  └⚡%-*s%4.1f" % (panel_w - 14, short, st["kw_marginal"])
            scol = socket_color(group[0])
            put_text(panel_x + 1, row, line, scol if st["microwaves"] else "panel")
            socket_of[group] = (panel_x, row)
            row += 1

    # cables (under the boxes)
    for b in sim.boxes:
        sock = socket_of.get(b.group)
        if not sock:
            continue
        x0, y0 = b.x + BOX_W - 1, b.y + 1.6
        x1, y1 = sock[0] - 1, sock[1]
        if y0 < 0:
            continue
        dist = math.hypot(x1 - x0, y1 - y0)
        sag = min(9.0, max(2.0, dist / 4.0))
        n = max(4, int(dist * 1.5))
        pts = []
        for k in range(n + 1):
            f = k / n
            px = x0 + (x1 - x0) * f
            py = y0 + (y1 - y0) * f + sag * math.sin(math.pi * f)
            pts.append((px, py))
        for k in range(len(pts) - 1):
            (ax, ay), (bx2, by2) = pts[k], pts[k + 1]
            if bx2 >= panel_x or bx2 < 0:
                continue
            dxs, dys = bx2 - ax, by2 - ay
            if abs(dys) > 2.2 * abs(dxs) + 0.4:
                ch = "│"
            elif dys * dxs > 0.1:
                ch = "\\"
            elif dys * dxs < -0.1:
                ch = "/"
            else:
                ch = "─"
            put(bx2, by2, ch, "cable")

    # microwaves (solid bodies: they occlude cables behind them)
    for b in sim.boxes:
        bx, by = int(round(b.x)), int(round(b.y))
        hot = state.get(b.group, {}).get("kw_marginal", 0) > 2.0
        color = "mw_hot" if hot else source_color(b.group[0])
        running = state.get(b.group, {}).get("microwaves", 0) > 0
        plate = PLATES[int(b.t * 5) % 4] if running else "·"
        for r, line in enumerate(MW_ART):
            s = line.format(plate=plate)
            for k, ch in enumerate(s):
                put(bx + k, by + r, ch, color)
        # snow accumulated on top of cold settled boxes (per-column, block elements)
        if b.settled:
            for k in range(int(BOX_W)):
                sd = b.snow_on_top[k] if k < len(b.snow_on_top) else 0
                if sd < 0.2:
                    continue
                full_rows = int(sd)
                frac = sd - full_rows
                frac_idx = int(frac * 8) if frac > 0.01 else 0
                rows_to_draw = full_rows + (1 if frac_idx > 0 else 0)
                for sr in range(rows_to_draw):
                    if sr == 0 and frac_idx > 0:
                        ch = SNOW_BLOCKS[frac_idx]
                    elif sr < full_rows:
                        ch = "█"
                    else:
                        ch = "▇"
                    put(bx + k, by - 1 - sr, ch, "snow")
        # steam: normal when hot, extra when snow is melting underneath
        kw = state.get(b.group, {}).get("kw_marginal", 0)
        if kw > 0.8 and random.random() < 0.35:
            put(bx + random.randint(1, 5), by - 1, random.choice("'.·"), "steam")
        # extra steam from snow on top of a hot microwave
        if hot and random.random() < 0.25:
            put(bx + random.randint(2, int(BOX_W) - 3), by, random.choice(" '~"), "steam")

    # particles
    for p in sim.particles:
        put(p.x, p.y, p.ch, p.color)

    # header + status
    total_r = sum(st["kw_reserved"] for st in state.values())
    total_m = sum(st["kw_marginal"] for st in state.values())
    total_mw = sum(st["microwaves"] for st in state.values())
    n_agents = sum(1 for st in state.values() if st["microwaves"] > 0)
    put_text(0, 0, "⚡ MICROWAVE FARM", "title")
    put_text(0, 1, " %4.1f kW reserved · %5.2f kW marginal · %2d microwaves · %d agent(s)"
             % (total_r, total_m, total_mw, n_agents), "title2")
    provs = ", ".join(sorted({st["provider_label"].split(" (")[0]
                              for st in state.values() if st["microwaves"]}))
    put_text(0, H - 1, " q quit · 1 ☢ ≈ 1kW ≈ 1 serving GPU · estimates: models.yaml · %s"
             % provs[:max(0, W - 62)], "dim")
    return grid


def short_model(model):
    m = model.replace("RCP-AIaaS/", "")
    for a, b in (("DeepSeek-V4.1-Flash", "DS4.1-Fl"), ("Kimi-K3.1-Pro", "Kimi-K3.1"),
                 ("GLM-5.3-Flash", "GLM5.3-Fl"), ("GLM-5.2", "GLM5.2"),
                 ("Qwen3.5-397B-A17B", "Q3.5-397B"), ("Qwen3.6-35B-A3B", "Q3.6-35B")):
        m = m.replace(a, b)
    m = m.replace("-1017", "").replace("-reasoning", "(r)")
    if "/" in m:                      # drop any remaining org/ namespace
        m = m.rsplit("/", 1)[-1]
    return m


COLOR_MAP = {
    "title": (curses.COLOR_YELLOW, True) if curses else (7, True),
    "title2": (curses.COLOR_CYAN, False) if curses else (6, False),
    "floor": (curses.COLOR_GREEN, True) if curses else (2, True),
    "panel": (curses.COLOR_BLUE, True) if curses else (4, True),
    "socket": (curses.COLOR_YELLOW, True) if curses else (3, True),
    "socket_mm": (curses.COLOR_YELLOW, True) if curses else (3, True),
    "socket_sa": (curses.COLOR_CYAN, True) if curses else (6, True),
    "socket_cr": (curses.COLOR_GREEN, True) if curses else (2, True),
    "socket_co": (curses.COLOR_MAGENTA, True) if curses else (5, True),
    "socket_kb": (curses.COLOR_BLUE, True) if curses else (4, True),
    "cable": (curses.COLOR_WHITE, False) if curses else (7, False),
    "mw": (curses.COLOR_YELLOW, True) if curses else (3, True),
    "mw_hot": (curses.COLOR_RED, True) if curses else (1, True),
    "mw_yellow": (curses.COLOR_YELLOW, True) if curses else (3, True),
    "mw_cyan": (curses.COLOR_CYAN, True) if curses else (6, True),
    "mw_green": (curses.COLOR_GREEN, True) if curses else (2, True),
    "mw_magenta": (curses.COLOR_MAGENTA, True) if curses else (5, True),
    "mw_blue": (curses.COLOR_BLUE, True) if curses else (4, True),
    "mw_white": (curses.COLOR_WHITE, True) if curses else (7, True),
    "steam": (curses.COLOR_CYAN, False) if curses else (6, False),
    "poof": (curses.COLOR_MAGENTA, True) if curses else (5, True),
    "dim": (curses.COLOR_WHITE, False) if curses else (7, False),
    "star": (curses.COLOR_WHITE, False) if curses else (7, False),
    "tree": (curses.COLOR_GREEN, True) if curses else (2, True),
    "tree_snow": (curses.COLOR_WHITE, False) if curses else (7, False),
    "snow": (curses.COLOR_WHITE, False) if curses else (7, False),
    "snow_fill": (curses.COLOR_WHITE, False) if curses else (7, False),
    "trunk": (curses.COLOR_RED, False) if curses else (1, False),
    "hill_far": (curses.COLOR_WHITE, False) if curses else (7, False),
    "hill_mid": (curses.COLOR_WHITE, False) if curses else (7, False),
    "hill_near": (curses.COLOR_WHITE, True) if curses else (7, True),
}


def curses_main(stdscr, get_update):
    curses.curs_set(0)
    stdscr.nodelay(True)
    curses.start_color()
    curses.use_default_colors()
    pairs = {}
    for i, (name, (c, bold)) in enumerate(COLOR_MAP.items(), 1):
        curses.init_pair(i, c, -1)
        pairs[name] = curses.color_pair(i) | (curses.A_BOLD if bold else 0)

    sim, poller, power = get_update.setup
    last_poll = 0.0
    while True:
        H, W = stdscr.getmaxyx()
        if W < 50 or H < 16:
            stdscr.erase()
            stdscr.addstr(0, 0, "terminal too small (need ≥40x14)")
            stdscr.refresh()
            time.sleep(0.5)
            continue
        if stdscr.getch() == ord("q"):
            return
        now = time.time()
        if now - last_poll >= 2.0:
            events, state = poller.poll()
            sim.apply(events, state)
            last_poll = now
        sim.play_w = max(20, W - 1 - min(30, max(18, W // 4)))
        sim.floor_y = H - 2
        sim.step(0.05)
        grid = render_grid(W, H, sim, poller.state, now)
        stdscr.erase()
        for y, row in enumerate(grid):
            x = 0
            while x < W:
                chx, color = row[x]
                run = 1
                while x + run < W and row[x + run][1] == color:
                    run += 1
                s = "".join(row[k][0] for k in range(x, x + run))
                try:
                    stdscr.addstr(y, x, s, pairs.get(color, 0))
                except curses.error:
                    pass
                x += run
        stdscr.refresh()
        time.sleep(0.05)


def selftest(args):
    """Scripted drama rendered as plain text frames — no DB, no TTY needed."""
    W, H = 120, 30
    panel_w = min(30, max(18, W // 4))
    sim = Sim(W - 1 - panel_w, H - 2)
    power = PowerModel(args.config)
    fp = FakePoller()
    glm = ("mattermost", "RCP-AIaaS/zai-org/GLM-5.3-Flash")
    kimi = ("subagent", "RCP-AIaaS/moonshotai/Kimi-K3.1-Pro")
    tdp = 1200.0

    def mk(u, s, a, psrc=None):
        mw = int(math.ceil(u * tdp * 1.2 / 1000.0)) if a and u > 0 else 0
        mw = max(1, mw) if a and u > 0 else 0
        return {"kw_marginal": u * tdp * 1.2 / 1000.0,
                "kw_reserved": mw * tdp * 1.2 / 1000.0,
                "microwaves": mw, "active": a, "sessions": s,
                "tdp_w": tdp, "provider_label": "SwissAI (CSCS, Blackwell assumed)",
                "parent_source": psrc}

    fp.add(2.0, [], {glm: mk(0.2, 1, True), kimi: mk(0, 0, False, "mattermost")})
    fp.add(4.0, [], {glm: mk(1.1, 1, True), kimi: mk(0, 0, False, "mattermost")})
    fp.add(6.0, [], {glm: mk(1.3, 1, True), kimi: mk(0.6, 1, True, "mattermost")})
    fp.add(8.0, [], {glm: mk(1.3, 1, True), kimi: mk(2.4, 1, True, "mattermost")})
    fp.add(11.0, [("poof", kimi)], {glm: mk(0.4, 1, True), kimi: mk(0, 0, False, "mattermost")})
    fp.add(14.0, [], {glm: mk(0.1, 1, True), kimi: mk(0, 0, False, "mattermost")})

    t, dt = 0.0, 0.05
    frames = []
    for ti in (2.0, 5.0, 9.5, 12.0, 15.0, 18.0):
        while t < ti:
            events, state = fp.poll(t)
            sim.apply(events, state)
            sim.step(dt)
            t += dt
        grid = render_grid(W, H, sim, fp.state, t)
        frames.append("── t=%.1fs ──\n" % t + "\n".join(
            "".join(c for c, _ in row).rstrip() for row in grid))
    print("\n\n".join(frames))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Microwave Farm — ASCII agent power monitor")
    ap.add_argument("--db", default="~/.hermes/state.db")
    ap.add_argument("--config", default=None, help="models.yaml path")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()

    if args.selftest:
        selftest(args)
        sys.exit(0)

    power = PowerModel(args.config)
    poller = UsagePoller(args.db, power,
                         window_s=power.cfg.get("activity_window_s", 20.0),
                         idle_timeout_s=power.cfg.get("idle_timeout_s", 90.0))
    sim = Sim()

    def get_update():
        events, state = poller.poll()
        return events, state

    get_update.setup = (sim, poller, power)
    curses.wrapper(curses_main, get_update)
