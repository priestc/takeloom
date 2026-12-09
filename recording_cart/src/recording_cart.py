"""
Audio recording cart: a plywood box on locking casters that carries the laptop on top.

Wood (18 mm / 3/4" plywood, cut list in ../README.md):
  bottom        - full 450 x 450 square, the casters screw to its underside
  side (x2)     - stand on the bottom, butt against the back
  back          - full width, over the sides' back edges. The power strip screws to its outside
                  face by its own end tabs; a long slot just above it passes the cords into
                  the cable bay
  cable_shelf   - between the sides, 140 mm under the top: the cable bay. A 40 mm gap
                  behind it lets cables drop to the open space below
  top           - laptop surface, 700 mm off the floor (desk height when seated).
                  Overhangs the left side by 75 mm so a mic boom arm can clamp on.
                  A 60 mm desk grommet near the right rear brings cables up.

3D-printed (PETG, STLs in ../stl/):
  interface_rail (L + R) - C-channels screwed under the top's front edge. The Scarlett 4i4
                           slides in from the front on its rubber feet and hangs like a drawer,
                           knobs facing you.
  headphone_hook         - screws to the right side, next to the 4i4's headphone jack
  cable_dock             - screws to the top at the right edge. Holds the 4i4 USB cable and
                           the laptop power cable just behind their plugs, at the laptop's
                           port height, so they stay put when unplugged and plugging in is a
                           2 cm push.

Frame: x across the cart (0 = outside of the left side), y front -> back (0 = front edge),
z up from the floor. Units mm.

    pip install manifold3d trimesh numpy
    python3 recording_cart.py      # writes STLs to ../stl/
"""
import math
import os

import numpy as np
from manifold3d import Manifold, CrossSection, OpType, JoinType

# ---------------- cart ----------------
W = 480.0                 # square footprint of the box: wide enough for the power strip's end tabs
T = 18.0                  # plywood thickness (3/4" ply is ~18-19 mm; set to what you buy)
CASTER_H = 100.0          # 3" caster overall height, floor to mounting plate
CASTER_INSET = 45.0       # caster centre in from each edge of the bottom
TOP_Z = 700.0             # top surface height off the floor
# mic boom arm: its C-clamp grips the top's left edge. The top is flush, so the left side has a
# notch under the top for the clamp's lower jaw and screw, and a hole beside it for the mic cable.
CLAMP_Y = W - 120.0       # clamp centre, front -> back (toward the rear, out of the way)
CLAMP_W = 66.0            # clamp width along the edge (from photo, ~2.6 in)
CLAMP_OUT = 66.0          # how far the clamp's spine stands off the side
NOTCH_W = CLAMP_W + 24.0  # notch in the left side, front -> back
NOTCH_H = 110.0           # notch depth below the top's underside: clears the clamp screw's knob
CABLE_HOLE_W, CABLE_HOLE_H = 32.0, 60.0   # rounded slot, big enough to pass an XLR plug
CABLE_HOLE_Y = CLAMP_Y - NOTCH_W / 2 - 15.0 - CABLE_HOLE_W / 2   # just in front of the notch
SHELF_DROP = 140.0        # top underside -> cable shelf top
SHELF_GAP = 40.0          # gap between the cable shelf and the back panel (cable drop)
GROMMET_D = 60.0          # standard desk grommet hole
TOP_GROMMET = (W - 60.0, W - 90.0)  # (x, y) of the grommet in the top
SLOT_L, SLOT_H = 380.0, 40.0        # cord slot in the back, rounded ends, just above the strip

BOTTOM_Z0 = CASTER_H
SIDE_Z0 = BOTTOM_Z0 + T
TOP_Z0 = TOP_Z - T
SIDE_H = TOP_Z0 - SIDE_Z0
SHELF_Z1 = TOP_Z0 - SHELF_DROP
SHELF_Z0 = SHELF_Z1 - T
SHELF_D = W - T - SHELF_GAP
SLOT_Z0 = SHELF_Z1 + 8.0           # slot opens into the cable bay, just above the shelf

# ---------------- Scarlett 4i4 (4th gen) ----------------
IF_W, IF_D, IF_H = 181.0, 114.3, 56.9   # measured 4th gen body: 7 1/8 x 4 1/2 x 2.24 in (W x D x H), H without feet
IF_CLR = 0.8                            # side clearance in the rails
IF_TOP_CLR = 1.0                        # gap between the 4i4's top and the rail flanges
IF_X0 = W / 2 - IF_W / 2                # centred under the top
IF_FRONT_Y = 0.0                        # front panel flush with the top's front edge
# four round rubber feet, one per corner (from photos: ~16 mm across, edges 4-6 mm in from the sides)
FOOT_D = 16.0
FOOT_INSET = 13.0                       # foot centre in from the side and front/back edges
FOOT_H = 4.0                            # measure; too tall only adds play, too short won't fit

# ---------------- printed-part common ----------------
SCREW_HOLE = 4.6          # #8 / 4 mm wood screw clearance
CSK_D = 9.4               # countersink diameter (90 deg)

# interface rail
RAIL_WEB = 4.0
RAIL_FLANGE_T = 5.0
RAIL_FLANGE_W = 18.0      # flange reaching in over the 4i4, screws go up through it
RAIL_LEDGE_T = 4.0
RAIL_LEDGE_W = 26.0       # ledge the 4i4's feet stand on: reaches past the feet's inner edges
RAIL_Y0 = 0.0             # rail starts at the front edge, so the front feet are carried too
RAIL_STOP = 4.0           # rear stop wall
RAIL_STOP_H = FOOT_H + 12.0
RAIL_LEN = IF_D - RAIL_Y0 + RAIL_STOP
RAIL_H = RAIL_LEDGE_T + FOOT_H + IF_H + IF_TOP_CLR + RAIL_FLANGE_T

# headphone hook
HP_ARM = 75.0             # how far the hook sticks out from the side
HP_W = 40.0               # width of the arm (headband rests on it)
HP_PLATE_T = 6.0
HP_PLATE_H = 70.0
HP_ARM_T = 10.0
HP_LIP = 16.0
HP_ARM_Z = TOP_Z0 - 50.0  # arm height on the right side
HP_Y = 75.0               # arm centre, front -> back

# cable dock
CABLE_D = (4.5, 5.0)      # 4i4 USB cable, laptop power cable - measure yours
CABLE_Z = 7.5             # cable centre above the top surface (laptop's USB-C port centre)
DOCK_L = 30.0             # along the cables
DOCK_PITCH = 30.0
DOCK_W = DOCK_PITCH + 26.0
DOCK_H = 16.0
DOCK_MOUTH = 0.78         # slot mouth as a fraction of the cable diameter (snap fit)
DOCK_Y = 190.0            # front edge of the dock
DOCK_SLOTS_Y = (DOCK_W / 2 - DOCK_PITCH / 2, DOCK_W / 2 + DOCK_PITCH / 2)

# power strip: 8-outlet metal strip, 17.32 x 1.57 x 1.45 in body, mounting tab at each end
BAR_L, BAR_H, BAR_T = 440.0, 40.0, 37.0     # body length, face height, depth off the panel
BAR_TAB = 12.0                              # each end tab sticks out past the body (estimate)
BAR_Z1 = SLOT_Z0 - 15.0                     # top of the strip, 15 mm under the slot
BAR_Z0 = BAR_Z1 - BAR_H

SEG = 64


def box(x0, x1, y0, y1, z0, z1):
    return Manifold.cube([x1 - x0, y1 - y0, z1 - z0]).translate([x0, y0, z0])


def cyl_z(x, y, z0, h, d, seg=SEG):
    return Manifold.cylinder(h, d / 2, d / 2, seg).translate([x, y, z0])


def csk_hole(length, d=SCREW_HOLE, csk=CSK_D):
    """Countersunk screw hole along +z, head at z = length (the face it sinks into)."""
    shank = Manifold.cylinder(length + 2, d / 2, d / 2, 32).translate([0, 0, -1])
    cone_h = (csk - d) / 2
    cone = Manifold.cylinder(cone_h + 0.01, d / 2, csk / 2, 32).translate([0, 0, length - cone_h])
    head = Manifold.cylinder(2, csk / 2, csk / 2, 32).translate([0, 0, length])
    return shank + cone + head


def extrude_profile(pts, length):
    """Polygon in (a, b), extruded along +c: returns a Manifold in its own (a, b, c) frame."""
    return Manifold.extrude(CrossSection([pts]), length)


def A_TO_X(m, rows):
    """Maps a part from its (a, b, c) frame into the cart's: rows give x, y, z in terms of a, b, c."""
    return m.transform(np.array([r + [0] for r in rows], float))


# ---------------- wood ----------------
def wood():
    parts = {}
    parts["bottom"] = box(0, W, 0, W, BOTTOM_Z0, SIDE_Z0)
    left = box(0, T, 0, W - T, SIDE_Z0, TOP_Z0)
    notch = box(-1, T + 1, CLAMP_Y - NOTCH_W / 2, CLAMP_Y + NOTCH_W / 2, TOP_Z0 - NOTCH_H, TOP_Z0 + 1)
    r = CABLE_HOLE_W / 2
    zc = TOP_Z0 - 15.0 - CABLE_HOLE_H / 2
    hole = (box(-1, T + 1, CABLE_HOLE_Y - r, CABLE_HOLE_Y + r, zc - CABLE_HOLE_H / 2 + r, zc + CABLE_HOLE_H / 2 - r)
            + Manifold.cylinder(T + 2, r, r, 48).rotate([0, 90, 0]).translate([-1, CABLE_HOLE_Y, zc - CABLE_HOLE_H / 2 + r])
            + Manifold.cylinder(T + 2, r, r, 48).rotate([0, 90, 0]).translate([-1, CABLE_HOLE_Y, zc + CABLE_HOLE_H / 2 - r]))
    parts["side_left"] = left - notch - hole
    parts["side_right"] = box(W - T, W, 0, W - T, SIDE_Z0, TOP_Z0)
    back = box(0, W, W - T, W, SIDE_Z0, TOP_Z0)
    r = SLOT_H / 2
    slot = CrossSection([[(-SLOT_L / 2 + r, -r), (SLOT_L / 2 - r, -r), (SLOT_L / 2 - r, r), (-SLOT_L / 2 + r, r)]])
    slot = slot + CrossSection.circle(r, 48).translate([-SLOT_L / 2 + r, 0]) + CrossSection.circle(r, 48).translate([SLOT_L / 2 - r, 0])
    slot = A_TO_X(Manifold.extrude(slot, T + 2), [[1, 0, 0], [0, 0, 1], [0, 1, 0]])   # a -> x, b -> z, c -> y
    parts["back"] = back - slot.translate([W / 2, W - T - 1, SLOT_Z0 + r])
    parts["cable_shelf"] = box(T, W - T, 0, SHELF_D, SHELF_Z0, SHELF_Z1)
    top = box(0, W, 0, W, TOP_Z0, TOP_Z)
    parts["top"] = top - cyl_z(*TOP_GROMMET, TOP_Z0 - 1, T + 2, GROMMET_D)
    return parts


def cut_list():
    """(part, width, length, qty, note)."""
    return [
        ("Top", W, W, 1, f"{GROMMET_D:.0f} mm grommet hole"),
        ("Bottom", W, W, 1, ""),
        ("Side", W - T, SIDE_H, 2, "width = depth of the cart, less the back"),
        ("Back", W, SIDE_H, 1, f"{SLOT_L:.0f} x {SLOT_H:.0f} mm cord slot"),
        ("Cable shelf", W - 2 * T, SHELF_D, 1, ""),
    ]


# ---------------- printed parts (each built in print orientation, z up) ----------------
# Profiles are drawn in (a, b), extruded along c; *_in_place maps (a, b, c) into the cart frame.


def interface_rail():
    """Right-hand rail. Prints standing on its front end, profile on the bed, no supports.
    a = across (0 = web outer face, + toward the 4i4), b = up in use (0 = ledge bottom),
    c = along the rail (0 = front end)."""
    h = RAIL_H
    w = RAIL_WEB
    pts = [(0, 0), (w + RAIL_LEDGE_W, 0), (w + RAIL_LEDGE_W, RAIL_LEDGE_T), (w, RAIL_LEDGE_T),
           (w, h - RAIL_FLANGE_T), (w + RAIL_FLANGE_W, h - RAIL_FLANGE_T), (w + RAIL_FLANGE_W, h), (0, h)]
    body = extrude_profile(pts, RAIL_LEN)
    stop = extrude_profile([(w, RAIL_LEDGE_T - 0.01), (w + RAIL_LEDGE_W, RAIL_LEDGE_T - 0.01),
                            (w + RAIL_LEDGE_W, RAIL_LEDGE_T + RAIL_STOP_H), (w, RAIL_LEDGE_T + RAIL_STOP_H)],
                           RAIL_STOP).translate([0, 0, RAIL_LEN - RAIL_STOP])
    body = body + stop
    # screws go up through the flange into the top; countersunk on the face that meets the top
    for c in (14.0, RAIL_LEN - 24.0):
        hole = csk_hole(RAIL_FLANGE_T).rotate([-90, 0, 0])      # axis +b, head at b = FLANGE_T
        body = body - hole.translate([w + RAIL_FLANGE_W / 2 + 1, h - RAIL_FLANGE_T, c])
    return body


def rail_in_place(side):
    """side = +1 (right) or -1 (left)."""
    m = A_TO_X(interface_rail(), [[-1, 0, 0], [0, 0, 1], [0, 1, 0]])   # a -> -x, b -> z, c -> y
    y, z = IF_FRONT_Y + RAIL_Y0, TOP_Z0 - RAIL_H
    if side > 0:
        return m.translate([IF_X0 + IF_W + IF_CLR + RAIL_WEB, y, z])
    return m.mirror([1, 0, 0]).translate([IF_X0 - IF_CLR - RAIL_WEB, y, z])


def headphone_hook():
    """Prints lying on its side, profile on the bed. a = out from the cart side, b = up
    (0 = top of the arm's root), c = along the side."""
    p, t, L, lip = HP_PLATE_T, HP_ARM_T, HP_ARM, HP_LIP
    lo = -HP_PLATE_H + 15
    pts = [(0, lo), (p, lo), (p, -36), (p + 30, -t), (L - 6, -t), (L, -t + 6), (L, lip), (L - t, lip),
           (L - t, 0), (p, 0), (p, 15), (0, 15)]
    cs = CrossSection([pts]).offset(-2, JoinType.Round).offset(2, JoinType.Round)
    body = Manifold.extrude(cs, HP_W)
    for b in (lo + 10, 6.0):
        body = body - csk_hole(p).rotate([0, 90, 0]).translate([0, b, HP_W / 2])   # axis +a
    return body


def hook_in_place():
    m = A_TO_X(headphone_hook(), [[1, 0, 0], [0, 0, -1], [0, 1, 0]])   # a -> x, b -> z, c -> -y
    return m.translate([W, HP_Y + HP_W / 2, HP_ARM_Z])


def cable_dock():
    """Prints as used, flat on the bed. x along the cables (0 = laptop-side face), y across,
    z up from the top surface. Each cable presses down into its slot through a narrowed mouth."""
    body = Manifold.cube([DOCK_L, DOCK_W, DOCK_H])
    for y, d in zip(DOCK_SLOTS_Y, CABLE_D):
        bore = Manifold.cylinder(DOCK_L + 2, d / 2, d / 2, 48).rotate([0, 90, 0]).translate([-1, y, CABLE_Z])
        mouth = box(-1, DOCK_L + 1, y - d * DOCK_MOUTH / 2, y + d * DOCK_MOUTH / 2, CABLE_Z, DOCK_H + 1)
        vee = extrude_profile([(-d * 0.9, DOCK_H + 0.01), (0, DOCK_H - d * 0.7), (d * 0.9, DOCK_H + 0.01)], DOCK_L + 2)
        vee = A_TO_X(vee, [[0, 0, 1], [1, 0, 0], [0, 1, 0]]).translate([-1, y, 0])   # a -> y, b -> z, c -> x
        body = body - bore - mouth - vee
    for x in (8.0, DOCK_L - 8.0):
        sink = DOCK_H - 5.0
        body = body - csk_hole(sink).translate([x, DOCK_W / 2, 0]) \
                    - Manifold.cylinder(6, CSK_D / 2, CSK_D / 2, 32).translate([x, DOCK_W / 2, sink])
    return body


def dock_in_place():
    return cable_dock().translate([W - DOCK_L, DOCK_Y, TOP_Z])


# ---------------- context (bought, not built) ----------------
def _union(ms):
    return Manifold.batch_boolean(ms, OpType.Add)


def context():
    parts = {}
    cas = []
    for x in (CASTER_INSET, W - CASTER_INSET):
        for y in (CASTER_INSET, W - CASTER_INSET):
            cas += [box(x - 32, x + 32, y - 32, y + 32, CASTER_H - 5, CASTER_H),
                    cyl_z(x, y, CASTER_H - 32, 28, 40),
                    Manifold.cylinder(26, 37.5, 37.5, SEG).rotate([90, 0, 0]).translate([x, y + 13, 37.5])]
    parts["casters"] = _union(cas)
    # boom arm C-clamp on the left edge: spine outside, upper jaw on the top, lower jaw + screw pad
    # reaching in under the top through the notch, the arm's post rising from the spine
    y0, y1 = CLAMP_Y - CLAMP_W / 2, CLAMP_Y + CLAMP_W / 2
    spine = box(-CLAMP_OUT, -1.0, y0, y1, TOP_Z0 - 60, TOP_Z + 18)
    upper = box(-CLAMP_OUT, 45, y0 + 8, y1 - 8, TOP_Z + 0.5, TOP_Z + 18)
    lower = box(-CLAMP_OUT, 40, y0 + 8, y1 - 8, TOP_Z0 - 40, TOP_Z0 - 22)
    pad = cyl_z(25, CLAMP_Y, TOP_Z0 - 22, 21.5, 30)
    knob = cyl_z(25, CLAMP_Y, TOP_Z0 - 75, 35, 14) + cyl_z(25, CLAMP_Y, TOP_Z0 - 95, 20, 40)
    post = cyl_z(-CLAMP_OUT / 2, CLAMP_Y, TOP_Z + 18, 220, 28)
    parts["boom_clamp"] = _union([spine, upper, lower, pad, knob, post])
    if_z1 = TOP_Z0 - RAIL_FLANGE_T - IF_TOP_CLR
    if_z0 = if_z1 - IF_H
    feet = [cyl_z(x, y, if_z0 - FOOT_H, FOOT_H + 0.01, FOOT_D, 32)
            for x in (IF_X0 + FOOT_INSET, IF_X0 + IF_W - FOOT_INSET)
            for y in (IF_FRONT_Y + FOOT_INSET, IF_FRONT_Y + IF_D - FOOT_INSET)]
    parts["scarlett"] = box(IF_X0, IF_X0 + IF_W, IF_FRONT_Y, IF_FRONT_Y + IF_D, if_z0, if_z1)
    # front panel, from photos (x from the left edge, z from the bottom): gain knobs over combo
    # jacks for inputs 1 and 2, the big Output knob, headphone knob over the headphone jack
    fp = [(14, 40, 7), (14, 20, 10), (46, 40, 7), (46, 20, 10), (122, 30, 17), (164, 40, 6), (164, 18, 6)]
    knobs = [Manifold.cylinder(12 if r != 10 else 2, r, r, 32).rotate([90, 0, 0])
             .translate([IF_X0 + kx, IF_FRONT_Y + 0.01, if_z0 + kz]) for kx, kz, r in fp]
    parts["scarlett_knobs"] = _union(knobs + feet)
    # Framework 13 (297 x 229 mm), plugged into the dock, lid open
    lx1 = W - DOCK_L - 25
    lid = Manifold.cube([297, 5, 229]).rotate([-18, 0, 0]).translate([lx1 - 297, 269 - 5, TOP_Z + 10])
    parts["laptop"] = box(lx1 - 297, lx1, 40, 269, TOP_Z, TOP_Z + 10) + lid
    bar = box(W / 2 - BAR_L / 2, W / 2 + BAR_L / 2, W, W + BAR_T, BAR_Z0, BAR_Z1)
    tabs = box(W / 2 - BAR_L / 2 - BAR_TAB, W / 2 + BAR_L / 2 + BAR_TAB, W, W + 2.0, BAR_Z0 + 6, BAR_Z1 - 6)
    outlets = [box(x - 13, x + 13, W + BAR_T - 1, W + BAR_T + 3, BAR_Z0 + 7, BAR_Z1 - 7)
               for x in np.linspace(W / 2 - BAR_L / 2 + 40, W / 2 + BAR_L / 2 - 75, 8)]
    switch = box(W / 2 + BAR_L / 2 - 40, W / 2 + BAR_L / 2 - 18, W + BAR_T, W + BAR_T + 3, BAR_Z0 + 10, BAR_Z1 - 10)
    parts["power_bar"] = _union([bar, tabs, switch])
    parts["outlets"] = _union(outlets)
    # over-ear headphones on the hook: band in the y-z plane, cups either side
    ring = Manifold.cylinder(30, 88, 88, SEG) - Manifold.cylinder(32, 80, 80, SEG).translate([0, 0, -1])
    ring = ring - box(-100, 100, -100, 0, -1, 40)              # keep the upper half
    band = ring.rotate([90, 0, 0]).rotate([0, 0, 90])           # arc in y-z, centred on x
    cups = [Manifold.cylinder(32, 48, 48, SEG).rotate([90, 0, 0]).translate([0, s, -25]) for s in (-56, 88)]
    hp = band + cups[0] + cups[1]
    parts["headphones"] = hp.translate([W + HP_ARM - HP_ARM_T - 15, HP_Y, HP_ARM_Z - 88])
    return parts


def printed():
    return {
        "interface_rail_right": rail_in_place(+1),
        "interface_rail_left": rail_in_place(-1),
        "headphone_hook": hook_in_place(),
        "cable_dock": dock_in_place(),
    }


def to_trimesh(m):
    import trimesh
    mesh = m.to_mesh()
    return trimesh.Trimesh(vertices=np.asarray(mesh.vert_properties)[:, :3], faces=np.asarray(mesh.tri_verts), process=False)


def print_parts():
    """name -> (Manifold in print orientation, quantity)."""
    return {
        "interface_rail_right": (interface_rail(), 1),
        "interface_rail_left": (interface_rail().mirror([1, 0, 0]), 1),
        "headphone_hook": (headphone_hook(), 1),
        "cable_dock": (cable_dock(), 1),
    }


def main():
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "stl")
    os.makedirs(out, exist_ok=True)
    for name, (m, qty) in print_parts().items():
        lo = np.array(m.bounding_box()[:3])
        m = m.translate((-lo).tolist())
        to_trimesh(m).export(os.path.join(out, f"{name}.stl"))
        hi = np.array(m.bounding_box()[3:])
        print(f"{name:24s} x{qty}  {hi[0]:6.1f} x {hi[1]:6.1f} x {hi[2]:6.1f} mm  vol {m.volume() / 1000:6.1f} cm3")


if __name__ == "__main__":
    main()
