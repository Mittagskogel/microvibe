#!/usr/bin/env python3
"""microwibe — a power monitor for your Hermes agents.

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
from collections import namedtuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    import curses
except ImportError:  # selftest on curses-less machines
    curses = None

from power import PowerModel              # noqa: E402
from usage import UsagePoller, FakePoller  # noqa: E402

G = 34.0            # gravity, cells/s^2
BOX_W, BOX_H = 14.0, 6.0
PLATES = "-\\|/"
POOF_CHARS = "*+x°·o'"
SNOW_BLOCKS = " ▁▂▃▄▅▆▇█"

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
    def __init__(self, x, y, big=False, kind="poof"):
        ang = random.uniform(0, 2 * math.pi)
        spd = random.uniform(2, 11 if big else 7)
        self.x, self.y = x, y
        self.vx, self.vy = math.cos(ang) * spd, math.sin(ang) * spd - 4
        self.life = 1.0
        self.ch = random.choice(POOF_CHARS)
        self.color = "poof"
        if kind == "steam":
            self.color = "steam"
            self.ch = random.choice("'·~")
            self.life = 0.6

    @classmethod
    def steam(cls, x, y):
        """Create a steam particle without post-construction mutation."""
        return cls(x, y, kind="steam")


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

        # ground heightmap: flat physical floor — the snow simulation
        # builds up the topography over time.
        self.ground_h = [0] * panel_x

        # background hill layers (far → near: far=highest on screen, near=lowest)
        self.hill_layers = []
        for layer in range(3):
            # layer 0=far (highest, smallest amplitude), 2=near (lowest, largest)
            base = floor_y - 18 + layer * 6   # far at floor_y-18, mid at -12, near at -6
            amp = 1.3 + layer * 0.6           # far=1.3, near=2.5
            freq = 0.06 + (2 - layer) * 0.025  # far has lower freq (wider hills)
            phase = layer * 2.1
            ch = "░▒▓"[layer]               # far=light, near=dense
            color = "hill_far" if layer == 0 else "hill_mid" if layer == 1 else "hill_near"
            profile = []
            for x in range(panel_x):
                y = base + amp * math.sin(x * freq + phase)
                profile.append(round(y))
            self.hill_layers.append((profile, ch, color))

        # trees: three tiers — near (large, on ▓), mid (current, on ▒), far (tiny, on ░)
        self.trees = []          # near: large trees with trunks
        self.mid_trees = []      # mid: current-size trees with trunks
        self.far_trees = []      # far: tiny trees, no trunks

        # near trees: double the current size
        n_near = max(2, min(4, play_w // 24))
        for _ in range(n_near):
            tx = rng.randint(3, max(4, play_w - 8))
            th = rng.randint(8, 14)
            trunk_h = rng.randint(2, 4)
            snow = [[rng.random() < 0.35 for _ in range(2 * (lv + 2) + 1)]
                    for lv in range(th)]
            self.trees.append((tx, th, trunk_h, snow))

        # mid trees: current size
        n_mid = max(2, min(5, play_w // 20))
        for _ in range(n_mid):
            tx = rng.randint(3, max(4, play_w - 8))
            th = rng.randint(4, 7)
            trunk_h = rng.randint(1, 2)
            snow = [[rng.random() < 0.35 for _ in range(2 * (lv + 2) + 1)]
                    for lv in range(th)]
            self.mid_trees.append((tx, th, trunk_h, snow))

        # far trees: tiny, no trunks, dense like a wooded ridge
        n_far = max(6, min(14, play_w // 6))
        far_spacing = max(3, play_w // n_far)
        for i in range(n_far):
            tx = 2 + i * far_spacing + rng.randint(-1, 1)
            tx = max(2, min(play_w - 5, tx))
            th = rng.randint(2, 3)
            snow = [[rng.random() < 0.3 for _ in range(2 * (lv + 2) + 1)]
                    for lv in range(th)]
            self.far_trees.append((tx, th, snow))

        self.stars = []
        for _ in range(max(5, W // 12)):
            self.stars.append((rng.randint(0, panel_x - 2), rng.randint(1, max(2, floor_y // 3)),
                               rng.choice("✦⋆+")))
        # snowflakes
        target = max(22, min(75, (panel_x * floor_y) // 40))
        self.snowflakes = [Snowflake(W, H, floor_y) for _ in range(target)]
        # snow depth per column (float, accumulates slowly, melts near hot boxes)
        self.snow_depth = [0.0] * panel_x

    # ------------------------------------------------------------- dynamics
    @staticmethod
    def _integrate_boxes(boxes, dt):
        for b in boxes:
            b.vy += G * dt
            b.x += b.vx * dt
            b.y += b.vy * dt
            b.wobble *= 0.90
            b.t += dt

    def _constrain_box(self, b):
        # compute effective floor including snow depth
        bx0 = max(0, int(b.x))
        bx1 = min(len(self.snow_depth), int(b.x + BOX_W))
        sd = max(self.snow_depth[c] for c in range(bx0, bx1)) if bx1 > bx0 else 0
        effective_floor = self.floor_y - sd
        if b.y + BOX_H >= effective_floor:
            # crush fractional snow to integer (no bounce on ground)
            if b.vy > 0:
                for c in range(bx0, bx1):
                    self.snow_depth[c] = float(int(self.snow_depth[c]))
                b.vy = 0.0
                # recompute effective floor after crushing
                sd = max(self.snow_depth[c] for c in range(bx0, bx1)) if bx1 > bx0 else 0
                effective_floor = self.floor_y - sd
            b.y = effective_floor - BOX_H
            b.vx *= 0.90
        if b.x < 1:
            b.x = 1.0
            b.vx = abs(b.vx) * 0.3
        if b.x + BOX_W > self.play_w - 1:
            b.x = self.play_w - 1 - BOX_W
            b.vx = -abs(b.vx) * 0.3
        if b.y < -40:
            b.y = -40.0

    @staticmethod
    def _resolve_box_pair(a, c):
        ox = min(a.x + BOX_W, c.x + BOX_W) - max(a.x, c.x)
        oy = min(a.y + BOX_H, c.y + BOX_H) - max(a.y, c.y)
        if ox <= 0.4 or oy <= 0.4:
            return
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

    def _resolve_collisions(self):
        for _ in range(3):
            for b in self.boxes:
                self._constrain_box(b)
            n = len(self.boxes)
            for i in range(n):
                for j in range(i + 1, n):
                    self._resolve_box_pair(self.boxes[i], self.boxes[j])

    def _step_particles(self, dt):
        for p in self.particles:
            p.vy += G * 0.35 * dt
            p.x += p.vx * dt
            p.y += p.vy * dt
            p.life -= dt * 1.1
        self.particles = [p for p in self.particles if p.life > 0 and p.y < self.floor_y + 1]

    def _snow_columns(self):
        """Return frozen columns and settled-box tops for snow deposition."""
        frozen_cols = set()
        box_tops = {}  # col -> (box, top_y) for snow-on-top landing
        for b in self.boxes:
            if b.settled:
                for c in range(int(b.x), int(b.x + BOX_W)):
                    if 0 <= c < len(self.snow_depth):
                        frozen_cols.add(c)
                        box_tops[c] = (b, b.y)
        return frozen_cols, box_tops

    def _reset_snowflake(self, s):
        s.y = -random.uniform(0, 3)
        s.x = random.uniform(0, self.play_w)
        s.ch = random.choice("·.,❄*")

    def _step_snowflake(self, s, dt, frozen_cols, box_tops):
        s.y += s.vy * dt * 8
        s.sway_phase += dt * 1.5
        s.x += math.sin(s.sway_phase) * s.sway * dt * 3
        col = int(s.x)
        if 0 <= col < len(self.snow_depth):
            gh = self.ground_h[col] if hasattr(self, "ground_h") and col < len(self.ground_h) else 0
            ground_y = self.floor_y + gh - 1
            if col in box_tops:
                # snow lands on top of a settled box
                box, box_top = box_tops[col]
                if s.y >= box_top - 0.5:
                    rel_col = col - int(box.x)
                    if 0 <= rel_col < len(box.snow_on_top):
                        if box.hot:
                            if random.random() < 0.6:
                                self.particles.append(Particle.steam(
                                    col + random.uniform(0, 1), box_top - 0.5))
                        else:
                            box.snow_on_top[rel_col] = min(box.snow_on_top[rel_col] + 0.04, 3.0)
                    self._reset_snowflake(s)
            elif col not in frozen_cols and s.y >= ground_y - self.snow_depth[col] - 0.5:
                # deposit on ground (not under a settled box)
                self.snow_depth[col] = min(self.snow_depth[col] + 0.06, 4.0)
                self._smooth_snow_at(self.snow_depth, frozen_cols, col)
                self._reset_snowflake(s)
        elif s.y >= self.floor_y - 0.5:
            self._reset_snowflake(s)

    def _step_snowflakes(self, dt):
        frozen_cols, box_tops = self._snow_columns()
        for s in self.snowflakes:
            self._step_snowflake(s, dt, frozen_cols, box_tops)

    def _melt_box_snow(self, dt):
        for b in self.boxes:
            if not b.settled:
                continue
            bx0 = max(0, int(b.x))
            bx1 = min(len(self.snow_depth), int(b.x + BOX_W))
            # melt ground snow under hot boxes
            if b.hot:
                for c in range(bx0, bx1):
                    if self.snow_depth[c] > 0:
                        self.snow_depth[c] = max(0.0, self.snow_depth[c] - dt * 0.5)
                        self._smooth_snow_at(self.snow_depth, set(), c)
                        if random.random() < dt * 4:
                            self.particles.append(Particle.steam(
                                c + random.uniform(0, 1), b.y - 0.5))
                # melt snow on top of hot boxes
                for i in range(len(b.snow_on_top)):
                    if b.snow_on_top[i] > 0:
                        b.snow_on_top[i] = max(0.0, b.snow_on_top[i] - dt * 0.5)
                        if random.random() < dt * 4:
                            self.particles.append(Particle.steam(
                                b.x + i + random.uniform(0, 1), b.y - 0.5))

    def _smooth_snow_at(self, snow_depth, frozen, col):
        """Mass-conserving sandpile smoothing for a single updated column.

        If the column is taller than the average of its neighbors by >= 1 unit,
        move 1 unit to the lowest neighbor. Only called when a column is
        updated (snowflake deposit or melt), not every frame.
        """
        if col in frozen or col < 1 or col >= len(snow_depth) - 1:
            return
        left = snow_depth[col - 1]
        right = snow_depth[col + 1] if col + 1 not in frozen else snow_depth[col]
        avg_neighbors = (left + right) / 2.0
        if snow_depth[col] > avg_neighbors + 1.0:
            # find the lowest neighbor that isn't frozen
            targets = []
            if col - 1 not in frozen:
                targets.append((col - 1, left))
            if col + 1 not in frozen and col + 1 < len(snow_depth):
                if col + 1 not in frozen:
                    targets.append((col + 1, right))
            if targets:
                lowest = min(targets, key=lambda t: t[1])[0]
                snow_depth[col] -= 1.0
                snow_depth[lowest] += 1.0

    @staticmethod
    def _settle_boxes(boxes):
        # Snap settled boxes to integer positions so their cables don't jitter.
        for b in boxes:
            b.settled = abs(b.vx) < 0.15 and abs(b.vy) < 0.15
            if b.settled:
                b.x = round(b.x)
                b.y = round(b.y)
                b.vx = 0.0
                b.vy = 0.0

    def step(self, dt):
        self._integrate_boxes(self.boxes, dt)
        self._resolve_collisions()
        self._step_particles(dt)
        self._step_snowflakes(dt)
        self._melt_box_snow(dt)
        self._settle_boxes(self.boxes)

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
HOT_KW = 2.0        # kW above which a group's microwaves glow red


def panel_width(W):
    """The one OUTLETS-width rule: the sidebar takes ~20% of the window.

    Clamped so the fixed 6-cell power column (%4.1fkW), the 1-cell icon
    and a few title cells still fit on a narrow terminal.
    """
    return max(22, min(36, round(W * 0.20)))


def source_color(source):
    """One color key per source: microwave body == cable == outlet entry."""
    return SOURCE_COLORS.get(source, "mw_white")


class _Canvas:
    """Bounded character/color canvas shared by all rendering passes."""

    def __init__(self, W, H):
        self.W = W
        self.H = H
        self.grid = [[(" ", None)] * W for _ in range(H)]

    def put(self, x, y, ch, color=None):
        xi, yi = int(round(x)), int(round(y))
        if 0 <= xi < self.W and 0 <= yi < self.H:
            self.grid[yi][xi] = (ch, color)

    def get(self, x, y):
        xi, yi = int(round(x)), int(round(y))
        if 0 <= xi < self.W and 0 <= yi < self.H:
            return self.grid[yi][xi]
        return (" ", None)

    def put_text(self, x, y, s, color=None):
        for k, ch in enumerate(s):
            if x + k < self.W:
                self.put(x + k, y, ch, color)


def _draw_stars(canvas, sim):
    for sx, sy, sch in sim.stars:
        canvas.put(sx, sy, sch, "star")


def _draw_hills(canvas, sim, floor_y, panel_x):
    for profile, ch, color in sim.hill_layers:
        for x in range(panel_x):
            y = profile[x]
            if 2 <= y < floor_y:
                canvas.put(x, y, ch, color)
                # fill from surface down to ground level
                for fy in range(y + 1, floor_y):
                    canvas.put(x, fy, ch, color)
    # fill below the ground with white (snow base)
    for x in range(panel_x):
        for fy in range(floor_y, canvas.H):
            canvas.put(x, fy, "█", "snow_fill")


def _draw_tree(canvas, tx, th, trunk_h, snow, base_y, has_trunk=True,
               tree_color="tree", trunk_color="trunk", thick_trunk=False,
               simple=False, clip_x=None):
    """Draw a single pine tree rooted at base_y. Clip at clip_x if set."""
    def _put(x, y, ch, color):
        if clip_x is not None and x >= clip_x:
            return
        canvas.put(x, y, ch, color)
    if has_trunk:
        for ty in range(trunk_h):
            _put(tx, base_y - ty, "┤" if ty == trunk_h - 1 else "║", trunk_color)
            if thick_trunk:
                _put(tx - 1, base_y - ty, "║", trunk_color)
                _put(tx + 1, base_y - ty, "║", trunk_color)
        fol_bottom = base_y - trunk_h
    else:
        fol_bottom = base_y
    for level in range(th):
        w = level + 2
        yy = fol_bottom - th + 1 + level
        if yy < 2:
            break
        for dx in range(-w, w + 1):
            if not simple and level == th - 1 and dx == 0:
                _put(tx + dx, yy, "▲", tree_color)
            elif abs(dx) == w:
                if simple:
                    _put(tx + dx, yy, "◢" if dx < 0 else "◣", tree_color)
                else:
                    _put(tx + dx, yy, "/" if dx < 0 else "\\", tree_color)
            elif simple:
                _put(tx + dx, yy, "▒", tree_color)
            elif snow[level][dx + w]:
                _put(tx + dx, yy, "·", "tree_snow")
            else:
                _put(tx + dx, yy, "▒", tree_color)
    if simple and th > 0:
        # tip row above the tree: ◢▒◣
        tip_y = fol_bottom - th
        if tip_y >= 2:
            _put(tx - 1, tip_y, "◢", tree_color)
            _put(tx, tip_y, "▒", tree_color)
            _put(tx + 1, tip_y, "◣", tree_color)
    elif th > 0:
        _put(tx, fol_bottom - th, "✧", "snow")


def _draw_trees(canvas, sim, floor_y, panel_x=None):
    # Far trees: tiny, no trunks, on far hill (layer 0 = ░), darkest
    far_profile = sim.hill_layers[0][0] if sim.hill_layers else None
    for tx, th, snow in sim.far_trees:
        base_y = far_profile[tx] if far_profile and tx < len(far_profile) else floor_y - 18
        _draw_tree(canvas, tx, th, 0, snow, base_y, has_trunk=False,
                   tree_color="tree_far", simple=True, clip_x=panel_x)

    # Mid trees: current size, on mid hill (layer 1 = ▒), medium
    mid_profile = sim.hill_layers[1][0] if len(sim.hill_layers) > 1 else None
    for tx, th, trunk_h, snow in sim.mid_trees:
        base_y = mid_profile[tx] if mid_profile and tx < len(mid_profile) else floor_y - 12
        _draw_tree(canvas, tx, th, trunk_h, snow, base_y, has_trunk=True,
                   tree_color="tree_mid", trunk_color="trunk_mid", clip_x=panel_x)

    # Near trees: large, on near hill (layer 2 = ▓), brightest
    near_profile = sim.hill_layers[2][0] if len(sim.hill_layers) > 2 else None
    for tx, th, trunk_h, snow in sim.trees:
        base_y = near_profile[tx] if near_profile and tx < len(near_profile) else floor_y - 6
        _draw_tree(canvas, tx, th, trunk_h, snow, base_y, has_trunk=True,
                   tree_color="tree", trunk_color="trunk", thick_trunk=True,
                   clip_x=panel_x)


def _draw_snowflakes(canvas, sim, floor_y, panel_x, snow_hl_map=None):
    for s in sim.snowflakes:
        if 0 <= int(s.x) < panel_x and 0 <= int(s.y) < floor_y:
            existing = canvas.get(s.x, s.y)
            if snow_hl_map and existing[0] in snow_hl_map:
                canvas.put(s.x, s.y, s.ch, snow_hl_map[existing[0]])
            else:
                canvas.put(s.x, s.y, s.ch, "snow")


def _snow_column_rows(depth, empty_top=None, fraction_at_bottom=False):
    """Return snow block characters from bottom to top."""
    full_rows = int(depth)
    frac = depth - full_rows
    frac_idx = int(frac * 8) if frac > 0.01 else 0
    if fraction_at_bottom:
        if not frac_idx:
            return ["█"] * full_rows
        solid_rows = (["█"] * (full_rows - 1) + ["▇"]) if full_rows else []
        return [SNOW_BLOCKS[frac_idx]] + solid_rows
    solid_rows = (["▇"] + ["█"] * (full_rows - 1)) if full_rows else []
    top = SNOW_BLOCKS[frac_idx] if frac_idx else empty_top
    return solid_rows + [top] if top is not None else solid_rows


def _draw_ground_snow(canvas, sim, floor_y, panel_x, snow_hl_map=None):
    # ▁▂▃▄▅▆▇█ = U+2581..U+2588, fractional fill per row.
    for x in range(panel_x):
        gh = sim.ground_h[x]
        gy = floor_y + gh - 1
        sd = sim.snow_depth[x] if x < len(sim.snow_depth) else 0
        full_rows = int(sd)
        sy = gy - full_rows
        if 0 <= sy < canvas.H - 1:
            rows = _snow_column_rows(sd, empty_top="▁")
            for dy, ch in enumerate(reversed(rows)):
                yy = sy + dy
                if dy == 0 or (yy <= gy and yy < canvas.H - 1):
                    # Match background to hill backdrop at this position
                    color = "snow"
                    if snow_hl_map:
                        existing = canvas.get(x, yy)
                        if existing[0] in snow_hl_map:
                            color = snow_hl_map[existing[0]]
                    canvas.put(x, yy, ch, color)


def _clip(s, n):
    """Truncate `s` to `n` cells, marking the cut with an ellipsis."""
    if n <= 0:
        return ""
    if len(s) <= n:
        return s
    if n == 1:
        return "…"
    return s[:n - 1] + "…"


def _panel_entry(width, prefix_len, title, kw):
    """Return (title, pad, kw_field) summing to exactly `width` cells.

    The power column is %4.1f with an explicit 'kW' unit, flush against
    the right border; the title eats whatever is left and is ellipsised
    when short.
    """
    kw_field = "%4.1fkW" % kw
    room = width - prefix_len - len(kw_field)
    title = _clip(title, max(0, room - 1))       # keep >= 1 blank gap
    pad = " " * max(0, width - prefix_len - len(title) - len(kw_field))
    return title, pad, kw_field


def _group_hot(state, group):
    """True when this group's marginal draw is over the alarm threshold."""
    return state.get(group, {}).get("kw_marginal", 0) > HOT_KW


def _entry_color(card, lit):
    """Outlet-row color = the exact key its microwaves are painted with.

    An entry is 'lit' when its group still has a microwave on the floor
    (or state says it is running); lit rows use the source color so entry
    == body == cable.  Truly idle rows keep the old dim treatment.
    """
    return source_color(card["source"]) if lit else "dim"


def _agent_card(ag, children=None):
    """Normalize one poller.agents entry (agent or subagent) for drawing."""
    return {
        "source": ag.get("color_key") or ag.get("source") or "?",
        "model": ag.get("model") or "?",
        "title": ag.get("title") or short_model(ag.get("model") or "?"),
        "blurb": ag.get("blurb") or "",
        "kw": float(ag.get("kw") or 0.0),
        "active": bool(ag.get("active", True)),
        "children": [_agent_card(ch) for ch in (children or ())],
    }


def _agents_from_state(state):
    """Synthesize agent cards from raw state groups.

    Used when poller.agents is missing (or omits a group that still has
    boxes on the floor) so no group loses its cable anchor.
    """
    agents, by_source = [], {}
    for group in sorted(state):
        st = state[group]
        if group[0] == "subagent":
            continue
        card = {
            "source": group[0],
            "model": group[1],
            "title": short_model(group[1]),
            "blurb": "",
            "kw": st.get("kw_marginal", 0.0),
            "active": st.get("active", False),
            "children": [],
        }
        agents.append(card)
        by_source.setdefault(group[0], card)
    for group in sorted(state):
        st = state[group]
        if group[0] != "subagent":
            continue
        child = {
            "source": group[0],
            "model": group[1],
            "title": short_model(group[1]),
            "blurb": "",
            "kw": st.get("kw_marginal", 0.0),
            "active": st.get("active", False),
            "children": [],
        }
        parent = by_source.get(st.get("parent_source"))
        if parent is None:
            agents.append(child)            # orphan subagent: own top-level card
        else:
            parent["children"].append(child)
    return agents


def _outlet_rows(state, agents, separators=True):
    """Flatten agents (+ children) into the panel's line plan.

    Rows: agent head, dim blurb, one tree row per child (+ its blurb),
    and a dotted separator between agents when `separators` is set.
    """
    cards = [_agent_card(ag, ag.get("children")) for ag in (agents or ()) if ag]
    covered = set()
    for card in cards:
        covered.add((card["source"], card["model"]))
        covered.update((ch["source"], ch["model"]) for ch in card["children"])
    missing = {g: st for g, st in state.items() if g not in covered}
    if missing:
        cards.extend(_agents_from_state(missing))

    rows = []
    for i, card in enumerate(cards):
        rows.append({"kind": "agent", "card": card,
                     "group": (card["source"], card["model"])})
        if card["blurb"]:
            rows.append({"kind": "blurb", "text": card["blurb"], "indent": 2})
        for child in card["children"]:
            rows.append({"kind": "child", "card": child,
                         "group": (child["source"], child["model"])})
            if child["blurb"]:
                rows.append({"kind": "blurb", "text": child["blurb"], "indent": 4})
        if separators and i < len(cards) - 1:
            rows.append({"kind": "sep"})
    return rows


def _draw_outlet_rack(canvas, state, floor_y, panel_x, panel_w, agents=None,
                      box_groups=()):
    box_groups = set(box_groups)
    # Floor line under the outlet panel.
    for x in range(panel_x, canvas.W):
        canvas.put(x, floor_y, "═", "floor")
    for x in range(panel_x, canvas.W):
        canvas.put(x, 2, "═", "panel")
    canvas.put(panel_x, 2, "╔", "panel")
    canvas.put(canvas.W - 1, 2, "╗", "panel")
    for y in range(3, floor_y):
        canvas.put(panel_x, y, "║", "panel")
        canvas.put(canvas.W - 1, y, "║", "panel")
    canvas.put_text(panel_x + 2, 2, " OUTLETS ", "panel")
    # Right-aligned unit hint for the power column.
    hint = "kW"
    hx = canvas.W - 1 - len(hint) - 1
    if hx > panel_x + 11:
        canvas.put_text(hx, 2, hint, "dim")

    x0 = panel_x + 1
    width = max(4, panel_w - 2)
    row = 4
    limit = floor_y - 2                        # first row reserved for '…'
    rows = _outlet_rows(state, agents)
    if limit >= 4 and len(rows) > limit - row:  # tight: shed separators first
        rows = _outlet_rows(state, agents, separators=False)

    socket_of = {}
    last_entry = None
    overflow = False
    for idx, spec in enumerate(rows):
        kind = spec["kind"]
        if kind == "blurb":
            if row >= limit:                   # blurb is optional filler
                continue
            indent = spec["indent"]
            canvas.put_text(x0, row, " " * indent
                            + _clip(spec["text"], width - indent), "dim")
            row += 1
            continue
        if row >= limit:
            overflow = True
            # Groups past the fold still get an anchor so their
            # microwaves keep a cable instead of floating loose.
            for rest in rows[idx:]:
                if "group" in rest and rest["group"] not in socket_of:
                    socket_of[rest["group"]] = (panel_x, limit)
                    overflow = True
            break
        if kind == "sep":
            dots = " ".join("·" for _ in range(max(1, (width + 1) // 2)))
            canvas.put_text(x0, row, dots, "panel")
        else:
            card = spec["card"]
            group = spec["group"]
            lit = (group in box_groups
                   or card["active"]
                   or state.get(group, {}).get("microwaves", 0) > 0)
            color = _entry_color(card, lit)
            if kind == "agent":
                icon_x, prefix_len = x0, 1
            else:                            # child: recliner branch
                canvas.put_text(x0, row, " └ ", color)
                icon_x = x0 + 3
                prefix_len = 4
            canvas.put_text(icon_x, row, "⚡", color)
            text_x = icon_x + 1
            title, pad, kw_field = _panel_entry(
                width, prefix_len, card["title"], card["kw"])
            canvas.put_text(text_x, row, title + pad, color)
            # Fixed-width power column; a hot group keeps its source-colored
            # row but flags the kW field red.
            kw_field_x = text_x + width - prefix_len - len(kw_field)
            canvas.put_text(kw_field_x, row, kw_field,
                            "mw_hot" if card["kw"] > HOT_KW else color)
            socket_of.setdefault(spec["group"], (panel_x, row))
            last_entry = row
        row += 1

    # A group that still has boxes but whose entry never made it onto the
    # panel (state forgot it, or the fold cut it) gets an edge anchor anyway:
    # its cable terminates on the rack instead of dangling into nothing.
    if overflow:
        canvas.put_text(x0, limit, "…", "panel")
    fallback_row = limit if overflow else (last_entry if last_entry is not None else 4)
    for group in box_groups:
        socket_of.setdefault(group, (panel_x, fallback_row))
    return socket_of


def _draw_cables(canvas, sim, socket_of, panel_x):
    """Route one catenary per box from its right face to its group's row.

    Two passes: all transit cells first, then the terminal cell against the
    panel border.  Without that ordering a cable that has to climb to a high
    row would paint *through* lower rows and overwrite the last cell of a
    cable that belongs there, breaking the color/row correspondence.
    """
    ends = []
    for b in sim.boxes:
        sock = socket_of.get(b.group)
        if not sock:
            continue
        color = source_color(b.group[0])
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
            if bx2 >= panel_x - 1 or bx2 < 0:
                continue                    # edge column is terminal-only
            dxs, dys = bx2 - ax, by2 - ay
            if abs(dys) > 2.2 * abs(dxs) + 0.4:
                ch = "│"
            elif dys * dxs > 0.1:
                ch = "\\"
            elif dys * dxs < -0.1:
                ch = "/"
            else:
                ch = "─"
            canvas.put(bx2, by2, ch, color)
        ends.append((panel_x - 1, y1, "─", color))
    for x, y, ch, color in ends:
        canvas.put(x, y, ch, color)


def _draw_box_snow(canvas, b, bx, by):
    if not b.settled:
        return
    for k in range(int(BOX_W)):
        sd = b.snow_on_top[k] if k < len(b.snow_on_top) else 0
        if sd < 0.2:
            continue
        rows = _snow_column_rows(sd, fraction_at_bottom=True)
        for sr, ch in enumerate(rows):
            canvas.put(bx + k, by - 1 - sr, ch, "snow")


def _draw_microwaves(canvas, sim, state):
    for b in sim.boxes:
        bx, by = int(round(b.x)), int(round(b.y))
        hot = _group_hot(state, b.group)
        # Alarm wins: a hot box is red regardless of its source color, while
        # its cable and outlet row stay in source color so you can still
        # match them up.
        color = "mw_hot" if hot else source_color(b.group[0])
        running = state.get(b.group, {}).get("microwaves", 0) > 0
        plate = PLATES[int(b.t * 5) % 4] if running else "·"
        for r, line in enumerate(MW_ART):
            s = line.format(plate=plate)
            for k, ch in enumerate(s):
                canvas.put(bx + k, by + r, ch, color)
        _draw_box_snow(canvas, b, bx, by)
        # steam: normal when hot, extra when snow is melting underneath
        kw = state.get(b.group, {}).get("kw_marginal", 0)
        if kw > 0.8 and random.random() < 0.35:
            canvas.put(bx + random.randint(1, 5), by - 1, random.choice("'.·"), "steam")
        # extra steam from snow on top of a hot microwave
        if hot and random.random() < 0.25:
            canvas.put(bx + random.randint(2, int(BOX_W) - 3), by, random.choice(" '~"), "steam")


def _draw_particles(canvas, sim):
    for p in sim.particles:
        canvas.put(p.x, p.y, p.ch, p.color)


def _draw_header(canvas, state):
    total_r = sum(st["kw_reserved"] for st in state.values())
    total_m = sum(st["kw_marginal"] for st in state.values())
    total_mw = sum(st["microwaves"] for st in state.values())
    n_agents = sum(1 for st in state.values() if st["microwaves"] > 0)
    canvas.put_text(0, 0, "⚡ MICROVIBE", "title")
    canvas.put_text(0, 1, " %4.1f kW reserved · %5.2f kW marginal · %2d microwaves · %d agent(s)"
                    % (total_r, total_m, total_mw, n_agents), "title2")
    provs = ", ".join(sorted({st["provider_label"].split(" (")[0]
                              for st in state.values() if st["microwaves"]}))
    canvas.put_text(0, canvas.H - 1,
                    " q quit · 1 ☢ ≈ 1kW ≈ 1 serving GPU · estimates: models.yaml · %s"
                    % provs[:max(0, canvas.W - 62)], "dim")


def render_grid(W, H, sim, state, snow_hl_map=None, agents=None):
    canvas = _Canvas(W, H)
    floor_y = min(sim.floor_y, H - 2)
    panel_w = panel_width(W)
    panel_x = W - panel_w

    sim._ensure_scenery(W, H, floor_y, panel_x)
    _draw_stars(canvas, sim)
    _draw_hills(canvas, sim, floor_y, panel_x)
    _draw_trees(canvas, sim, floor_y, panel_x)
    _draw_snowflakes(canvas, sim, floor_y, panel_x, snow_hl_map)
    _draw_ground_snow(canvas, sim, floor_y, panel_x, snow_hl_map)
    box_groups = {b.group for b in sim.boxes}
    socket_of = _draw_outlet_rack(canvas, state, floor_y, panel_x, panel_w,
                                  agents, box_groups)
    _draw_cables(canvas, sim, socket_of, panel_x)
    _draw_microwaves(canvas, sim, state)
    _draw_particles(canvas, sim)
    _draw_header(canvas, state)
    return canvas.grid


MODEL_REPLACEMENTS = {
    "RCP-AIaaS/": "",
    "DeepSeek-V4.1-Flash": "DS4.1-Fl",
    "Kimi-K3.1-Pro": "Kimi-K3.1",
    "GLM-5.3-Flash": "GLM5.3-Fl",
    "GLM-5.2": "GLM5.2",
    "Qwen3.5-397B-A17B": "Q3.5-397B",
    "Qwen3.6-35B-A3B": "Q3.6-35B",
    "-1017": "",
    "-reasoning": "(r)",
}


def short_model(model):
    m = model
    for original, replacement in MODEL_REPLACEMENTS.items():
        m = m.replace(original, replacement)
    if "/" in m:                      # drop any remaining org/ namespace
        m = m.rsplit("/", 1)[-1]
    return m


def _color_spec(curses_name, fallback, bold, bg_name=None, bg_fallback=None):
    """Build one curses/no-curses color-map entry with optional background."""
    color = getattr(curses, "COLOR_" + curses_name) if curses else fallback
    if bg_name:
        bg = getattr(curses, "COLOR_" + bg_name) if curses else (bg_fallback or -1)
    else:
        bg = -1
    return color, bold, bg


COLOR_MAP = {
    "title": _color_spec("YELLOW", 7, True),
    "title2": _color_spec("CYAN", 6, False),
    "floor": _color_spec("GREEN", 2, True),
    "panel": _color_spec("BLUE", 4, True),
    "socket": _color_spec("YELLOW", 3, True),
    "socket_mm": _color_spec("YELLOW", 3, True),
    "socket_sa": _color_spec("CYAN", 6, True),
    "socket_cr": _color_spec("GREEN", 2, True),
    "socket_co": _color_spec("MAGENTA", 5, True),
    "socket_kb": _color_spec("BLUE", 4, True),
    "cable": _color_spec("WHITE", 7, False),
    "mw": _color_spec("YELLOW", 3, True),
    "mw_hot": _color_spec("RED", 1, True),
    "mw_yellow": _color_spec("YELLOW", 3, True),
    "mw_cyan": _color_spec("CYAN", 6, True),
    "mw_green": _color_spec("GREEN", 2, True),
    "mw_magenta": _color_spec("MAGENTA", 5, True),
    "mw_blue": _color_spec("BLUE", 4, True),
    "mw_white": _color_spec("WHITE", 7, True),
    "steam": _color_spec("CYAN", 6, False),
    "poof": _color_spec("MAGENTA", 5, True),
    "dim": _color_spec("WHITE", 7, False),
    "star": _color_spec("WHITE", 7, False),
    "tree": _color_spec("GREEN", 2, True),       # near: bright green
    "tree_mid": _color_spec("GREEN", 2, False),   # mid: dim green
    "tree_far": _color_spec("BLUE", 4, False),     # far: dark blue-green
    "tree_snow": _color_spec("WHITE", 7, False),
    "snow": _color_spec("WHITE", 7, False),
    "snow_fill": _color_spec("WHITE", 7, False),
    "trunk": _color_spec("RED", 1, False),         # near: brown (dim red)
    "trunk_mid": _color_spec("RED", 1, False),     # mid: same brown
    "hill_far": _color_spec("WHITE", 7, False),
    "hill_mid": _color_spec("WHITE", 7, False),
    "hill_near": _color_spec("WHITE", 7, True),
}


class PrivateDisplay:
    """Assign stable, run-local labels without changing poller data."""

    def __init__(self):
        self.labels = {}

    def cards(self, agents):
        result = []
        for agent in agents:
            number = self.labels.setdefault(agent["session_id"], len(self.labels) + 1)
            result.append(dict(agent, title=f"Agent {number}", blurb="",
                               children=self.cards(agent.get("children", ()))))
        return result


def curses_main(stdscr, sim, poller, privacy=False):
    curses.curs_set(0)
    stdscr.nodelay(True)
    curses.start_color()
    curses.use_default_colors()
    pairs = {}
    for i, (name, (c, bold, bg)) in enumerate(COLOR_MAP.items(), 1):
        curses.init_pair(i, c, bg)
        pairs[name] = curses.color_pair(i) | (curses.A_BOLD if bold else 0)

    # Define gray-scale colors for snowflake-over-hill backgrounds.
    # Hill dither chars: ░≈25%, ▒≈50%, ▓≈75% white coverage.
    # Use color IDs 16+ to avoid conflict with bold/bright variants (8-15).
    # init_color(id, r, g, b) uses 0–1000 range.
    snow_hl_map = {}  # hill_char -> color name for snowflake
    if curses.can_change_color():
        gray_specs = [
            ("snow_hl_far",  16, 250, 250, 250),   # ░ light gray
            ("snow_hl_mid",  17, 500, 500, 500),   # ▒ medium gray
            ("snow_hl_near", 18, 750, 750, 750),  # ▓ near-white gray
        ]
        base_pair = len(pairs) + 1
        for idx, (name, cid, r, g, b) in enumerate(gray_specs):
            curses.init_color(cid, r, g, b)
            curses.init_pair(base_pair + idx, curses.COLOR_WHITE, cid)
            pairs[name] = curses.color_pair(base_pair + idx)
        snow_hl_map = {"░": "snow_hl_far", "▒": "snow_hl_mid", "▓": "snow_hl_near"}

    private = PrivateDisplay() if privacy else None
    agents = None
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
            agents = getattr(poller, "agents", None)
            if private and agents:
                agents = private.cards(agents)
            last_poll = now
        sim.play_w = max(20, W - 1 - panel_width(W))
        sim.floor_y = H - 2
        sim.step(0.05)
        grid = render_grid(W, H, sim, poller.state, snow_hl_map, agents)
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


SelftestState = namedtuple("SelftestState", (
    "kw_marginal", "kw_reserved", "microwaves", "active", "sessions",
    "tdp_w", "provider_label", "parent_source",
))

# Panel copy for the fake poller.agents tree (titles <=28ch, blurbs <=42ch).
AGENT_TEXT = {
    ("mattermost", "RCP-AIaaS/zai-org/GLM-5.3-Flash"):
        ("mittkog · #power", "drafting the weekly power digest"),
    ("cron", "RCP-AIaaS/zai-org/GLM-5.2"):
        ("arxiv sweep nightly", "scanning 42 papers for the digest"),
    ("subagent", "RCP-AIaaS/moonshotai/Kimi-K3.1-Pro"):
        ("Kimi · tui review", "checking the outlet panel rewrite"),
    ("subagent", "RCP-AIaaS/Qwen/Qwen3.6-35B-A3B"):
        ("Qwen · TDP audit", "verifying models.yaml numbers"),
}


def selftest_agents(state):
    """Shape scope of the fake state like usage.py's poller.agents."""
    def mkcard(group, st):
        title, blurb = AGENT_TEXT.get(group, (short_model(group[1]), ""))
        return {
            "session_id": "sess-" + group[1].rsplit("/", 1)[-1].lower(),
            "source": group[0], "model": group[1], "title": title,
            "blurb": blurb, "kw": st["kw_marginal"],
            "microwaves": st["microwaves"], "active": st["active"],
            "color_key": group[0], "children": [],
        }

    agents, by_source = [], {}
    for group, st in sorted(state.items()):
        if group[0] != "subagent":
            card = mkcard(group, st)
            agents.append(card)
            by_source.setdefault(group[0], card)
    for group, st in sorted(state.items()):
        if group[0] != "subagent":
            continue
        child = mkcard(group, st)
        parent = by_source.get(st.get("parent_source"))
        if parent is None:
            agents.append(child)
        else:
            parent["children"].append(child)
    return agents


def panel_report(W, H, state, agents, sim):
    """Independent audit: every boxed group's cable lands on its own row.

    Two checks per group that has microwaves on the floor:
      1. `socket_of[group]` must equal the row where the row *plan* puts that
         group's own head/child entry (re-derived here, not read back from
         the renderer), and that row must show its title, not a blurb.
      2. On a scratch canvas holding only the rack + cables, the entry icon
         and the cable cell at the panel edge must both carry the group's
         source color (never `cable`, never another source's color).
    Returns (report_lines, problems); problems == [] means all clean.
    """
    floor_y = min(sim.floor_y, H - 2)
    pw = panel_width(W)
    px = W - pw
    x0 = px + 1
    groups = sorted({b.group for b in sim.boxes}, key=str)

    # --- 1. row plan, walked independently of the drawing code ------------
    plan = _outlet_rows(state, agents)
    limit = floor_y - 2
    if limit >= 4 and len(plan) > limit - 4:
        plan = _outlet_rows(state, agents, separators=False)
    expected, titles, kinds, row = {}, {}, {}, 4
    for idx, spec in enumerate(plan):
        if spec["kind"] == "blurb":
            row += 1
            continue
        if row >= limit:
            for rest in plan[idx:]:
                if "group" in rest:
                    expected.setdefault(rest["group"], limit)
            break
        if spec["kind"] != "sep":
            expected.setdefault(spec["group"], row)
            titles.setdefault(spec["group"], spec["card"]["title"])
            kinds.setdefault(spec["group"], spec["kind"])
        row += 1

    canvas = _Canvas(W, H)
    socket_of = _draw_outlet_rack(canvas, state, floor_y, px, pw, agents,
                                  set(groups))
    _draw_cables(canvas, sim, socket_of, px)

    lines, problems = [], []
    for group in groups:
        ax, ay = socket_of[group]
        want = source_color(group[0])
        hot = _group_hot(state, group)
        body_col = "mw_hot" if hot else want
        row_cells = [canvas.get(x, ay) for x in range(x0, W - 1)]
        text = "".join(ch for ch, _ in row_cells).rstrip()
        icons = [i for i, (ch, _) in enumerate(row_cells) if ch == "⚡"]
        entry_col = row_cells[icons[0]][1] if icons else None
        cable_col = canvas.get(px - 1, ay)[1]
        cable_cells = sum(1 for x in range(px) if canvas.get(x, ay)[1] == want)
        # A box still falling in from above the viewport has no cable yet
        # (the renderer skips y0 < 0); only demand a terminal when one of
        # the group's boxes is actually on screen.
        on_screen = any(b.group == group and b.y + 1.6 >= 0 for b in sim.boxes)

        if expected.get(group) != ay:
            problems.append("%s: anchor row %s != planned entry row %s"
                            % (group, ay, expected.get(group)))
        if not icons:
            problems.append("%s: row %d has no entry icon (edge/fold anchor)"
                            % (group, ay))
        else:
            # Independently re-derive the ellipsised title for that row and
            # require the row to carry those exact cells after its ⚡.
            title = titles.get(group) or ""
            prefix_len = 1 if kinds.get(group) == "agent" else 4
            room = (pw - 2) - prefix_len - 6          # 6 = len("%4.1fkW")
            shown = _clip(title, max(0, room - 1))
            entry_text = "".join(ch for ch, _ in row_cells[icons[0] + 1:])
            if not entry_text.startswith(shown):
                problems.append("%s: row %d entry %r, expected title %r"
                                % (group, ay, entry_text.strip()[:28], shown))
        if entry_col != want:
            problems.append("%s: entry color %r != body color %r"
                            % (group, entry_col, want))
        if on_screen and (cable_col != want or not cable_cells):
            problems.append("%s: cable color %r at panel edge (want %r, "
                            "%d cells on row)" % (group, cable_col, want,
                                                  cable_cells))
        lines.append(
            "  %-50s row %2d  body=%-9s entry=%-9s cable=%-9s %-3s | %s"
            % ("%s/%s" % (group[0], short_model(group[1])), ay, body_col,
               entry_col, cable_col if on_screen else "(off-screen)",
               "HOT" if hot else "", text.strip()))
    return lines, problems


def selftest(args):
    """Scripted drama rendered as plain text frames — no DB, no TTY needed."""
    random.seed(20251221)      # deterministic frames: the audit must be stable
    W, H = 120, 30
    panel_w = panel_width(W)
    sim = Sim(W - 1 - panel_w, H - 2)
    power = PowerModel(args.config)
    fp = FakePoller()
    glm = ("mattermost", "RCP-AIaaS/zai-org/GLM-5.3-Flash")
    kimi = ("subagent", "RCP-AIaaS/moonshotai/Kimi-K3.1-Pro")
    sweep = ("cron", "RCP-AIaaS/zai-org/GLM-5.2")
    qwen = ("subagent", "RCP-AIaaS/Qwen/Qwen3.6-35B-A3B")
    tdp = 1200.0

    def mk(u, s, a, psrc=None):
        mw = int(math.ceil(u * tdp * 1.2 / 1000.0)) if a and u > 0 else 0
        mw = max(1, mw) if a and u > 0 else 0
        return SelftestState(
            kw_marginal=u * tdp * 1.2 / 1000.0,
            kw_reserved=mw * tdp * 1.2 / 1000.0,
            microwaves=mw,
            active=a,
            sessions=s,
            tdp_w=tdp,
            provider_label="SwissAI (CSCS, Blackwell assumed)",
            parent_source=psrc,
        )._asdict()

    def frame(g_u, g_a, k_u, k_a, s_u, s_a, q_u, q_a, evs=()):
        return list(evs), {
            glm: mk(g_u, 1, g_a),
            kimi: mk(k_u, 1, k_a, "mattermost"),
            sweep: mk(s_u, 1, s_a),
            qwen: mk(q_u, 1, q_a, "cron"),
        }

    fp.add(2.0, *frame(0.2, True, 0, False, 0.4, True, 0, False))
    fp.add(5.0, *frame(1.1, True, 0, False, 0.6, True, 0, False))
    fp.add(7.0, *frame(1.3, True, 0.6, True, 0.7, True, 0, False))
    fp.add(9.0, *frame(1.3, True, 2.4, True, 0.9, True, 0.5, True))
    fp.add(12.0, *frame(0.4, True, 0, False, 0.2, True, 0, False,
                        [("poof", kimi), ("poof", qwen)]))
    fp.add(15.0, *frame(0.1, True, 0, False, 0, False, 0, False))
    # Hot case: a *top-level* agent over the 2 kW alarm line. Its microwave
    # body must go red while its outlet row and cable stay mattermost-yellow.
    fp.add(19.0, *frame(2.6, True, 0, False, 0.3, True, 0, False))

    t, dt = 0.0, 0.05
    frames, audits, problems = [], [], []
    for ti in (2.0, 5.0, 9.5, 12.0, 15.0, 21.0):
        while t < ti:
            events, state = fp.poll(t)
            sim.apply(events, state)
            sim.step(dt)
            t += dt
        grid = render_grid(W, H, sim, fp.state, None, selftest_agents(fp.state))
        frames.append("── t=%.1fs ──\n" % t + "\n".join(
            "".join(c for c, _ in row).rstrip() for row in grid))
        lines, probs = panel_report(W, H, fp.state, selftest_agents(fp.state),
                                   sim)
        audits.append("── t=%.1fs outlets (panel_w=%d @ %d cols = %d%%) ──\n%s"
                      % (t, panel_w, W, round(100.0 * panel_w / W),
                         "\n".join(lines)))
        problems.extend("t=%.1fs %s" % (t, p) for p in probs)
        # Color dump of the panel rows themselves: runs of "color:text".
        dump = []
        for y in range(2, min(H - 1, min(sim.floor_y, H - 2) - 1)):
            row = grid[y][W - panel_w:]
            runs, cur, curc = [], "", None
            for ch, col in row:
                if col != curc:
                    if cur:
                        runs.append("%s:%r" % (curc, cur))
                    cur, curc = ch, col
                else:
                    cur += ch
            if cur:
                runs.append("%s:%r" % (curc, cur))
            dump.append("  y=%2d  " % y + "  ".join(runs))
        audits.append("── t=%.1fs panel colors ──\n%s" % (t, "\n".join(dump)))

    print("\n\n".join(frames))
    print("\n\n".join(audits))
    if problems:
        print("\nCABLE/COLOR AUDIT FAILED:\n" + "\n".join(problems))
        return 1
    print("\nCABLE/COLOR AUDIT: all %d group(s) anchored on their own row"
          % len({b.group for b in sim.boxes}))
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="microvibe — a power monitor for your Hermes agents")
    ap.add_argument("--db", default="~/.hermes/state.db")
    ap.add_argument("--config", default=None, help="models.yaml path")
    ap.add_argument("--privacy", action="store_true",
                    help="hide session titles, identifiers and activity text")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()

    if args.selftest:
        sys.exit(selftest(args))

    power = PowerModel(args.config)
    poller = UsagePoller(args.db, power,
                         window_s=power.cfg.get("activity_window_s", 20.0),
                         idle_timeout_s=power.cfg.get("idle_timeout_s", 90.0))
    sim = Sim()
    curses.wrapper(curses_main, sim, poller, args.privacy)
