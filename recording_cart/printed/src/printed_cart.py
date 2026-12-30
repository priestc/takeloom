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
LAP_X, LAP_REAR = MID, 328.0         # its centre line and rear edge on the cart: as far back as the boom clamp lets the left USB slide go
LAP_U, LAP_V0, LAP_V1 = 148.9, -0.6, 229.7          # outline at its widest
LAP_LOW = [(-148.6, -0.6), (148.6, -0.6), (148.6, 101), (139.5, 219.5), (-139.5, 219.5), (-148.6, 101)]   # underside
LAP_H_LOW, LAP_H_HIGH, LAP_H_DECK = 2.7, 9.4, 12.8  # underside, height of the widest outline, keyboard deck
LAP_CLR = 1.0                       # gap all round
LAP_DEPTH = 13.0                    # the feet stand this far below the top surface: room for a finger hole over the USB plugs, and level with the keyboard deck
LAP_FLOOR = TOP_Z - LAP_DEPTH
LAP_GRILLE = (-86.5, 86.5, 47.0, 80.0)              # fan intake in the underside, plus 3 mm
LAP_SPK_V = (154.0, 200.0)          # the laptop's own speakers fire down along the front of both sides
LAP_PORTS_V, LAP_PORT_H = (42.8, 83.4), 6.2         # port centres along each side, and their height
PORT_Y = (LAP_REAR - LAP_PORTS_V[1] - 16, LAP_REAR - LAP_PORTS_V[1] + 6.4)     # open channels at the front ports; the USB cradles take the room behind
LAP_PAD = 0.3                       # gap at the locating pads, which stop the laptop shifting under the USB slides
LAP_SLACK = {"side": 0.42, "rear": 0.60, "front": 2.92}     # how far inside the outline above the real laptop is, at the pads
EXH_U, EXH_Y, EXH_DEPTH = 130.0, (LAP_REAR - 12, LAP_REAR + 29), 19.0          # trough behind the hinge
TOP_SEAM_Y, TOP_PITCH = 222.0, 40.0                 # in front of the USB slides and the fan intake
TOP_KEYS_Y, TOP_KEYS_X = (50, 165, 300, 370, 440), (50, 175, 305, 430)

# ---------------- USB slides: one at the rear port on each side ----------------
# Slide frame: s outward from the laptop's side, t toward the back, z up. The left one is mirrored.
# Each plug's body, length x width x thickness, and the width of its strain relief. The bodies are
# measured, the strain reliefs scaled off a photo.
PLUGS = {"hub": (19.76, 12.37, 6.43, 6.5),          # Sabrent: 0.778 x 0.487 x 0.253 in
         "charger": (18.62, 10.59, 6.81, 7.9)}      # Ainope, the straight end: 0.733 in up to where the boot tapers x 0.417 x 0.268 in
PLUG_TAPER = {"charger": [(0.0, 10.6), (2.7, 10.4), (7.0, 8.6), (11.0, 7.9)]}       # boot: (distance behind the body, width), scaled off a photo
PLUG_SIDE = {1: "hub", -1: "charger"}               # as drawn: hub on the right, charger on the left
PLUG_TIP = 6.65                     # metal tip
PLUG_GAP = {"hub": 1.2, "charger": 1.0}             # between the plug's body and the laptop when plugged in: measured with gap_gauge()
USB_LIP = {k: round(v - 0.2, 2) for k, v in PLUG_GAP.items()}          # the front wall, in that gap, which pulls the plug out
USB_TRAVEL = 11.0
PLUG_TUNE = {"hub": (0.0, 0.0), "charger": (0.0, 0.0)}      # if a plug misses its port: mm toward the back, mm up. Only that cradle changes
USB_Y, USB_Z = LAP_REAR - LAP_PORTS_V[0], LAP_FLOOR + LAP_PORT_H                # port centre
USB_ZC = LAP_FLOOR + 1.0            # underside of the cradle: the track's floor is above the surface the laptop stands on
USB_ZR = USB_ZC + 3.8               # top of the track
USB_CLR, USB_SIDE = 0.2, 0.3        # sliding clearance: under the cradle, and each side
USB_S0, USB_S1 = 0.2, 27.0          # cradle front and back when plugged in
USB_S2 = USB_S1 + USB_TRAVEL        # where the pulled-back cradle meets the end of the track
USB_TW, USB_FOOT = 10.5, 2.6        # cradle: half width, centred on the plug; the foot is this much wider each way
USB_FINGER, USB_FINGER_D = (2.8, 24.4, 8.5), 2.8     # finger hole, right over the plug: s range and half width, below its rim; depth
USB_CEIL = {"hub": 8.4, "charger": 8.6}              # roof of the plug's pocket above the cradle's underside: whole 0.2 mm layers
# How hard the charger's cradle grips: (each side, by small ribs on the plug's metal body; each side, by the opening at the
# back on the plug's soft boot). The metal can't give, so the press fit is on the boot. None: as measured, which held the
# hub's plug snugly
USB_GRIPS = {"d": (0.20, 0.3), "e": (0.20, 0.6), "f": (0.20, 0.9), "g": (None, 0.6)}
USB_GRIP = {"hub": None, "charger": "e"}             # change it to the best one of the test print
# The cable's way down inside the table: two quarter circles, each (s where it leaves level, radius). The cable lies
# on the first, which starts flush with the track's floor; the second is the roof. A whole plug can be threaded through.
USB_BEND, USB_OVER = (USB_S2 - 4.0, 23.0), (USB_S2 + 5.0, 37.0)
USB_TUN_HW, USB_TUN_R = 7.0, 3.5    # half width, corner radius
USB_MOUTH = (USB_BEND[0] + USB_BEND[1], USB_OVER[0] + USB_OVER[1])          # opening in the underside, s range
USB_ROOF = 1.6                      # tabletop left over the tunnel
USB_LOAD = 27.0                     # the cradle goes in from the laptop recess, this far in from plugged in
LID_W, LID_BEVEL = 7.7, 1.2         # sliding lid, underneath: half width inside, and how much narrower its outer face is
LID_T, LID_CLR = 1.58, 0.15         # its thickness, and the slot's, is 8 layers of 0.2 mm: one layer more play was loose. Clearance each side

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
    return (m - void) ^ _rounded(TOP_Z0, TOP_Z)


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
    voids = [laptop_shape(LAP_CLR, 5, 0.0) - union([p - laptop_shape(LAP_PAD - LAP_SLACK[k], 5, 0.0) for k, p in laptop_pads().items()])]
    ramp = lambda pts, a, b: rc.A_TO_X(Manifold.extrude(CrossSection.hull_points(pts), b - a), [[1, 0, 0], [0, 0, 1], [0, 1, 0]]).translate([0, a, 0])
    for e, s in ((x0, -1), (x1, 1)):                                  # room for plugs in the front ports
        voids.append(ramp([(e - s * 20, zf), (e - s * 20, zt), (e + s * (45 + zt - zf), zt), (e + s * 45, zf)], *PORT_Y))
    ys = (LAP_REAR - LAP_SPK_V[1], LAP_REAR - LAP_SPK_V[0])
    for e, s in ((x0, -1), (x1, 1)):                                  # sound ramps beside the speakers
        voids.append(ramp([(e - s * 12, zf), (e + s * 4, zf), (e + s * (4 + zt - zf), zt), (e - s * 12, zt)], *ys))
    y0, y1 = EXH_Y                                                    # exhaust: down behind the hinge, then up a 45 degree ramp
    ze = TOP_Z - EXH_DEPTH
    ex = Manifold.extrude(CrossSection.hull_points([(y0, ze), (y1 - EXH_DEPTH, ze), (y1 + 5, zt), (y0, zt)]), 2 * EXH_U)
    voids.append(rc.A_TO_X(ex, [[0, 0, 1], [1, 0, 0], [0, 1, 0]]).translate([LAP_X - EXH_U, 0, 0]))
    voids.append(box(LAP_X - LAP_U - 1, LAP_X + LAP_U + 1, LAP_REAR - 9, LAP_REAR + 12, zf + 8, zt))      # the open lid's bottom corners
    for side in (1, -1):
        voids.append(usb_place(usb_track(zt), side))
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
    f, m1, hw = USB_BEND[0], USB_MOUTH[1], USB_TUN_HW + 1.8
    shells += [usb_place(box(f - 2.4, m1 + 6, -hw - 2.4, hw + 2.4, TOP_Z0, TOP_Z), side) for side in (1, -1)]
    shells.append(box(g0 - 2.4, g1 + 2.4, g2 - 2.4, g3 + 2.4, TOP_Z0, LAP_FLOOR))
    return union(shells), union(voids + [box(*grille, TOP_Z0 - 1, TOP_Z)] + [usb_place(usb_tunnel(), side) for side in (1, -1)])


def laptop_pads():
    """Where the recess closes in on the laptop: two pads on each side of it, clear of the ports and speakers."""
    at = lambda u0, u1, v0, v1: box(LAP_X + u0, LAP_X + u1, LAP_REAR - v1, LAP_REAR - v0, LAP_FLOOR, TOP_Z)
    return {"side": union([at(s * 142 - 9, s * 142 + 9, a, b) for s in (-1, 1) for a, b in ((9, 17), (118, 128))]),
            "rear": union([at(s * 135 - 3, s * 135 + 3, -5, 5) for s in (-1, 1)]) ^ box(0, W, 0, W, 0, LAP_FLOOR + 8),
            "front": union([at(s * 90 - 5, s * 90 + 5, 212, 235) for s in (-1, 1)])}


def laptop():
    """The Framework 13 in its recess, lid open."""
    feet = [box(LAP_X + a, LAP_X + b, LAP_REAR - d, LAP_REAR - c, LAP_FLOOR, LAP_FLOOR + LAP_H_LOW + 0.5)
            for a, b, c, d in ((-112, 112, 28, 34), (-128, -102, 202, 208), (102, 128, 202, 208))]
    lid = box(-148, 148, 0, 5, -6, 224).rotate([-18, 0, 0]).translate([LAP_X, LAP_REAR - 6, LAP_FLOOR + 11])
    ports = union([usb_place(box(-8, 1, -4.6, 4.6, USB_Z - 1.7, USB_Z + 1.7), side) for side in (1, -1)])
    trim = union([p - laptop_shape(-LAP_SLACK[k]) for k, p in laptop_pads().items()])
    return union([laptop_shape() - ports - trim - box(LAP_X - 130, LAP_X + 130, LAP_REAR - 9, LAP_REAR + 9, 0, 999), lid] + feet)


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


# ---------------- USB slides ----------------
def usb_place(m, side):
    """Slide frame -> cart, on the right (1) or left (-1) of the laptop, which is a mirror image."""
    return (m if side > 0 else m.mirror([1, 0, 0])).translate([LAP_X + side * LAP_U, USB_Y, 0])


def _along_s(pts, s0, s1):
    """A (t, z) outline extruded along s."""
    return rc.A_TO_X(Manifold.extrude(CrossSection.hull_points(pts), s1 - s0), [[0, 0, 1], [1, 0, 0], [0, 1, 0]]).translate([s0, 0, 0])


def _across(pts, hw):
    """An (s, z) outline extruded across the slide."""
    return rc.A_TO_X(Manifold.extrude(CrossSection.hull_points(pts), 2 * hw), [[1, 0, 0], [0, 0, 1], [0, 1, 0]]).translate([0, -hw, 0])


def _usb_foot(s0, s1, c=0.0):
    """The cradle's dovetail foot; with c, the track it runs in."""
    z, f, b, e = USB_ZC, -USB_TW - c, USB_TW + c, USB_FOOT
    return _along_s([(f - e, z - min(c, USB_CLR)), (b + e, z - min(c, USB_CLR)), (b + e, USB_ZR - e), (b, USB_ZR), (f, USB_ZR), (f - e, USB_ZR - e)], s0, s1)


def usb_track(zt):
    """What is cut from the tabletop for one slide: a dovetail track and the pocket above it, open to the laptop recess,
    where the cradle goes in. A short ramp leads up from the recess's floor."""
    c, e = USB_SIDE, USB_FOOT
    ramp = _across([(-1, LAP_FLOOR), (LAP_CLR, LAP_FLOOR), (LAP_CLR + 1.2, USB_ZC - USB_CLR + 0.01), (-1, USB_ZC - USB_CLR + 0.01)], USB_TW + e + c)
    return union([_usb_foot(0, USB_S2, c), ramp, box(0, USB_S2, -USB_TW - c, USB_TW + c, USB_ZR - 0.01, zt)])


def usb_tunnel():
    """The cable's hidden way from the back of the pocket, round a smooth bend and out of the tabletop's underside."""
    (c0, r0), (c1, r1), hw, rc_ = USB_BEND, USB_OVER, USB_TUN_HW, USB_TUN_R
    z0, z1 = USB_ZC - USB_CLR - r0, TOP_Z - USB_ROOF - r1            # the circles' centres
    a = np.linspace(0, np.pi / 2, 49)
    low = [(c0 + r0 * math.sin(t), z0 + r0 * math.cos(t)) for t in a]
    high = [(c1 + r1 * math.sin(t), z1 + r1 * math.cos(t)) for t in a]
    # carried on past both ends, then trimmed, so the rounding below leaves the ends alone
    side = CrossSection([[(c0 - 30, low[0][1])] + low + [(low[-1][0], TOP_Z0 - 30), (high[-1][0], TOP_Z0 - 30)] + high[::-1] + [(c0 - 30, high[0][1])]])
    slab = lambda cs, t0, t1: rc.A_TO_X(Manifold.extrude(cs, t1 - t0), [[1, 0, 0], [0, 0, 1], [0, 1, 0]]).translate([0, t0, 0])
    parts = [slab(side, -hw + rc_, hw - rc_)]
    q = np.sin(np.linspace(0, np.pi / 2, 25))                       # rounded corners, in thin slices across
    for u0, u1 in zip(q, q[1:]):
        cs = side.offset(-rc_ * (1 - math.sqrt(1 - ((u0 + u1) / 2) ** 2)), JoinType.Round, 2, 64)
        for k in (1, -1):
            t = sorted((k * (hw - rc_ + rc_ * u0), k * (hw - rc_ + rc_ * u1)))
            parts.append(slab(cs, t[0] - 0.001, t[1] + 0.001))
    m = union(parts)
    m = m ^ box(c0, 200, -50, 50, TOP_Z0 - 1, TOP_Z)
    # both openings flare, like a trumpet
    flare = lambda x: 6.0 - math.sqrt(36.0 - (4.2 - x) ** 2)
    foot = m.slice(TOP_Z0 + 0.01)
    bell = [Manifold.extrude(foot.offset(flare(x), JoinType.Round, 2, 48), 0.21).translate([0, 0, TOP_Z0 + x - 0.01]) for x in np.arange(0, 4.2, 0.2)]
    head = m.transform([[0, 1, 0, 0], [0, 0, 1, 0], [1, 0, 0, 0]]).slice(USB_S2 + 0.01)              # the outline (t, z) at the pocket's end wall
    clip = CrossSection.square([80, TOP_Z - USB_ROOF - USB_ZC + USB_CLR]).translate([-40, USB_ZC - USB_CLR])
    bell += [rc.A_TO_X(Manifold.extrude(head.offset(flare(x), JoinType.Round, 2, 48) ^ clip, 0.21), [[0, 0, 1], [1, 0, 0], [0, 1, 0]]).translate([USB_S2 + x - 0.01, 0, 0])
             for x in np.arange(0, 4.2, 0.2)]
    return (m + union(bell)).simplify(0.03)


BENCH = (LAP_CLR, USB_S2 + 9, 35.0)         # the test table: s range, half width


@functools.lru_cache(None)
def usb_bench():
    """The cart's track in a block that stands on the same flat surface as the laptop, with its top at the tabletop's
    height. Two feelers touch the laptop's side, which puts it as far away as on the cart. The cable leaves through an
    open groove instead of the tunnel."""
    s0, s1, w = BENCH
    m = box(s0, s1, -w, w, LAP_FLOOR, TOP_Z) + union([box(0, s0 + 1, t, t + 6, LAP_FLOOR, TOP_Z) for t in (-w, w - 6)])
    z = USB_ZC - USB_CLR
    groove = box(USB_S2 - 1, s1 + 1, -USB_TUN_HW, USB_TUN_HW, z, TOP_Z + 1)
    flare = _across([(s1 - 0.8, z + 0.01), (s1 + 1, z + 0.01), (s1 + 1, z - 0.6)], USB_TUN_HW)
    return m - usb_track(TOP_Z + 5) - groove - flare


def usb_tune(plug):
    """PLUG_TUNE in the slide frame."""
    return [0, *PLUG_TUNE[plug]]


def _usb_lid(s0, s1, c=0.0):
    z, w, b = USB_ZC, LID_W + c, LID_BEVEL
    return _along_s([(-w, z + LID_T), (w, z + LID_T), (w, z + b), (w - b, z), (-w + b, z), (-w, z + b)], s0, s1)


def _usb_catch(s, c=0.0):
    """Where the lid clicks: a ridge on the cradle, a notch in the lid."""
    z = USB_ZC + LID_T
    return union([_across([(s - 0.9 - c, z + 0.01), (s + 0.9 + c, z + 0.01), (s + 0.2 + c, z - 0.4 - c / 2), (s - 0.2 - c, z - 0.4 - c / 2)], 1.4).translate([0, k * 6.4, 0]) for k in (1, -1)])


def _loft(rect, r, profile):
    """A smooth solid from a rounded rectangle (s0, s1, t0, t1) that grows by the given amounts at the given heights.
    `profile`: (z, growth along s, growth along t), bottom to top."""
    def at(z, a, b):
        s0, s1, t0, t1 = rect[0] - a, rect[1] + a, rect[2] - b, rect[3] + b
        q = max(0.2, min(r + (a + b) / 2, (s1 - s0) / 2 - 0.05, (t1 - t0) / 2 - 0.05))
        cs = CrossSection.square([s1 - s0 - 2 * q, t1 - t0 - 2 * q]).translate([s0 + q, t0 + q]).offset(q, JoinType.Round, 2, 64)
        return Manifold.extrude(cs, 0.001).translate([0, 0, z])
    rings = [at(*p) for p in profile]
    return union([Manifold.batch_hull([a, b]) for a, b in zip(rings, rings[1:])])


def _usb_scoop():
    """The hollow for a fingertip: upright ends to push against, with a rounded rim, and a floor that curves up into them."""
    s0, s1, w = USB_FINGER
    depth, floor, rim, a = USB_FINGER_D, 1.2, 0.6, np.linspace(0, np.pi / 2, 13)
    low = [(TOP_Z - depth + floor * (1 - math.cos(t)), floor * (math.sin(t) - 1), floor * (math.sin(t) - 1)) for t in a]
    high = [(TOP_Z - rim + rim * math.sin(t), rim * (1 - math.cos(t)), rim * (1 - math.cos(t))) for t in a]
    return _loft((s0, s1, -w, w), 6.0, low + high + [(TOP_Z + 1, rim, rim)])


def usb_cradle(plug, grip=None):
    """The cradle, plugged in: a block flush with the tabletop, centred on the plug, with a finger hole right over it, so a push
    or pull is in line with the plug. The plug goes in from underneath, behind the thin front wall, which pulls it out again;
    usb_lid slides in under it from the laptop end. `grip`: one of USB_GRIPS, instead of the plug's own."""
    length, width, thick, relief = PLUGS[plug]
    side, press = USB_GRIPS.get(grip or USB_GRIP[plug], (None, 0.0))
    gap, half, down, top_ = PLUG_GAP[plug], width / 2 + 0.12, USB_ZC - 9, USB_ZC + USB_CEIL[plug]
    s0, s1, r = gap - USB_LIP[plug], USB_S1, relief / 2 + 0.15
    back = gap + length + 0.15
    hollow = [box(gap, back, -half, half, down, top_), box(-1, gap + 0.1, -4.35, 4.35, down, USB_Z + 1.4), box(back - 1, s1 + 1, -r, r, down, top_)]
    taper = PLUG_TAPER.get(plug, [])
    if taper:                                  # the opening for the boot: narrower than the boot, but wide at the bottom, where it's pressed in
        hollow.pop()
        d = [0.0, 0.6] + [d for d, _ in taper[1:]]
        wide = [np.interp(x, *zip(*taper)) / 2 + 0.15 for x in d]
        tight = [w - 0.15 - (press if x else 0) for x, w in zip(d, wide)]             # it steps in right behind the metal body, which then has a shoulder to push on
        z0, z1 = USB_Z - thick / 2, USB_Z - thick / 2 + 2.5
        for i in range(len(d) - 1):
            at = lambda w, z, h: Manifold.extrude(CrossSection.hull_points([(back + d[i] - 0.01, -w[i]), (back + d[i] - 0.01, w[i]), (back + d[i + 1], w[i + 1]), (back + d[i + 1], -w[i + 1])]), h).translate([0, 0, z])
            hollow += [at(wide, down, z0 - down), Manifold.batch_hull([at(wide, z0 - 0.01, 0.01), at(tight, z1, 0.01)]), at(tight, z1, top_ - z1)]
    hollow = union(hollow)
    if side is not None:                       # upright ribs, thinner at the bottom, where the plug comes in
        at = lambda k, s, tip, z0, z1: Manifold.extrude(CrossSection.hull_points([(s - 0.7, k * (half + 0.3)), (s + 0.7, k * (half + 0.3)), (s + 0.25, k * tip), (s - 0.25, k * tip)]), z1 - z0).translate([0, 0, z0])
        z = USB_Z - thick / 2
        for k in (1, -1):
            for s in (gap + 3.5, gap + 9.0, gap + 14.5):
                tip = width / 2 - side
                hollow = hollow - at(k, s, tip, z + 2.0, top_ + 1) - Manifold.batch_hull([at(k, s, tip, z + 2.0, z + 2.01), at(k, s, half, z, z + 0.01)])
    hollow = hollow.translate(usb_tune(plug))
    m = _usb_foot(s0, s1) + box(s0, s1, -USB_TW, USB_TW, USB_ZR - 0.01, TOP_Z)
    return m - hollow - _usb_lid(-1, s1 - 1.5, LID_CLR) + (_usb_catch(s1 - 4) - hollow) - _usb_scoop()


def usb_lid():
    """A flat cover with bevelled edges that slides in under the plug, flush with the cradle's underside, and clicks. Fits
    either cradle. Two thin ribs press the plug up against the roof of its pocket."""
    z = USB_ZC + LID_T
    m = _usb_lid(USB_S0, USB_S1 - 1.6) - _usb_catch(USB_S1 - 4, 0.15)
    m = m + union([_across([(2.5, z - 0.1), (18, z - 0.1), (15, z + 0.4), (5.5, z + 0.4)], 0.4).translate([0, t, 0]) for t in (-3, 3)])
    return m - union([_across([(c - 0.5, USB_ZC - 0.01), (c + 0.5, USB_ZC - 0.01), (c, USB_ZC + 0.5)], 4) for c in (3.5, 5.0, 6.5)])        # grip for a fingertip


def usb_plug(plug):
    length, width, thick, relief = PLUGS[plug]
    zp, w, back = USB_Z - thick / 2, width / 2, PLUG_GAP[plug] + length
    boot = Manifold.cylinder(5.5 if plug == "hub" else 13.5, relief / 2 - 0.3, relief / 2 - 0.6, 32).rotate([0, 90, 0]).translate([back - 0.01, 0, USB_Z]) ^ box(0, 99, -9, 9, zp, zp + thick)
    taper = PLUG_TAPER.get(plug, [])
    for (d0, w0), (d1, w1) in zip(taper, taper[1:]):
        boot = boot + Manifold.extrude(CrossSection.hull_points([(back + d0 - 0.01, -w0 / 2), (back + d0 - 0.01, w0 / 2), (back + d1, w1 / 2), (back + d1, -w1 / 2)]), thick - 0.4).translate([0, 0, zp + 0.2])
    return boot + box(PLUG_GAP[plug], back, -w, w, zp, zp + thick) + box(PLUG_GAP[plug] - PLUG_TIP, PLUG_GAP[plug] + 1, -4.1, 4.1, USB_Z - 1.2, USB_Z + 1.2)


def _text(txt, size, x, y):
    """Flat lettering centred on (x, y)."""
    from matplotlib.textpath import TextPath
    from matplotlib.font_manager import FontProperties
    path = TextPath((0, 0), txt, size=size, prop=FontProperties(family="DejaVu Sans", weight="bold"))
    cs = CrossSection([p[:-1][::-1] for p in path.to_polygons()])      # TrueType outlines run clockwise
    b = cs.bounds()
    return cs.translate([x - (b[0] + b[2]) / 2, y - (b[1] + b[3]) / 2])


def plug_gauge():
    """Slots of known width. The smallest one a plug body slides into is its size: W edge for width, T edge for thickness."""
    d, t, web, x1 = 9.0, 3.0, 3.2, 0.0
    rows = {"W": [9.5 + 0.25 * i for i in range(13)], "T": [5.0 + 0.25 * i for i in range(13)]}
    x1 = 14 + sum(v + web for v in rows["W"])
    m = box(0, x1, 0, 42, 0, t)
    for name, y0, y1, ty in (("W", 42 - d, 43, 42 - d - 4), ("T", -1, d, d + 4)):
        x = 11.0
        step = (x1 - 3 - x - sum(rows[name])) / (len(rows[name]) - 1)
        m = m - Manifold.extrude(_text(name, 8, 5.5, 42 - 7 if name == "W" else 7), 9).translate([0, 0, t - 0.8])
        for v in rows[name]:
            m = m - box(x, x + v, y0, y1, -1, 9) - Manifold.extrude(_text(f"{v:g}", 3.4, x + v / 2, ty), 9).translate([0, 0, t - 0.8])
            x += v + step
    return m


GAP_SIZES = [round(0.4 + 0.2 * i, 1) for i in range(9)]


def gap_gauge():
    """Forks of known thickness that straddle a USB-C plug's metal tip, to find how thick a lip fits between the
    plug's body and the laptop. The thin end is the shape of that lip; the thick handle hangs below the laptop."""
    out = []
    for i, t in enumerate(GAP_SIZES):
        m = box(-6.2, 6.2, 0, 16, 0, t) - box(-4.35, 4.35, 13.3, 17, -1, 9)          # the tip is 8.25 x 2.4 mm
        m = m + box(-6.2, 6.2, -16, 3, 0, 2.4) + Manifold.extrude(_text(f"{t:.1f}", 6.5, 0, -6.5), 0.8).translate([0, 0, 2.2])
        out.append(m.translate([16 * (i % 5), -38 * (i // 5), 0]))
    return union(out)


def usb_cable(side, pull=0.0):
    """Straight out of the cradle and down its hole."""
    r, (c0, r0) = 2.5, USB_BEND
    a = PLUG_GAP[PLUG_SIDE[side]] + PLUGS[PLUG_SIDE[side]][0] + (5.5 if side > 0 else 13.5) + pull + r + 0.05
    x = max(a, c0 + 2)
    R = min(29.0, USB_MOUTH[1] - 7.0 - x)                            # a circle between the bend and the roof
    pts = [(a, USB_Z)] + [(x + R * math.sin(t), USB_Z - R + R * math.cos(t)) for t in np.linspace(0, math.pi / 2, 12)]
    pts = [(LAP_X + side * (LAP_U + s), USB_Y, z) for s, z in pts + [(x + R, 640)]]
    for _ in range(3):                 # round the corners off
        pts = [pts[0]] + [tuple(a[i] * (1 - f) + b[i] * f for i in range(3)) for a, b in zip(pts, pts[1:]) for f in (0.25, 0.75)] + [pts[-1]]
    ball = [Manifold.sphere(r, 16).translate(p) for p in pts]
    return union([Manifold.batch_hull([a, b]) for a, b in zip(ball, ball[1:])])


def usb_slides(pull=0.0):
    """Cradles and lids on the cart, pulled back by `pull` mm (USB_TRAVEL = unplugged)."""
    out = {}
    for name, side in (("right", 1), ("left", -1)):
        p = PLUG_SIDE[side]
        out[f"usb_cradle_{name}"] = usb_place(usb_cradle(p).translate([pull, 0, 0]), side)
        out[f"usb_lid_{name}"] = usb_place(usb_lid().translate([pull, 0, 0]), side)
    return out


def usb_gear(pull=0.0):
    return {"usb_plugs": union([usb_place(usb_plug(p).translate(usb_tune(p)).translate([pull, 0, 0]), side) for side, p in PLUG_SIDE.items()]),
            "usb_cables": union([usb_cable(side, pull) for side in (1, -1)])}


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
            "headphone_hook": hook_in_place(), **usb_slides(),
            "strip_bracket_left": bracket_in_place(-1), "strip_bracket_right": bracket_in_place(1)}


def keys_in_place():
    """Seated flush (they really stop within about a millimetre of flush)."""
    k = key()
    return union([place(k, u, w, at) for at, u, w in key_places()])


def peg_count():
    return len(all_peg_holes().decompose()) + 2 * len(RAIL_PEGS)          # + 4i4 rails


def fit_test():
    """A pair of wall-like coupons (one key, one peg) and a caster socket."""
    p = place(pocket(), (0, 0, 1), (0, 1, 0), (0, WALL, 30))
    b = box(-20, 32, 0, WALL, 0, 60) - p - hole((24, WALL / 2, 30), "z")
    a = b ^ box(-99, 99, -9, 99, 0, 30 - SEAM_GAP)
    c = (b ^ box(-99, 99, -9, 99, 30 + SEAM_GAP, 60)).translate([0, 0, -30 - SEAM_GAP])
    s = (rc.cyl_z(0, 0, 0, STEM_L + 6, 30) - caster_bore()).rotate([180, 0, 0]).translate([0, 0, STEM_L + 6])
    return union([a, c.translate([0, 25, 0]), s.translate([55, 18, 0])])


def clamp_props():
    """A comb that holds up the boom clamp pad while it prints, one layer short of touching it. Pull it out afterwards."""
    x1, y0, y1, z1 = PAD_X - 1.0, PAD_Y0 + 1.0, PAD_Y1 - 1.0, TOP_Z - PAD_T - 0.2
    n = 6
    fins = [box(1, x1, y - 0.45, y + 0.45, TOP_Z0, z1) for y in np.linspace(y0 + 0.45, y1 - 0.45, n)]
    return union(fins + [box(x - 0.45, x + 0.45, y0, y1, TOP_Z0, z1) for x in (1.45, 35, x1 - 0.45)])


LABEL_SIZES = (10, 8, 7, 6, 5, 4.4, 3.8, 3.4, 3.0)
LABELS = {}                         # part -> (text height, how much was removed), filled in by label()


def label(m, name, face, at=None, depth=0.6):
    """Sink `name` into a flat outside face, wherever the largest lettering fits on solid material. It only removes
    material, so nothing gets bigger. `face`: which way the face points. `at`: how far out it lies; default: outermost."""
    from PIL import Image, ImageDraw
    n = np.array(face, float)
    u = np.array([1.0, 0, 0]) if n[2] else np.cross([0, 0, 1.0], n)
    v = np.cross(n, u)                      # the text reads along u, with v up
    q = m.transform(np.column_stack([u, v, n]).T @ np.eye(3, 4))            # the face now points up
    b = q.bounding_box()
    at = b[5] if at is None else at
    solid = q.slice(at - 0.05) ^ q.slice(at - depth) ^ q.slice(at - depth - 0.7)
    solid = solid - q.slice(at + 0.05).offset(0.4, JoinType.Miter)              # not where something stands on the face
    k = 4.0 if max(b[3] - b[0], b[4] - b[1]) < 100 else 2.0                 # pixels per mm
    im = Image.new("1", (int((b[3] - b[0]) * k) + 2, int((b[4] - b[1]) * k) + 2))
    d = ImageDraw.Draw(im)
    for poly in sorted(solid.to_polygons(), key=lambda c: -np.ptp(c[:, 0]) * np.ptp(c[:, 1])):
        area = np.sum(poly[:, 0] * np.roll(poly[:, 1], -1) - poly[:, 1] * np.roll(poly[:, 0], -1))
        d.polygon([((x - b[0]) * k, (y - b[1]) * k) for x, y in poly], fill=int(area > 0))
    sums = np.pad(np.cumsum(np.cumsum(np.array(im, int), 0), 1), ((1, 0), (1, 0)))
    words = name.upper().split("_")
    ways = {" ".join(words[:i]) + ("\n" + " ".join(words[i:]) if i < len(words) else "") for i in range(1, len(words) + 1)} | {"\n".join(words)}
    for size in LABEL_SIZES:
        for way in sorted(ways, key=lambda w: w.count("\n")):
            lines = way.split("\n")
            cs = sum((_text(t, size * 1.37, 0, -1.6 * size * i) for i, t in enumerate(lines)), CrossSection())      # 1.37: from capital height to font size
            for turn in (0, 90):
                c = cs.rotate(turn)
                x0, y0, x1, y1 = c.bounds()
                w, h = int((x1 - x0 + 1.6) * k) + 1, int((y1 - y0 + 1.6) * k) + 1
                if w >= sums.shape[1] or h >= sums.shape[0]:
                    continue
                full = sums[h:, w:] - sums[:-h, w:] - sums[h:, :-w] + sums[:-h, :-w] == w * h
                if not full.any():
                    continue
                iy, ix = np.argwhere(full)[len(np.argwhere(full)) // 2]
                cut = Manifold.extrude(c.translate([b[0] + (ix + w / 2) / k - (x0 + x1) / 2, b[1] + (iy + h / 2) / k - (y0 + y1) / 2]), depth + 0.5).translate([0, 0, at - depth])
                out = q - cut
                LABELS[name] = (size, way, q.volume() - out.volume(), cs.area() * depth)
                return out.transform(np.column_stack([u, v, n]) @ np.eye(3, 4))
    raise ValueError(f"no room for the label on {name}")


@functools.lru_cache(None)
def print_parts():
    """name -> (Manifold in print orientation, quantity). Every part has its name sunk into it, except the peg: too small."""
    out = {}
    for n, m in tiles().items():
        up = n.startswith(("wall", "top"))                  # trays print deck-down, except the top with its laptop recess
        # base and top: on the underside. Shelf: on a solid pad. Walls: on the inside
        face, at = ((0, 0, 1 if n.startswith("shelf") else -1), None) if not n.startswith("wall") else ((0, -1, 0), WALL - W) if n.endswith("back") else ((1, 0, 0), WALL) if n.endswith("left") else ((-1, 0, 0), WALL - W)
        m = label(m, n, face, at)
        out[n] = (m if up else m.rotate([180, 0, 0]), 1)
    out["top_rear_left"] = (out["top_rear_left"][0] + clamp_props(), 1)
    out["wall_upper_back"] = (out["wall_upper_back"][0].rotate([0, 0, 45]), 1)  # long and thin: diagonal on the bed
    for n, m in small_in_place().items():
        if n.startswith("speaker_rib"):                    # on their sides, cheek down
            out[n] = (label(m.rotate([0, 90 if n.endswith("right") else -90, 0]), n, (0, 0, 1)), 1)
    out["interface_rail_right"] = (label(rail(), "4i4_rail_right", (-1, 0, 0)), 1)
    out["interface_rail_left"] = (label(rail().mirror([1, 0, 0]), "4i4_rail_left", (1, 0, 0)), 1)
    out["headphone_hook"] = (label(headphone_hook(), "headphone_hook", (0, 0, 1)), 1)
    cradle = lambda m, name: (label(m, name, (0, -1, 0), USB_TW, depth=0.4), 1)              # on the side
    for p in PLUGS:
        side = next(k for k, v in PLUG_SIDE.items() if v == p)
        out[f"usb_cradle_{p}"] = cradle(usb_cradle(p) if side > 0 else usb_cradle(p).mirror([1, 0, 0]), p)
    out["usb_lid"] = (label(usb_lid(), "usb_lid", (0, 0, -1), depth=0.4), len(PLUGS))
    out["plug_gauge"] = (label(plug_gauge(), "plug_gauge", (0, 0, 1)), 1)
    out["gap_gauge"] = (gap_gauge(), 1)
    out["usb_test_table"] = (label(usb_bench(), "test_table_8", (0, -1, 0)), 1)
    for g in USB_GRIPS:                     # the charger's cradle, made for the test table's side, gripping its boot harder from d to f; g leaves its metal body free
        out[f"usb_test_cradle_{g}"] = cradle(usb_cradle("charger", g), f"fit_{g}")
    out["strip_bracket_left"] = (label(strip_bracket(), "strip_left", (0, 0, 1)), 1)
    out["strip_bracket_right"] = (label(strip_bracket().mirror([1, 0, 0]), "strip_right", (0, 0, 1)), 1)
    out["key"] = (label(key().rotate([180, 0, 0]), "key", (0, 0, 1)), len(key_places()))
    out["peg"] = (peg(), peg_count())
    out["fit_test"] = (union([label(m, n, (0, -1, 0) if n.startswith("key") else (0, 0, -1)) for m, n in zip(sorted(fit_test().decompose(), key=lambda m: (round(m.bounding_box()[0]), m.bounding_box()[1])), ("key_test_a", "key_test_b", "caster_test"))]), 1)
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
    c.update(usb_gear())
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
