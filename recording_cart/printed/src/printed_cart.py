"""
Recording cart, fully 3D-printed version. No plywood, no screws: the only bought structural
parts are four push-in stem casters. Same 480 x 480 x 700 mm envelope and same layout as the
plywood cart (../../src/recording_cart.py), whose measurements of the gear are reused here.

Each big piece (base, two wall tiers, shelf, top) is modelled whole, then cut into tiles that
fit a Bambu H2D bed. Tiles are joined by one universal part, a tapered double-headed KEY that
is tapped into a pocket straddling the seam and wedges it shut, plus round PEGS for alignment.

Frame: x across (0 = outside of the left side), y front -> back, z up from the floor. mm.

    pip install manifold3d trimesh numpy
    python3 printed_cart.py        # writes STLs to ../stl/
"""
import functools
import math
import os
import sys

import numpy as np
from manifold3d import CrossSection, JoinType, Manifold, OpType

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "src"))
import recording_cart as rc  # noqa: E402

box, W = rc.box, rc.W

# ---------------- casters: measure yours, then edit ----------------
CASTER_H = 100.0          # floor to the shoulder the stem rises from
STEM_D, STEM_L = 11.0, 22.0         # grip-ring stem (7/16 x 7/8 in, the usual office-chair size)
STEM_CLR = 0.3            # added to the bore diameter
CASTER_INSET = 45.0

# ---------------- structure ----------------
TOP_Z = 700.0
TRAY = 40.0               # depth of the base and top trays (deck + ribs)
DECK, RIB, RIB_PITCH = 3.2, 2.0, 46.0
EDGE = 12.0               # tray rim thickness
WALL = 10.0
RETURN = 30.0             # the side walls turn the front corner by this much, for stiffness
CORNER_R = 10.0
SEAM_GAP = 0.1            # each tile stops this far short of a seam, so bulged edges still close
BASE_Z1 = CASTER_H + TRAY           # base deck
TOP_Z0 = TOP_Z - TRAY               # underside of the top
TIER_Z = (BASE_Z1 + TOP_Z0) / 2     # seam between the two wall tiers
MID = W / 2
LOWER_SEAM = 300.0        # lower-tier wall seams, staggered from the upper tier's (at MID)

SHELF_Z1, SHELF_T = 512.0, 12.0
SHELF_Y1, SHELF_SEAM_Y = 440.0, 226.0
SHELF_CLR = 0.5
SHELF_MESH, SHELF_BAR, SHELF_DECK = 23.0, 2.6, 1.6    # mesh pitch, bar width, bar thickness: holes about 20 mm
SHELF_RIB = 1.7           # ribs under every second bar, spanning wall to wall; also the rim
SHELF_KEYS_Y, SHELF_KEYS_X = (120, 333), (120, 360)   # it only carries cables and a USB hub
CORBEL = 12.0
ARCH_X = (140, 204, 276, 340)          # cord arches in the back, just above the shelf

# ---------------- key + peg ----------------
KEY_T, KEY_DRAFT = 7.0, math.tan(math.radians(5))
KEY_CLR = 0.08            # pocket oversize per side: smaller = the key stands prouder
POCKET_T = 8.2            # deeper than the key, so it wedges before it bottoms out
KEY_NECK, KEY_HEAD, KEY_TIP = 7.0, 12.0, 5.0        # half-widths
KEY_U1, KEY_U2 = 14.0, 21.0                         # shoulder ends, tip
PEG_D, PEG_L, PEG_HOLE, PEG_DEPTH = 6.0, 20.0, 6.2, 10.5

# ---------------- wall lattice ----------------
CELL_W, CELL_H = 66.0, 94.0         # diamond cells, taller than wide so the bars print without supports
BAR = 2.6                           # bar thickness; the bars keep the wall's full 10 mm depth
BAND, MARGIN = 7.0, 5.0            # solid edge along every seam; solid margin around every feature

# ---------------- ballast: home-cast aluminium blocks, 1.5 x 2 x 6.25 in ----------------
BLOCK = (158.75, 50.8, 38.1)        # length, width, height as they lie in the base
BLOCK_CLR = 1.5                     # per side, because castings aren't exact
WELL_DEPTH, WELL_FLOOR, WELL_WALL = 39.5, 4.0, 3.0
WELL_X0, WELL_Y = 17.0, (73.0, 132.0)       # in the front left tile; the others mirror it
WELL_GRIP = 13.0                    # radius of the finger notch in one long side
BLOCKS_IN = ((1, 0, 0), (1, 0, 1), (0, 0, 1))   # (right?, rear?, which well) for the 3 blocks on hand: clear of the speakers

# ---------------- features ----------------
PAD_T = 18.0              # solid top thickness under the boom clamp, same as the plywood
PAD_X, PAD_Y0, PAD_Y1 = 70.0, rc.CLAMP_Y - 48, rc.CLAMP_Y + 48
HOOK_Z = 600.0            # bottom of the headphone hook's window in the right wall
HOOK_Y = rc.HP_Y
STRIP_Z0 = 592.0          # power strip, bottom: above the cord arches, out of the speakers' way
STRIP_WIN_Z = 602.0
STRIP_PLATE = 5.0
STRIP_X0 = MID - rc.BAR_L / 2
BRK_W, BRK_CAP = 24.0, 3.0
RAIL_A = 13.0             # dovetail centre from the rail's outer face
RAIL_X = (rc.IF_X0 - rc.IF_CLR - rc.RAIL_WEB + RAIL_A, rc.IF_X0 + rc.IF_W + rc.IF_CLR + rc.RAIL_WEB - RAIL_A)
DOVE_H, DOVE_W0, DOVE_W1, DOVE_CLR = 8.0, 5.0, 9.0, 0.2
RAIL_PEGS = (20.0, 95.0)

# ---------------- speakers: M-Audio Studiophile AV40, side by side in the bay under the shelf ----------------
SPK_W, SPK_H, SPK_D = 155.6, 222.3, 184.2       # one cabinet, measured: 6 1/8 x 8 3/4 x 7 1/4 in
SPK_TILT = 30.0                     # degrees the fronts point up from level
SPK_GAP, SPK_CLR = 1.0, 1.1         # between the two; at each side of the opening
SPK_LIFT = 8.0                      # lowest cabinet corner above the base deck
SPK_X0 = MID - SPK_W - SPK_GAP / 2 - SPK_CLR        # the opening in the back wall
SPK_X1 = W - SPK_X0
SPK_TOP = SHELF_Z1 - SHELF_T        # the opening runs up to here; the panel above it is its own tile
SPK_N = (math.cos(math.radians(SPK_TILT)), math.sin(math.radians(SPK_TILT)))     # (y, z) the fronts point along
SPK_B = (W - SPK_D * SPK_N[0], BASE_Z1 + SPK_LIFT)  # (y, z) of the cabinets' lowest edge; the front edge ends at y = W
SPK_SILL = SPK_B[1] + (W - WALL - SPK_B[0]) * SPK_N[1] / SPK_N[0] - 3
RIB_X = ((SPK_X0 - 6, SPK_X0 + 30), (MID - 22, MID + 22), (SPK_X1 - 30, SPK_X1 + 6))
RIB_PEGS_X, RIB_PEGS_Y = (SPK_X0 + 14, MID + 14, SPK_X1 - 14), (281.0, 445.0)
PANEL_KEYS_Z, PANEL_PEG_Z = (520, 612), 566

# ---------------- laptop: Framework Laptop 13, numbers read off Framework's own CAD ----------------
# (github.com/FrameworkComputer/Framework-Laptop-13, "Framework Laptop 13 CAD.stp"). Laptop frame:
# u across from its centre, v forward from its rear edge, h up from the bottom of its rubber feet.
LAP_X, LAP_REAR = 276.5, 245.0      # where the laptop's centre line and rear edge sit on the cart
LAP_U, LAP_V0, LAP_V1 = 148.9, -0.6, 229.7          # outline at its widest
LAP_LOW = [(-148.6, -0.6), (148.6, -0.6), (148.6, 101), (139.5, 219.5), (-139.5, 219.5), (-148.6, 101)]   # underside
LAP_H_LOW, LAP_H_HIGH, LAP_H_DECK = 2.7, 9.4, 12.8  # underside, height of the widest outline, keyboard deck
LAP_CLR = 1.0                       # gap all round
LAP_DEPTH = 8.0                     # the feet stand this far below the top surface
LAP_FLOOR = TOP_Z - LAP_DEPTH
LAP_GRILLE = (-86.5, 86.5, 47.0, 80.0)              # fan intake in the underside, plus 3 mm
LAP_SPK_V = (154.0, 200.0)          # the laptop's own speakers fire down along the front of both sides
LAP_PORTS_V, LAP_PORT_H = (42.8, 83.4), 6.2         # port centres along each side, and their height
PORT_Y = (LAP_REAR - LAP_PORTS_V[1] - 16, LAP_REAR - LAP_PORTS_V[0] + 16)      # plug channels
EXH_U, EXH_Y, EXH_DEPTH = 130.0, (LAP_REAR - 12, LAP_REAR + 25), 15.0          # trough behind the hinge
TOP_SEAM_Y, TOP_PITCH = 276.0, 40.0                 # the laptop sits wholly on the two front tiles
TOP_KEYS_Y, TOP_KEYS_X = (50, 140, 225, 330, 430), (50, 175, 305, 430)

# the plywood cart's cable dock, with its slots moved to where the ports really are
rc.DOCK_PITCH, rc.CABLE_Z = LAP_PORTS_V[1] - LAP_PORTS_V[0], LAP_PORT_H
rc.DOCK_W = rc.DOCK_PITCH + 26.0
rc.DOCK_SLOTS_Y = (13.0, 13.0 + rc.DOCK_PITCH)
DOCK_Y = LAP_REAR - LAP_PORTS_V[1] - 13.0

# key positions: along the sides (y) and the back (x) at each horizontal seam
KEYS_SIDE = {"base": (60, 190, 340, 440), "tier": (60, 180, 270, 350, 440), "top": (130, 200, 440)}
KEYS_SIDE_RIGHT_EXTRA = {"base": (), "tier": (), "top": (320,)}
KEYS_BACK = {"base": (60, 190, 270, 360, 430), "tier": (60, 420), "top": (60, 180, 300, 420)}
PEGS_SIDE = {"base": (110, 390), "tier": (120, 390), "top": (60, 255)}
PEGS_BACK = {"base": (120, 400), "tier": (32, 448), "top": (120, 360)}
SEAM_Z = {"base": BASE_Z1, "tier": TIER_Z, "top": TOP_Z0}


def union(ms):
    return Manifold.batch_boolean(ms, OpType.Add)


def place(m, u, w, at):
    """Local (x, y, z) -> (u, w x u, w), moved to `at`."""
    u, w = np.array(u, float), np.array(w, float)
    v = np.cross(w, u)
    return m.transform(np.column_stack([u, v, w, np.array(at, float)]))


# ---------------- key ----------------
def _key_solid(t, clr, tip_clr, above=0.0):
    """Double-headed wedge, face at z = 0, going down to -t, 5 degrees of draft."""
    e = tip_clr
    half = [(-0.01, -KEY_NECK), (KEY_U1, -KEY_HEAD), (KEY_U1 + e, -KEY_HEAD), (KEY_U2 + e, -KEY_TIP),
            (KEY_U2 + e, KEY_TIP), (KEY_U1 + e, KEY_HEAD), (KEY_U1, KEY_HEAD), (-0.01, KEY_NECK)]
    full = CrossSection([half]) + CrossSection([[(-x, -y) for x, y in half]])
    big = CrossSection.square([200, 200]).translate([0, -100])
    out = []
    for sx in (0, -200):
        def slab(z):
            cs = full.offset(clr + z * KEY_DRAFT, JoinType.Miter) ^ big.translate([sx, 0])
            return Manifold.extrude(cs, 0.001).translate([0, 0, z])
        out.append(Manifold.batch_hull([slab(above), slab(-t)]))
    return out[0] + out[1]


def key():
    k = _key_solid(KEY_T, 0, 0)
    return k - rc.cyl_z(12, 0, -20, 40, 4.0, 24)      # hook hole for pulling it back out


def pocket():
    return _key_solid(POCKET_T, KEY_CLR, 0.8, above=0.5)


def peg(d=PEG_D):
    """Prints lying on its flat."""
    c = Manifold.cylinder(PEG_L - 2, d / 2, d / 2, 40).translate([0, 0, 1]) \
        + Manifold.cylinder(1.001, d / 2 - 0.8, d / 2, 40) \
        + Manifold.cylinder(1, d / 2, d / 2 - 0.8, 40).translate([0, 0, PEG_L - 1])
    c = c.rotate([0, 90, 0])
    return c ^ box(-1, PEG_L + 1, -d, d, -d / 2 + 0.5, d)


def hole(at, axis, depth=PEG_DEPTH, d=PEG_HOLE):
    """Hole of +-depth about a seam."""
    c = Manifold.cylinder(2 * depth, d / 2, d / 2, 40, True)
    if axis == "x":
        c = c.rotate([0, 90, 0])
    elif axis == "y":
        c = c.rotate([90, 0, 0])
    return c.translate(list(at))


def key_places():
    """(position, u axis, outward normal) of every key."""
    out = []
    for s, z in SEAM_Z.items():
        out += [((0, y, z), (0, 0, 1), (-1, 0, 0)) for y in KEYS_SIDE[s]]
        out += [((W, y, z), (0, 0, 1), (1, 0, 0)) for y in KEYS_SIDE[s] + KEYS_SIDE_RIGHT_EXTRA[s]]
        out += [((x, W, z), (0, 0, 1), (0, 1, 0)) for x in KEYS_BACK[s]]
    out += [((x, W, z), (1, 0, 0), (0, 1, 0)) for x in (SPK_X0, SPK_X1) for z in PANEL_KEYS_Z]
    dn = (0, 0, -1)
    out += [((MID, y, CASTER_H), (1, 0, 0), dn) for y in (50, 175, 305, 430)]
    out += [((x, MID, CASTER_H), (0, 1, 0), dn) for x in (50, 175, 305, 430)]
    out += [((MID, y, TOP_Z0), (1, 0, 0), dn) for y in TOP_KEYS_Y]
    out += [((x, TOP_SEAM_Y, TOP_Z0), (0, 1, 0), dn) for x in TOP_KEYS_X]
    z = SHELF_Z1 - SHELF_T
    out += [((MID, y, z), (1, 0, 0), dn) for y in SHELF_KEYS_Y]
    out += [((x, SHELF_SEAM_Y, z), (0, 1, 0), dn) for x in SHELF_KEYS_X]
    return out


def all_pockets():
    p = pocket()
    return union([place(p, u, w, at) for at, u, w in key_places()])


def all_peg_holes():
    h = []
    for s, z in SEAM_Z.items():
        h += [hole((x, y, z), "z") for y in PEGS_SIDE[s] for x in (WALL / 2, W - WALL / 2)]
        h += [hole((x, W - WALL / 2, z), "z") for x in PEGS_BACK[s]]
        h += [hole((x, WALL / 2, z), "z") for x in (22, W - 22)]
    for x in (WALL / 2, W - WALL / 2):                       # vertical wall seams
        h += [hole((x, LOWER_SEAM, z), "y") for z in (200, 340)] + [hole((x, MID, z), "y") for z in (450, 610)]
    y = W - WALL / 2
    h += [hole((LOWER_SEAM, y, 200), "x")] + [hole((x, y, PANEL_PEG_Z), "x") for x in (SPK_X0, SPK_X1)]
    h += [hole((x, yy, BASE_Z1), "z") for x in RIB_PEGS_X for yy in RIB_PEGS_Y]        # speaker ribs to the base
    # shelf to corbels
    h += [hole((x, yy, SHELF_Z1 - SHELF_T), "z") for x in (WALL + 6, W - WALL - 6) for yy in (100, 350)]
    return union(h)


# ---------------- trays (base, top) and shelf ----------------
def _tray(x0, x1, y0, y1, z0, z1, cx, cy, edge, keys_x, keys_y, pitch=RIB_PITCH):
    """Deck on top, ribs below. cx, cy: the seams. keys_*: key centres along each seam."""
    deck = box(x0, x1, y0, y1, z1 - DECK, z1)
    m = [deck]
    m += [box(x0, x0 + edge, y0, y1, z0, z1), box(x1 - edge, x1, y0, y1, z0, z1),
          box(x0, x1, y0, y0 + edge, z0, z1), box(x0, x1, y1 - edge, y1, z0, z1),
          box(cx - 5, cx + 5, y0, y1, z0, z1), box(x0, x1, cy - 5, cy + 5, z0, z1)]
    for k in range(1, 9):
        for s in (-1, 1):
            x, y = cx + s * k * pitch, cy + s * k * pitch
            if x0 + edge < x < x1 - edge:
                m.append(box(x - RIB / 2, x + RIB / 2, y0, y1, z0, z1))
            if y0 + edge < y < y1 - edge:
                m.append(box(x0, x1, y - RIB / 2, y + RIB / 2, z0, z1))
    m += [box(cx - 26, cx + 26, y - 17, y + 17, z0, z1) for y in keys_x]
    m += [box(x - 17, x + 17, cy - 26, cy + 26, z0, z1) for x in keys_y]
    return union(m)


def _rounded(z0, z1):
    r = CORNER_R
    cs = CrossSection([[(r, r), (W - r, r), (W - r, W - r), (r, W - r)]]).offset(r, JoinType.Round, 2, 96)
    return Manifold.extrude(cs, z1 - z0).translate([0, 0, z0])


def base():
    m = _tray(0, W, 0, W, CASTER_H, BASE_Z1, MID, MID, EDGE, (50, 175, 305, 430), (50, 175, 305, 430))
    for x in (CASTER_INSET, W - CASTER_INSET):
        for y in (CASTER_INSET, W - CASTER_INSET):
            m = m + rc.cyl_z(x, y, CASTER_H, TRAY, 42)
            m = m - caster_bore().translate([x, y, CASTER_H])
    m = m + union([rc.cyl_z(x, y, BASE_Z1 - 15, 15, 14) for x in RIB_PEGS_X for y in RIB_PEGS_Y])
    m = m ^ _rounded(CASTER_H, BASE_Z1)
    voids, shells = [], []
    for right, rear, k in all_wells():
        v, sh = well(right, rear, k)
        voids.append(v)
        shells.append(sh)
    return m + union(shells) - union(voids)


def all_wells():
    return [(a, b, k) for a in (0, 1) for b in (0, 1) for k in (0, 1)]


def well_rect(right, rear, k):
    """x0, x1, y0, y1 of a ballast well."""
    x0, y0 = WELL_X0, WELL_Y[k]
    x1, y1 = x0 + BLOCK[0] + 2 * BLOCK_CLR, y0 + BLOCK[1] + 2 * BLOCK_CLR
    if right:
        x0, x1 = W - x1, W - x0
    if rear:
        y0, y1 = W - y1, W - y0
    return x0, x1, y0, y1


def well(right, rear, k):
    """(void, shell) of a well open at the base's deck. The block drops in from above; the notch
    leaves room for a finger to lift it out."""
    x0, x1, y0, y1 = well_rect(right, rear, k)
    outer_low = (k == 0) != bool(rear)          # the notch faces away from the neighbouring well
    yn = (y0 + 3 if outer_low else y1 - 3)
    cs = CrossSection([[(x0, y0), (x1, y0), (x1, y1), (x0, y1)]]) + CrossSection.circle(WELL_GRIP, 48).translate([(x0 + x1) / 2, yn])
    z0 = BASE_Z1 - WELL_DEPTH
    void = Manifold.extrude(cs, WELL_DEPTH + 1).translate([0, 0, z0])
    shell = Manifold.extrude(cs.offset(WELL_WALL, JoinType.Round, 2, 48), WELL_DEPTH + WELL_FLOOR).translate([0, 0, z0 - WELL_FLOOR])
    return void, shell


def ballast():
    out = []
    for w in BLOCKS_IN:
        x0, x1, y0, y1 = well_rect(*w)
        z = BASE_Z1 - WELL_DEPTH
        out.append(box(x0 + BLOCK_CLR, x1 - BLOCK_CLR, y0 + BLOCK_CLR, y1 - BLOCK_CLR, z, z + BLOCK[2]))
    return union(out)


def caster_bore():
    r = (STEM_D + STEM_CLR) / 2
    return Manifold.cylinder(STEM_L + 3, r, r, 64).translate([0, 0, -1]) + Manifold.cylinder(1.5, r + 1.5, r, 64)


def dovetail(clr, length):
    """Section in (x, z), wide side up, running along +y from 0."""
    pts = [(-DOVE_W0 - clr, -0.01), (DOVE_W0 + clr, -0.01), (DOVE_W1 + clr, DOVE_H + clr), (-DOVE_W1 - clr, DOVE_H + clr)]
    return rc.A_TO_X(rc.extrude_profile(pts, length), [[1, 0, 0], [0, 0, 1], [0, 1, 0]])


def _dove_solid(clr, length):
    m = dovetail(clr, length)
    return m if m.volume() > 0 else m.mirror([0, 1, 0]).translate([0, length, 0])


def top():
    m = _tray(0, W, 0, W, TOP_Z0, TOP_Z, MID, TOP_SEAM_Y, EDGE, TOP_KEYS_Y, TOP_KEYS_X, TOP_PITCH)
    shell, void = laptop_bay()
    m = m + shell                      # before the rails, whose channels cut through its walls
    # 4i4 rails: solid blocks with a dovetail channel, open at the front
    for x in RAIL_X:
        m = m + box(x - 16, x + 16, 0, 126, TOP_Z0, TOP_Z)
        m = m - _dove_solid(DOVE_CLR, rc.RAIL_LEN + 1.5).translate([x, -1, TOP_Z0])
        m = m - union([hole((x, y, TOP_Z0 + DOVE_H), "z", 9.0) for y in RAIL_PEGS])
    # boom clamp pad: 18 mm solid, framed by full-depth ribs
    m = m + box(0, PAD_X + 4, PAD_Y0 - 4, PAD_Y1 + 4, TOP_Z0, TOP_Z)
    m = m - box(-1, PAD_X, PAD_Y0, PAD_Y1, TOP_Z0 - 1, TOP_Z - PAD_T)
    # grommet hole with a collar
    gx, gy = rc.TOP_GROMMET
    m = m + rc.cyl_z(gx, gy, TOP_Z0, TRAY, rc.GROMMET_D + 6, 96)
    m = m - rc.cyl_z(gx, gy, TOP_Z0 - 1, TRAY + 2, rc.GROMMET_D, 96)
    # cable dock pegs
    for x, y in dock_pegs():
        m = m + rc.cyl_z(x, y, TOP_Z0, TRAY, 14)
    m = (m - void) ^ _rounded(TOP_Z0, TOP_Z)
    return m - union([rc.cyl_z(x, y, LAP_FLOOR - PEG_DEPTH, 30, PEG_D, 40) for x, y in dock_pegs()])


def _lap_xy(pts):
    """Laptop (u, v) -> cart (x, y), corners rounded like the laptop's."""
    cs = CrossSection([[(LAP_X + u, LAP_REAR - v) for u, v in pts][::-1]])
    return cs.offset(-8, JoinType.Miter).offset(8, JoinType.Round, 2, 64)


def laptop_shape(clr=0.0, up=0.0, floor=LAP_H_LOW):
    """The laptop's base, grown sideways by clr; the underside tapers in toward the front."""
    u, v0, v1 = LAP_U, LAP_V0, LAP_V1
    low = _lap_xy(LAP_LOW).offset(clr, JoinType.Round, 2, 64)
    high = _lap_xy([(-u, v0), (u, v0), (u, v1), (-u, v1)]).offset(clr, JoinType.Round, 2, 64)
    slab = lambda cs, h, t: Manifold.extrude(cs, t).translate([0, 0, LAP_FLOOR + h])
    return Manifold.batch_hull([slab(low, floor, 0.01), slab(high, LAP_H_HIGH, 0.01)]) + slab(high, LAP_H_HIGH, LAP_H_DECK - LAP_H_HIGH + up)


def laptop_bay():
    """(shell, void) of everything cut into the top for the laptop."""
    x0, x1 = LAP_X - LAP_U - LAP_CLR, LAP_X + LAP_U + LAP_CLR
    zf, zt = LAP_FLOOR, TOP_Z + 5
    voids = [laptop_shape(LAP_CLR, 5, 0.0),
             box(x1 - 20, W + 1, *PORT_Y, zf, zt)]                    # right plugs, open to the dock and the edge
    ramp = lambda pts, a, b: rc.A_TO_X(Manifold.extrude(CrossSection.hull_points(pts), b - a), [[1, 0, 0], [0, 0, 1], [0, 1, 0]]).translate([0, a, 0])
    voids.append(ramp([(x0 + 20, zf), (x0 + 20, zt), (x0 - 45 - (zt - zf), zt), (x0 - 45, zf)], *PORT_Y))      # left plugs
    ys = (LAP_REAR - LAP_SPK_V[1], LAP_REAR - LAP_SPK_V[0])
    for e, s in ((x0, -1), (x1, 1)):                                  # sound ramps beside the speakers
        voids.append(ramp([(e - s * 12, zf), (e + s * 4, zf), (e + s * (4 + zt - zf), zt), (e - s * 12, zt)], *ys))
    y0, y1 = EXH_Y                                                    # exhaust: down behind the hinge, then up a 45 degree ramp
    ze = TOP_Z - EXH_DEPTH
    ex = Manifold.extrude(CrossSection.hull_points([(y0, ze), (y1 - EXH_DEPTH, ze), (y1 + 5, zt), (y0, zt)]), 2 * EXH_U)
    voids.append(rc.A_TO_X(ex, [[0, 0, 1], [1, 0, 0], [0, 1, 0]]).translate([LAP_X - EXH_U, 0, 0]))
    u0, u1, v0, v1 = LAP_GRILLE
    grille = (LAP_X + u0, LAP_X + u1, LAP_REAR - v1, LAP_REAR - v0)
    # a floor under each void, and a wall down to the bed round its edge, so nothing hangs in mid-air
    shells = []
    for v in voids:
        b = v.bounding_box()
        out = (v ^ box(-9, W + 9, -9, W + 9, 0, TOP_Z)).project().offset(2.4, JoinType.Miter)
        shells += [Manifold.extrude(out, TOP_Z - b[2] + DECK).translate([0, 0, b[2] - DECK]),
                   Manifold.extrude(out - out.offset(-2.4, JoinType.Miter), TRAY).translate([0, 0, TOP_Z0])]
    g0, g1, g2, g3 = grille
    shells.append(box(g0 - 2.4, g1 + 2.4, g2 - 2.4, g3 + 2.4, TOP_Z0, LAP_FLOOR))
    return union(shells), union(voids + [box(*grille, TOP_Z0 - 1, TOP_Z)])


def laptop():
    """The Framework 13 in its recess, lid open."""
    feet = [box(LAP_X + a, LAP_X + b, LAP_REAR - d, LAP_REAR - c, LAP_FLOOR, LAP_FLOOR + LAP_H_LOW + 0.5)
            for a, b, c, d in ((-112, 112, 28, 34), (-128, -102, 202, 208), (102, 128, 202, 208))]
    lid = box(-148, 148, 0, 5, -6, 224).rotate([-18, 0, 0]).translate([LAP_X, LAP_REAR - 6, LAP_FLOOR + 11])
    return union([laptop_shape() - box(LAP_X - 130, LAP_X + 130, LAP_REAR - 9, LAP_REAR + 9, 0, 999), lid] + feet)


def shelf():
    """A light mesh, not a tray: flat bars on the bed, shallow ribs one way, solid only at keys and pegs."""
    x0, x1, y0, y1 = WALL + SHELF_CLR, W - WALL - SHELF_CLR, WALL + SHELF_CLR, SHELF_Y1
    z0, z1, zd, b, t = SHELF_Z1 - SHELF_T, SHELF_Z1, SHELF_Z1 - SHELF_DECK, SHELF_BAR / 2, SHELF_RIB
    sx, sy = MID, SHELF_SEAM_Y
    m = [box(x0, x0 + t, y0, y1, z0, z1), box(x1 - t, x1, y0, y1, z0, z1), box(x0, x1, y0, y0 + t, z0, z1),
         box(x0, x1, y1 - t, y1, z0, z1), box(sx - t, sx + t, y0, y1, z0, z1), box(x0, x1, sy - t, sy + t, z0, z1)]
    for k in range(-10, 11):
        x, y = sx + k * SHELF_MESH, sy + k * SHELF_MESH
        if k and x0 < x - b and x + b < x1:
            m.append(box(x - b, x + b, y0, y1, zd, z1))
        if k and y0 < y - b and y + b < y1:
            m.append(box(x0, x1, y - b, y + b, zd, z1))
            if k % 2 == 0:
                m.append(box(x0, x1, y - t / 2, y + t / 2, z0, z1))
    m += [box(sx - 25, sx + 25, y - 16, y + 16, z0, z1) for y in SHELF_KEYS_Y]
    m += [box(x - 16, x + 16, sy - 25, sy + 25, z0, z1) for x in SHELF_KEYS_X]
    m += [rc.cyl_z(x, y, z0, SHELF_T, 12) ^ box(x0, x1, 0, W, 0, 999) for x in (WALL + 6, W - WALL - 6) for y in (100, 350)]
    return union(m)


# ---------------- walls ----------------
def _house(c, z0, w, straight, axis, depth0, depth1):
    """Window with a 45 degree pointed top, so it prints upright without supports."""
    h = w / 2
    pts = [(c - h, z0), (c + h, z0), (c + h, z0 + straight), (c + 2, z0 + straight + h - 2),
           (c - 2, z0 + straight + h - 2), (c - h, z0 + straight)]
    m = rc.extrude_profile(pts, depth1 - depth0)
    if axis == "x":       # through a side wall: a -> y, b -> z, c -> x
        return rc.A_TO_X(m, [[0, 0, 1], [1, 0, 0], [0, 1, 0]]).translate([depth0, 0, 0])
    m = rc.A_TO_X(m, [[1, 0, 0], [0, 0, 1], [0, 1, 0]])      # a -> x, b -> z, c -> y
    return m.translate([0, depth0, 0])


def walls():
    z0, z1 = BASE_Z1, TOP_Z0
    m = _rounded(z0, z1) - box(WALL, W - WALL, WALL, W - WALL, z0 - 1, z1 + 1) \
        - box(RETURN, W - RETURN, -1, WALL + 1, z0 - 1, z1 + 1)
    # shelf corbels: a straight face, then 45 degrees back to the wall
    zc = SHELF_Z1 - SHELF_T
    prof = [(0, zc), (0, zc - 12 - CORBEL), (CORBEL, zc - 12), (CORBEL, zc)]
    c = rc.A_TO_X(rc.extrude_profile(prof, SHELF_Y1 - WALL), [[1, 0, 0], [0, 0, 1], [0, 1, 0]])
    m = m + c.translate([WALL - 0.01, WALL, 0]) + c.mirror([1, 0, 0]).translate([W - WALL + 0.01, WALL, 0])
    cuts = []
    # cord arches into the cable bay, just above the shelf
    cuts += [_house(x, 528, 56, 30, "y", W - WALL - 1, W + 1) for x in ARCH_X]
    cuts.append(box(SPK_X0, SPK_X1, W - WALL - 1, W + 1, SPK_SILL, SPK_TOP))       # the speakers' opening
    # boom clamp notch + mic cable hole (left)
    cuts.append(box(-1, WALL + 1, rc.CLAMP_Y - rc.NOTCH_W / 2, rc.CLAMP_Y + rc.NOTCH_W / 2, rc.TOP_Z0 - rc.NOTCH_H, z1 + 1))
    cuts.append(_house(rc.CABLE_HOLE_Y, 575, rc.CABLE_HOLE_W, 48, "x", -1, WALL + 1))
    # hook-on windows: headphone hook (right), power strip brackets (back)
    cuts.append(box(W - WALL - 1, W + 1, HOOK_Y - 21, HOOK_Y + 21, HOOK_Z, HOOK_Z + 31))
    for x in bracket_x():
        cuts.append(box(x - 1, x + BRK_W + 1, W - WALL - 1, W + 1, STRIP_WIN_Z, STRIP_WIN_Z + 25))
    return m - union(cuts) - lattice()


def _rect(a0, a1, z0, z1):
    return CrossSection([[(a0, z0), (a1, z0), (a1, z1), (a0, z1)]])


def _cells(a0, a1, z0, z1):
    """Diamond openings covering the rectangle."""
    f = 1 - BAR * math.hypot(CELL_W, CELL_H) / (CELL_W * CELL_H)     # shrink that leaves bars BAR thick
    w, h = CELL_W / 2 * f, CELL_H / 2 * f
    out, ca, cz = [], (a0 + a1) / 2, (z0 + z1) / 2
    for i in range(-14, 15):
        for j in range(-10, 11):
            if (i + j) % 2 == 0:
                x, z = ca + i * CELL_W / 2, cz + j * CELL_H / 2
                out.append([(x - w, z), (x, z - h), (x + w, z), (x, z + h)])
    return CrossSection(out) ^ _rect(a0, a1, z0, z1)


def unsupported(openings, z0, z1, dz=0.5):
    """Walks up a wall and finds material that starts in mid-air: (kind, from, to, z, held on the left?).
    A bridge (held at both ends) is fine up to 42 mm; a cantilever or island is not."""
    solid = _rect(0, W, z0, z1) - openings

    def spans(z):
        return sorted((p[:, 0].min(), p[:, 0].max()) for p in (solid ^ _rect(-1, W + 1, z, z + 0.01)).to_polygons())

    out, below = [], spans(z0 + 0.1)
    for z in np.arange(z0 + 0.1 + dz, z1, dz):
        now = spans(z)
        for a, b in now:
            edge, gaps = a, []
            for c, d in below:
                if d > a and c < b:
                    if c > edge:
                        gaps.append((edge, c, edge > a, True))
                    edge = max(edge, d)
            if b > edge:
                gaps.append((edge, b, edge > a, False))
            for g0, g1, left, right in gaps:
                n = int(left) + int(right)
                if g1 - g0 > (42 if n == 2 else 2):
                    out.append((("island", "cantilever", "long bridge")[n], float(g0), float(g1), float(z), bool(left)))
        below = now
    return out


def wall_levels(wall):
    """z ranges printed as separate pieces."""
    return ((BASE_Z1, TIER_Z), (SPK_TOP, TOP_Z0)) if wall == "back" else ((BASE_Z1, TIER_Z), (TIER_Z, TOP_Z0))


@functools.lru_cache(None)
def _open(wall):
    """2D openings (along the wall, z) of 'left', 'right' or 'back'."""
    back = wall == "back"
    keys = {s: KEYS_BACK[s] if back else KEYS_SIDE[s] + (KEYS_SIDE_RIGHT_EXTRA[s] if wall == "right" else ()) for s in SEAM_Z}
    pegs = PEGS_BACK if back else PEGS_SIDE
    lo, hi = (18.0 if back else RETURN - 6), W - 18.0
    keep = []
    for s, z in SEAM_Z.items():
        keep += [_rect(a - KEY_HEAD - 4, a + KEY_HEAD + 4, z - KEY_U2 - 5, z + KEY_U2 + 5) for a in keys[s]]
        keep += [_rect(a - 7, a + 7, z - 15, z + 15) for a in pegs[s]]
    for z in (200,) if back else (200, 340):
        keep.append(_rect(LOWER_SEAM - 15, LOWER_SEAM + 15, z - 7, z + 7))
    for z in () if back else (450, 610):
        keep.append(_rect(MID - 15, MID + 15, z - 7, z + 7))
    g = MARGIN
    if back:
        keep.append(_rect(SPK_X0 - 1, SPK_X1 + 1, SPK_SILL - BAND, SPK_TOP + BAND))           # speaker opening
        keep += [_rect(0, SPK_X0 + BAND, SPK_SILL - BAND, TOP_Z0), _rect(SPK_X1 - BAND, W, SPK_SILL - BAND, TOP_Z0)]   # solid posts
        keep += [_rect(x - 26, x + 26, z - KEY_HEAD - 4, z + KEY_HEAD + 4) for x in (SPK_X0, SPK_X1) for z in PANEL_KEYS_Z]
        keep += [_rect(x - 15, x + 15, PANEL_PEG_Z - 7, PANEL_PEG_Z + 7) for x in (SPK_X0, SPK_X1)]
        keep.append(_rect(min(ARCH_X) - 28 - g, max(ARCH_X) + 28 + g, 528 - g, 528 + 30 + 28 + g))              # cord arches
        keep += [_rect(x - 1 - g, x + BRK_W + 1 + g, STRIP_Z0 - 8, STRIP_WIN_Z + 25 + g) for x in bracket_x()]
    else:
        keep.append(_rect(0, SHELF_Y1, SHELF_Z1 - SHELF_T - 12 - CORBEL - 2, SHELF_Z1 - SHELF_T + 3))    # shelf ledge
        if wall == "left":
            keep.append(_rect(rc.CABLE_HOLE_Y - 16 - g, rc.CLAMP_Y + rc.NOTCH_W / 2 + g, rc.TOP_Z0 - rc.NOTCH_H - g, TOP_Z0))
        else:
            keep.append(_rect(HOOK_Y - 21 - g, HOOK_Y + 21 + g, HOOK_Z - 58, HOOK_Z + 31 + g))
    out = CrossSection()
    if back:
        spans = [(BASE_Z1, SPK_SILL, lo, LOWER_SEAM - BAND), (BASE_Z1, SPK_SILL, LOWER_SEAM + BAND, hi),
                 (SPK_TOP, TOP_Z0, SPK_X0 + BAND, SPK_X1 - BAND)]
    else:
        spans = [(z0, z1, a0, a1) for z0, z1, seam in ((BASE_Z1, TIER_Z, LOWER_SEAM), (TIER_Z, TOP_Z0, MID))
                 for a0, a1 in ((lo, seam - BAND), (seam + BAND, hi))]
    for z0, z1, a0, a1 in spans:
        out = out + _cells(a0, a1, z0 + BAND, z1 - BAND)
    for k in keep:
        out = out - k
    out = out.offset(-2.5, JoinType.Round, 2, 24).offset(2.5, JoinType.Round, 2, 24)      # no slivers, rounded corners
    # where a solid patch would start in mid-air, grow a 55 degree gusset under it (a post under an island)
    for _ in range(12):
        bad = [b for z0, z1 in wall_levels(wall) for b in unsupported(out, z0, z1)]
        if not bad:
            break
        for kind, a0, a1, z, held_left in bad:
            z += 0.6
            if kind == "cantilever":
                root, tip = (a0, a1) if held_left else (a1, a0)
                back_ = root + (4 if root < tip else -4) * -1
                drop = 1.43 * abs(tip - root) + 2
                g = CrossSection.hull_points([(back_, z), (tip, z), (tip, z - 0.8), (root, z - drop), (back_, z - drop)])
            else:
                m = (a0 + a1) / 2
                g = CrossSection.hull_points([(a0, z), (a1, z), (m + 3, z - 1.43 * (a1 - a0) / 2), (m - 3, z - 1.43 * (a1 - a0) / 2)]) \
                    + _rect(m - 3, m + 3, z - 45, z)
            out = out - g
    return out


def lattice():
    d = WALL + 2                    # right through; the solid margins keep it off the ledges and corners
    side = [[0, 0, 1], [1, 0, 0], [0, 1, 0]]
    return (rc.A_TO_X(Manifold.extrude(_open("left"), d), side).translate([-1, 0, 0])
            + rc.A_TO_X(Manifold.extrude(_open("right"), d), side).translate([W - WALL - 1, 0, 0])
            + rc.A_TO_X(Manifold.extrude(_open("back"), d), [[1, 0, 0], [0, 0, 1], [0, 1, 0]]).translate([0, W - WALL - 1, 0]))


# ---------------- hang-on parts ----------------
def _hanger(pts_front, throat, lip):
    """Profile (a = out from the wall's outer face, b = up from the window's bottom edge):
    a tongue through the wall with a lip that drops behind it."""
    g = WALL + 0.6
    return CrossSection([pts_front]) + CrossSection([[(-g - 7, -lip), (-g, -lip), (-g, 0), (0.01, 0), (0.01, throat), (-g - 7, throat)]])


def headphone_hook():
    L, t, lip = rc.HP_ARM, rc.HP_ARM_T, rc.HP_LIP
    front = [(0, -55), (6, -55), (6, -36), (36, -t), (L - 6, -t), (L, -t + 6), (L, lip), (L - t, lip), (L - t, 0), (6, 0),
             (6, 12), (0, 12)]
    return Manifold.extrude(_hanger(front, 12, 15), rc.HP_W)


def hook_in_place():
    m = rc.A_TO_X(headphone_hook(), [[1, 0, 0], [0, 0, -1], [0, 1, 0]])
    return m.translate([W, HOOK_Y + rc.HP_W / 2, HOOK_Z])


def bracket_x():
    return STRIP_X0 - BRK_CAP, STRIP_X0 + rc.BAR_L + BRK_CAP - BRK_W


def strip_bracket():
    """A cap for one end of the power strip. It slides on endwise, the strip's own tab passing
    through the slot behind the cap, then strip and brackets hook into the back together."""
    p, d, h = STRIP_PLATE, rc.BAR_T + 0.6, rc.BAR_H + 0.6
    b0 = STRIP_Z0 - STRIP_WIN_Z
    b1, a1 = b0 + h, p + d
    front = [(0, b0 - 5), (a1 + 4, b0 - 5), (a1 + 4, b0 + 5), (a1, b0 + 5), (a1, b0), (p, b0), (p, b1), (a1, b1),
             (a1, b1 - 1.5), (a1 + 3, b1 + 1.5), (a1 + 3, b1 + 3), (0, b1 + 3)]
    m = Manifold.extrude(_hanger(front, 10, 12), BRK_W)
    return m + box(p + 5, a1 + 0.01, b0 - 0.01, b1 + 0.01, 0, BRK_CAP - 0.3)


def bracket_in_place(side):
    m = rc.A_TO_X(strip_bracket(), [[0, 0, 1], [1, 0, 0], [0, 1, 0]])      # a -> y, b -> z, c -> x
    if side < 0:
        return m.translate([bracket_x()[0], W, STRIP_WIN_Z])
    return m.mirror([1, 0, 0]).translate([bracket_x()[1] + BRK_W, W, STRIP_WIN_Z])


def rail():
    """Right-hand 4i4 rail, standing on its front end like the plywood cart's, with a dovetail
    on the flange instead of screws. (a, b, c) = (from the web inward, up, along the rail)."""
    w, h, L, ft = rc.RAIL_WEB, rc.RAIL_H, rc.RAIL_LEN, rc.RAIL_FLANGE_T
    lw, lt = rc.RAIL_LEDGE_W, rc.RAIL_LEDGE_T
    m = rc.extrude_profile([(0, 0), (w + lw, 0), (w + lw, lt), (w, lt), (w, h - ft), (w + 20, h - ft), (w + 20, h), (0, h)], L)
    m = m + rc.extrude_profile([(RAIL_A - DOVE_W0, h - 0.01), (RAIL_A + DOVE_W0, h - 0.01),
                                (RAIL_A + DOVE_W1, h + DOVE_H), (RAIL_A - DOVE_W1, h + DOVE_H)], L)
    m = m + rc.extrude_profile([(w - 0.01, lt - 0.01), (w + lw, lt - 0.01), (w + lw, lt + rc.RAIL_STOP_H),
                                (w - 0.01, lt + rc.RAIL_STOP_H)], rc.RAIL_STOP).translate([0, 0, L - rc.RAIL_STOP])
    for c in RAIL_PEGS:
        m = m - hole((RAIL_A, h, c), "y", 20)
    return m


def rail_in_place(side):
    m = rc.A_TO_X(rail(), [[-1, 0, 0], [0, 0, 1], [0, 1, 0]])
    z = TOP_Z0 - rc.RAIL_H
    if side > 0:
        return m.translate([RAIL_X[1] + RAIL_A, 0, z])
    return m.mirror([1, 0, 0]).translate([RAIL_X[0] - RAIL_A, 0, z])


def dock_pegs():
    return [(W - rc.DOCK_L + x, DOCK_Y + rc.DOCK_W / 2) for x in (8.0, rc.DOCK_L - 8.0)]


def cable_dock():
    m = rc.cable_dock()
    for x in (8.0, rc.DOCK_L - 8.0):         # fill the plywood version's screw holes, add blind peg holes
        m = m + rc.cyl_z(x, rc.DOCK_W / 2, 0, rc.DOCK_H, 11)
        m = m - rc.cyl_z(x, rc.DOCK_W / 2, -1, PEG_DEPTH + 1, PEG_D, 40)
    return m


# ---------------- speakers ----------------
def _spk(d, h):
    """(y, z) of a point d forward of the cabinets' back and h up from their underside."""
    return SPK_B[0] + d * SPK_N[0] - h * SPK_N[1], SPK_B[1] + d * SPK_N[1] + h * SPK_N[0]


def speaker_ribs():
    """Three wedges standing on the base deck. The cabinets lie on the slope and lean against the
    stop; the back stays open between the ribs for the bass port and the cables."""
    y1, z0 = W - WALL - 4, BASE_Z1
    slope = _spk((y1 - SPK_B[0]) / SPK_N[0], 0)
    outline = CrossSection([[(268, z0), (y1, z0), (y1, slope[1]), SPK_B, _spk(0, 50), _spk(-8, 50)]])
    inner = outline.offset(-6, JoinType.Miter)
    for y in (355, 405):
        inner = inner - _rect(y - 2.5, y + 2.5, 0, 999)
    for y in RIB_PEGS_Y:
        inner = inner - _rect(y - 8, y + 8, 0, z0 + 14)
    inner = inner.offset(-2, JoinType.Round, 2, 24).offset(2, JoinType.Round, 2, 24)
    frame = outline - inner
    cheek = outline + CrossSection([[_spk(-8, 0), _spk((y1 - SPK_B[0]) / SPK_N[0], 0), _spk((y1 - SPK_B[0]) / SPK_N[0] - 20, 25), _spk(-8, 25)]])
    cheek = (cheek ^ _rect(0, y1, z0, 999)) - inner
    out = {}
    for n, (x0, x1), side in zip(("left", "middle", "right"), RIB_X, (-1, 0, 1)):
        def run(cs, a, b):
            return rc.A_TO_X(Manifold.extrude(cs, b - a), [[0, 0, 1], [1, 0, 0], [0, 1, 0]]).translate([a, 0, 0])
        m = run(frame, x0, x1)
        if side:
            m = m + (run(cheek, x0, x0 + 5.5) if side < 0 else run(cheek, x1 - 5.5, x1))
        out[f"speaker_rib_{n}"] = m
    return out


def speakers():
    """(cabinets, drivers) for the pictures and the overlap check; 0.2 mm off the ribs."""
    cab, drv = [], []
    for x in (MID - SPK_GAP / 2 - SPK_W, MID + SPK_GAP / 2):
        c = box(x, x + SPK_W, 0, SPK_D, 0, SPK_H)
        for z, d in ((78, 112), (178, 44)):
            c = c - Manifold.cylinder(3, d / 2, d / 2, 64).rotate([-90, 0, 0]).translate([x + SPK_W / 2, SPK_D - 2, z])
            drv.append(Manifold.cylinder(1.5, d / 2, d / 2 - 4, 64).rotate([-90, 0, 0]).translate([x + SPK_W / 2, SPK_D - 2, z]))
        cab.append(c)
    y, z = _spk(0.2, 0.2)
    return tuple(union(m).rotate([SPK_TILT, 0, 0]).translate([0, y, z]) for m in (cab, drv))


# ---------------- cutting into tiles ----------------
def _quad(m, sx, sy, z0, z1):
    """Cuts at x = sx and y = sy; each tile stops SEAM_GAP short of the seams."""
    g, out = SEAM_GAP, {}
    for fy, (y0, y1) in (("front", (-50, sy - g)), ("rear", (sy + g, W + 50))):
        for fx, (x0, x1) in (("left", (-50, sx - g)), ("right", (sx + g, W + 50))):
            out[f"{fy}_{fx}"] = m ^ box(x0, x1, y0, y1, z0, z1)
    return out


def tiles():
    """Every tile in place on the cart."""
    cut = all_pockets() + all_peg_holes()
    out = {}
    for name, m, sx, sy in (("base", base(), MID, MID), ("shelf", shelf(), MID, SHELF_SEAM_Y), ("top", top(), MID, TOP_SEAM_Y)):
        out.update({f"{name}_{k}": v for k, v in _quad(m - cut, sx, sy, 0, 999).items()})
    w = walls() - cut
    out.update({f"wall_lower_{k}": v for k, v in _quad(w, LOWER_SEAM, LOWER_SEAM, 0, TIER_Z).items()})
    g, y = SEAM_GAP, W - WALL - 1
    out["wall_upper_back"] = w ^ box(SPK_X0 + g, SPK_X1 - g, y, W + 1, SPK_TOP, 999)
    w = w - box(SPK_X0 - g, SPK_X1 + g, y, W + 1, TIER_Z, 999)
    out.update({f"wall_upper_{k}": v for k, v in _quad(w, MID, MID, TIER_Z, 999).items()})
    return out


def small_in_place():
    pegs = all_peg_holes()
    return {**{n: m - pegs for n, m in speaker_ribs().items()}, "interface_rail_right": rail_in_place(1), "interface_rail_left": rail_in_place(-1),
            "headphone_hook": hook_in_place(), "cable_dock": cable_dock().translate([W - rc.DOCK_L, DOCK_Y, LAP_FLOOR]),
            "strip_bracket_left": bracket_in_place(-1), "strip_bracket_right": bracket_in_place(1)}


def keys_in_place():
    """Seated flush (they really stop within about a millimetre of flush)."""
    k = key()
    return union([place(k, u, w, at) for at, u, w in key_places()])


def peg_count():
    return len(all_peg_holes().decompose()) + 2 * len(RAIL_PEGS) + 2          # + rails, dock


def fit_test():
    """A pair of wall-like coupons (one key, one peg) and a caster socket."""
    p = place(pocket(), (0, 0, 1), (0, 1, 0), (0, WALL, 30))
    b = box(-20, 32, 0, WALL, 0, 60) - p - hole((24, WALL / 2, 30), "z")
    a = b ^ box(-99, 99, -9, 99, 0, 30 - SEAM_GAP)
    c = (b ^ box(-99, 99, -9, 99, 30 + SEAM_GAP, 60)).translate([0, 0, -30 - SEAM_GAP])
    s = (rc.cyl_z(0, 0, 0, STEM_L + 6, 30) - caster_bore()).rotate([180, 0, 0]).translate([0, 0, STEM_L + 6])
    return union([a, c.translate([0, 25, 0]), s.translate([55, 18, 0])])


def print_parts():
    """name -> (Manifold in print orientation, quantity)."""
    out = {}
    for n, m in tiles().items():
        up = n.startswith(("wall", "top_front"))            # trays print deck-down, except where the laptop sits
        out[n] = (m if up else m.rotate([180, 0, 0]), 1)
    out["wall_upper_back"] = (out["wall_upper_back"][0].rotate([0, 0, 45]), 1)  # long and thin: diagonal on the bed
    for n, m in small_in_place().items():
        if n.startswith("speaker_rib"):                    # on their sides, cheek down
            out[n] = (m.rotate([0, 90 if n.endswith("right") else -90, 0]), 1)
    out["interface_rail_right"] = (rail(), 1)
    out["interface_rail_left"] = (rail().mirror([1, 0, 0]), 1)
    out["headphone_hook"] = (headphone_hook(), 1)
    out["cable_dock"] = (cable_dock(), 1)
    out["strip_bracket_left"] = (strip_bracket(), 1)
    out["strip_bracket_right"] = (strip_bracket().mirror([1, 0, 0]), 1)
    out["key"] = (key().rotate([180, 0, 0]), len(key_places()))
    out["peg"] = (peg(), peg_count())
    out["fit_test"] = (fit_test(), 1)
    return out


def on_bed(m):
    b = m.bounding_box()
    return m.translate([-b[0], -b[1], -b[2]])


def context():
    """The gear, moved from the plywood cart's positions to this one's."""
    c = rc.context()
    dz = TOP_Z0 - rc.TOP_Z0
    c["scarlett"] = c["scarlett"].translate([0, 0, dz])
    c["scarlett_knobs"] = c["scarlett_knobs"].translate([0, 0, dz])
    c["headphones"] = c["headphones"].translate([0, 0, HOOK_Z - rc.HP_ARM_Z + 11]) - hook_in_place()   # soft band, resting on the arm
    for k in ("power_bar", "outlets"):
        c[k] = c[k].translate([0, STRIP_PLATE + 0.3, STRIP_Z0 + 0.3 - rc.BAR_Z0])
    r = CASTER_H * 0.375
    cas = []
    for x in (CASTER_INSET, W - CASTER_INSET):
        for y in (CASTER_INSET, W - CASTER_INSET):
            cas += [rc.cyl_z(x, y, CASTER_H - 1, STEM_L + 1, STEM_D), rc.cyl_z(x, y, CASTER_H - 22, 22, 30),
                    Manifold.cylinder(26, r, r, 64).rotate([90, 0, 0]).translate([x, y + 13, r])]
    c["casters"] = union(cas)
    c["ballast"], c["laptop"] = ballast(), laptop()
    c["speakers"], c["speaker_drivers"] = speakers()
    return c


def main():
    out = os.path.join(HERE, "..", "stl")
    os.makedirs(out, exist_ok=True)
    for name, (m, qty) in print_parts().items():
        m = on_bed(m)
        rc.to_trimesh(m).export(os.path.join(out, f"{name}.stl"))
        b = m.bounding_box()
        print(f"{name:26s} x{qty:<3d} {b[3]:6.1f} x {b[4]:6.1f} x {b[5]:6.1f} mm  solid {m.volume() / 1000:7.1f} cm3")


if __name__ == "__main__":
    main()
