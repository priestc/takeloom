"""
Stream Deck + kick-drum saddle: a TPU tray that sits on top of a bass drum shell and holds
the Stream Deck +'s stand base, so the deck can be reached from the drum throne while recording.

Shape: a shallow tray. The underside is a concave cylinder that matches the shell, so the tray
sits flush and can't rock. The top is a flat floor with a pocket for the stand base:
  - left/right walls (across the drum) are vertical, LIP_SIDE tall;
  - front/back walls (along the drum's axis, toward the heads) are 45-degree ramps, LIP_END tall.
The ramps are there so the part prints standing on end with no supports (see below), and they
center the deck: to slide out front or back it has to climb a ramp.

Print orientation: on end (the drum-axis direction is vertical on the bed). Every surface is then
either vertical or a 45-degree ramp, so it needs no supports — which matters with TPU.

Use frame: shell top at the origin, x across the drum (the curved direction), y along the drum's
axis (toward the heads), z up.

    pip install manifold3d trimesh numpy
    python3 kick_saddle.py            # writes STLs to ../stl/
"""
import math
import os

import numpy as np
from manifold3d import Manifold

# ---------------- the drum ----------------
SHELL_DIAMETER_IN = 23.75          # measured across the shell (a 24" kick)
SHELL_R = SHELL_DIAMETER_IN * 25.4 / 2

# ---------------- the Stream Deck + stand base ----------------
BASE_W = 140.0                     # stand base footprint, square (Elgato: 140 x 140 mm)
CLEAR = 0.5                        # per side: TPU stretches, so a snug pocket is fine
POCKET = BASE_W + 2 * CLEAR        # pocket size at the floor

# ---------------- the tray ----------------
FLOOR = 3.0                        # floor thickness at the crown of the shell
LIP_SIDE = 8.0                     # left/right wall height above the floor
LIP_END = 6.0                      # front/back ramp height above the floor (45 degrees)
WALL_SIDE = 3.5                    # left/right wall thickness
WALL_END = 2.0                     # front/back wall thickness at the top of the ramp

W = POCKET + 2 * WALL_SIDE                  # across the drum (x)
D = POCKET + 2 * (LIP_END + WALL_END)       # along the drum (y)
EDGE_DROP = SHELL_R - math.sqrt(SHELL_R ** 2 - (W / 2) ** 2)   # how far the shell falls away at the edges
Z_BOT = -EDGE_DROP
Z_TOP = FLOOR + LIP_SIDE

SEG = 512


def box(x0, x1, y0, y1, z0, z1):
    return Manifold.cube([x1 - x0, y1 - y0, z1 - z0]).translate([x0, y0, z0])


def saddle():
    body = box(-W / 2, W / 2, -D / 2, D / 2, Z_BOT, Z_TOP)
    # the shell: a cylinder along y whose top is at the origin
    shell = (Manifold.cylinder(D + 20, SHELL_R, SHELL_R, SEG, True)
             .rotate([90, 0, 0])
             .translate([0, 0, -SHELL_R]))
    body = body - shell
    # the pocket: vertical sides in x, 45-degree ramps in y
    p = POCKET / 2
    floor = box(-p, p, -p, p, FLOOR, FLOOR + 0.01)
    ramp_top = box(-p, p, -(p + LIP_END), p + LIP_END, FLOOR + LIP_END, Z_TOP + 1)
    pocket = Manifold.batch_hull([floor, ramp_top])
    # the front/back walls stop at the top of the ramp; only the side walls go higher
    above_ends = box(-p, p, -D, D, FLOOR + LIP_END, Z_TOP + 1)
    return body - pocket - above_ends


def fit_test(depth=22.0):
    """The first `depth` mm of the print: checks the curve on the drum and the pocket width
    against the stand base, for a few grams of TPU."""
    return saddle() ^ box(-W, W, -D / 2 - 1, -D / 2 + depth, Z_BOT - 1, Z_TOP + 1)


def print_pose(m):
    """Stand it on end: +y becomes +z, sitting on the bed."""
    m = m.rotate([90, 0, 0])
    lo = np.array(m.bounding_box()[:3])
    return m.translate([0, 0, -lo[2]])


def to_trimesh(m):
    import trimesh
    mesh = m.to_mesh()
    return trimesh.Trimesh(vertices=np.asarray(mesh.vert_properties)[:, :3], faces=np.asarray(mesh.tri_verts))


def main():
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "stl")
    os.makedirs(out, exist_ok=True)
    for name, part in (("kick_saddle", saddle()), ("kick_saddle_fit_test", fit_test())):
        to_trimesh(print_pose(part)).export(os.path.join(out, name + ".stl"))
    s = saddle()
    print(f"shell R {SHELL_R:.1f} mm | tray {W:.1f} x {D:.1f} mm | edge drop {EDGE_DROP:.1f} mm | "
          f"height {Z_TOP - Z_BOT:.1f} mm at the edges, {Z_TOP:.1f} at the crown | volume {s.volume() / 1000:.0f} cm3")


if __name__ == "__main__":
    main()
