"""Checks the printed cart: overlaps, loose bits, bed fit, pockets, pegs and overhangs."""
import subprocess
import sys

import numpy as np
from manifold3d import JoinType

import printed_cart as pc
import recording_cart as rc

BED = (310.0, 310.0, 320.0)      # H2D, leaving room for a brim


def overhangs(m):
    """Area (cm2) of faces that point down more than 50 degrees past vertical, off the bed."""
    t = rc.to_trimesh(pc.on_bed(m))
    down = (t.face_normals[:, 2] < -0.77) & (t.triangles_center[:, 2] > 0.3)
    return t.area_faces[down].sum() / 100


def hanging(m, reach=20.5):
    """Material that starts further than `reach` from anything in the layer below (mm2), or None.
    A 40 mm rib cell is fine: every point of its roof is within reach of a rib."""
    m = pc.on_bed(m)
    below, out = m.slice(0.1), []
    for z in np.arange(0.6, m.bounding_box()[5], 0.5):
        now = m.slice(z)
        far = (now - below.offset(reach, JoinType.Round, 2, 32)).area()
        if far > 1:
            out.append((float(z), round(far)))
        below = now
    return out

def overlaps(check):
    """No two parts share space."""
    tiles, small, ctx = pc.tiles(), pc.small_in_place(), pc.context()
    solid = {**tiles, **small, "keys": pc.keys_in_place()}
    solid.update({k: ctx[k] for k in ("casters", "laptop", "boom_clamp", "headphones", "ballast", "speakers", "usb_plugs", "usb_cables")})
    solid["power_bar"] = ctx["power_bar"] + ctx["outlets"]
    solid["scarlett"] = ctx["scarlett"] + ctx["scarlett_knobs"]
    names, bad = list(solid), []
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            v = (solid[a] ^ solid[b]).volume()
            if v > (100 if b == "usb_plugs" and a.startswith("usb_") else 1):      # their cradles squeeze the plugs, on purpose
                bad.append(f"{a}/{b} {v:.0f} mm3")
    check(not bad, "no parts overlap " + "; ".join(bad))


def slides(check):
    """The USB slides, on the cart and on the test table."""
    tiles, small, ctx = pc.tiles(), pc.small_in_place(), pc.context()
    # the USB slides: nothing may touch while they move, and pulled back they must clear the laptop's way out
    fixed = pc.union([m for n, m in {**tiles, **small}.items() if not n.startswith(("usb_cradle", "usb_lid"))])
    lift = pc.union([ctx["laptop"].translate([0, 0, dz]) for dz in np.arange(0, 20, 2)])
    for pull in np.linspace(0, pc.USB_TRAVEL, 12):
        mv = pc.union([*pc.usb_slides(pull).values(), pc.usb_gear(pull)["usb_plugs"]])
        hit, lap = (mv ^ fixed).volume(), (mv ^ ctx["laptop"]).volume()
        if hit > 0.01 or lap > 0.5:
            check(False, f"USB slide at {pull:.0f} mm: {hit:.1f} mm3 into the cart, {lap:.1f} into the laptop")
    out_ = pc.union([*pc.usb_slides(pc.USB_TRAVEL).values(), pc.usb_gear(pc.USB_TRAVEL)["usb_plugs"]])
    check((out_ ^ lift).volume() < 0.1, f"pulled back, the laptop lifts out with {out_.min_gap(lift, 30):.1f} mm to spare")
    check((pc.union(list(pc.usb_slides(pc.USB_TRAVEL + 0.5).values())) ^ fixed).volume() > 5, "the end of the track stops the USB cradles")
    # held down: each part, moved the way it could come off, must run into the next one
    base = tiles["top_rear_right"] + tiles["top_rear_left"]
    hits = lambda a, b, d: (a.translate(d) ^ b).volume()
    for pull in (0, pc.USB_TRAVEL):
        check((pc.usb_gear(pull)["usb_cables"] ^ base).volume() < 1, f"the cables run clear through their tunnels, pulled back {pull:.0f} mm")
    skin = base.slice(pc.TOP_Z - 0.5)
    for side, plug in pc.PLUG_SIDE.items():
        lid_ = pc.usb_place(rc.box(pc.USB_S2 + 1, pc.USB_MOUTH[1] + 2, -9, 9, 0, 999), side).project()
        check((lid_ - skin).area() < 0.1, f"{plug}: the tabletop is solid over the tunnel")
        crad, lid, plug_ = pc.usb_cradle(plug), pc.usb_lid(), pc.usb_plug(plug).translate(pc.usb_tune(plug))
        at = lambda x, z=0.0: (pc.usb_place(crad.translate([x, 0, z]), side) ^ base).volume()
        rub = 0.01
        check(min(at(x, 1) for x in (0, pc.USB_TRAVEL)) > 20, f"{plug}: the cradle can't lift off the tabletop")
        check(max(at(-pc.USB_LOAD, z) for z in range(0, 16)) < 0.01 and max(at(x) for x in np.linspace(-pc.USB_LOAD, 0, 12)) < rub, f"{plug}: the cradle goes in from the laptop recess")
        check((pc.usb_place(crad.translate([-3, 0, 0]), side) ^ ctx["laptop"]).volume() > 1, f"{plug}: with the laptop in, the cradle can't slide out of its track")
        check((crad + lid).bounding_box()[5] <= pc.TOP_Z + 1e-6, f"{plug}: the cradle is flush with the tabletop")
        sec = (crad + lid).trim_by_plane([-1, 0, 0], -(pc.USB_S0 + 0.05)).bounding_box()
        check(sec[4] - sec[1] > 2 * pc.USB_TW and sec[5] - sec[2] > pc.TOP_Z - pc.USB_ZC - 0.1 and abs(sec[0] - pc.USB_S0) < 1e-6, f"{plug}: the front is one straight face")
        # the push is in line with the plug: the finger hole is centred on it, and a pulled or pushed cradle has the same grip both sides
        hole = rc.box(pc.USB_S0 + 0.1, pc.USB_S1 - 0.1, -pc.USB_TW, pc.USB_TW, pc.TOP_Z - 1.5, pc.TOP_Z - 1.0) - crad
        b, body = hole.bounding_box(), pc.PLUG_GAP[plug] + pc.PLUGS[plug][0] / 2
        check(abs(b[1] + b[4]) < 0.01 and b[0] < body < b[3] and b[4] - b[1] > 16 and b[3] - b[0] > 20, f"{plug}: the finger hole, {b[3] - b[0]:.0f} x {b[4] - b[1]:.0f} mm, is right over the plug")
        roof = pc.TOP_Z - pc.USB_FINGER_D - pc.USB_ZC - pc.USB_CEIL[plug]
        check(roof > 0.55, f"{plug}: {roof:.1f} mm of roof between fingertip and plug")
        check(hits(lid, crad, [0, 0, -0.6]) > 3 and hits(lid, crad, [0, 0, 0]) < 0.01, f"{plug}: the lid can't drop off")
        check(max(hits(lid, crad, [-x, 0, 0]) for x in np.linspace(0, 27, 28)) < 3, f"{plug}: the lid slides out toward the laptop")
        check(hits(plug_, lid, [0, 0, -0.6]) > 3, f"{plug}: the lid holds the plug up")
        bare = {g: pc.usb_cradle(plug, g) for g in pc.USB_GRIPS if plug == "charger"}
        check(hits(plug_, crad, [-0.5, 0, 0]) > 3 and hits(plug_, crad, [0.5, 0, 0]) > 3, f"{plug}: the front wall pulls the plug, the back wall pushes it")
        if bare:
            soft = plug_.trim_by_plane([1, 0, 0], pc.PLUG_GAP[plug] + pc.PLUGS[plug][0])
            boot = {g: (soft ^ c).volume() for g, c in bare.items()}
            metal = {g: (plug_ ^ c).volume() - boot[g] for g, c in bare.items()}
            check(5 < boot["d"] < boot["e"] < boot["f"], f"{plug}: grips d, e and f press the soft boot harder in turn ({', '.join(f'{boot[g]:.0f}' for g in 'def')} mm3)")
            check(metal["g"] < 1.5 and max(metal.values()) < 12, f"{plug}: the metal body is barely touched ({', '.join(f'{g} {v:.1f}' for g, v in metal.items())} mm3)")
        tight = 5 if pc.USB_GRIP[plug] is None else 5 + hits(plug_, crad, [0, 0, 0])                # what the grip squeezes on purpose
        check(max(hits(plug_, crad, [0, 0, -z]) for z in np.linspace(0, 12, 13)) < tight, f"{plug}: the plug goes in from below")
        # the test table: the cart's own track, on the surface the laptop stands on
        table = pc.usb_bench()
        w = pc.USB_TW + pc.USB_FOOT + 2
        real = base.translate([-(pc.LAP_X + side * pc.LAP_U), -pc.USB_Y, 0])
        real = real if side > 0 else real.mirror([1, 0, 0])
        same = rc.box(pc.LAP_CLR + 0.01, pc.USB_BEND[0], -w, w, pc.LAP_FLOOR + 0.05, pc.TOP_Z)
        diff = ((real ^ same) - table).volume() + ((table ^ same) - real).volume()
        check(diff < 1, f"{plug}: the test table's track is the cart's own ({diff:.1f} mm3 different)")
        tb = table.bounding_box()
        check(abs(tb[2] - pc.LAP_FLOOR) < 1e-6 and abs(tb[5] - pc.TOP_Z) < 1e-6 and abs(tb[0]) < 1e-6, f"the test table stands on the laptop's surface, {tb[5] - tb[2]:.0f} mm high, and touches its side")
        near = lambda m: (pc.usb_place(m, side) ^ ctx["laptop"]).volume()
        check(near(table) < 0.01, f"{plug}: the test table and the laptop don't overlap")
        for g, c in {"own": crad, **bare}.items():
            check(max(((c + lid).translate([x, 0, 0]) ^ table).volume() for x in np.linspace(0, pc.USB_TRAVEL, 23)) < rub and max((plug_.translate([x, 0, 0]) ^ table).volume() for x in (0, 5, pc.USB_TRAVEL)) < 0.01, f"{plug}, grip {g}: the cradle runs the whole way in the test table")
        check(max(((crad + lid).translate([x, 0, 0]) ^ table).volume() for x in np.linspace(-32, 0, 17)) < rub, f"{plug}: the cradle goes into the test table from the laptop's end")
        check(((crad + lid).translate([pc.USB_TRAVEL + 0.5, 0, 0]) ^ table).volume() > 5 and ((crad + lid).translate([0, 0, 1]) ^ table).volume() > 20, f"{plug}: the test table stops the cradle at the end, and it can't lift out")


def joints(check):
    """Key pockets, peg holes and the mesh walls."""
    pk, ph = pc.all_pockets(), pc.all_peg_holes()
    check((pk ^ ph).volume() < 1, f"peg holes miss key pockets ({(pk ^ ph).volume():.0f} mm3)")
    # every key must be buried in material apart from its open face: compare against uncut solids
    whole = pc.union([pc.base(), pc.shelf(), pc.top(), pc.walls(), *pc.speaker_ribs().values()])
    p = pc.pocket()
    for at, u, w in pc.key_places():
        q = pc.place(p, u, w, at) ^ pc.place(rc.box(-60, 60, -60, 60, -60, 0), u, w, at)
        miss = 1 - (q ^ whole).volume() / q.volume()
        if miss > 0.01:
            check(False, f"pocket at {at} is {miss:.0%} outside the material")
    for h in ph.decompose():
        miss = 1 - (h ^ whole).volume() / h.volume()
        if miss > 0.06:
            b = h.bounding_box()
            check(False, f"peg hole near {[round((b[i] + b[i + 3]) / 2) for i in range(3)]} is {miss:.0%} outside the material")

    for wall in ("left", "right", "back"):
        for z0, z1 in pc.wall_levels(wall):
            u = [(f"{hi - lo:.0f} mm", kind, round(lo), round(z)) for kind, lo, hi, z, _ in pc.unsupported(pc._open(wall), z0, z1)]
            check(not u, f"{wall} lattice from z = {z0:.0f} prints without supports " + str(u or ""))


def printing(check):
    """Every STL: supports, labels, bed fit."""
    parts_ = pc.print_parts()
    for n in ("top_front_left", "top_front_right", "top_rear_left", "top_rear_right"):
        h = hanging(parts_[n][0])
        check(not h, f"{n} prints deck-up without supports " + str(h or ""))
    for n, (size, _, cut_, want) in pc.LABELS.items():
        check(abs(cut_ - want) < 0.02 * want, f"{n:24s} label sunk into solid material, capitals {size} mm")
    for n, (m, q) in parts_.items():
        b = pc.on_bed(m).bounding_box()
        fits = all(b[i + 3] <= BED[i] for i in range(3))
        parts = len(m.decompose())
        want = {"fit_test": 3, "gap_gauge": len(pc.GAP_SIZES), "top_rear_left": 2}.get(n, 1)      # the clamp pad's break-out comb
        check(fits and parts == want, f"{n:24s} {b[3]:4.0f} x {b[4]:4.0f} x {b[5]:4.0f}  pieces {parts}  flat overhang {overhangs(m):5.1f} cm2")


def main(part):
    ok = True

    def check(good, msg):
        nonlocal ok
        ok &= bool(good)
        print(("  ok    " if good else "  FAIL  ") + msg)

    globals()[part](check)
    return ok


if __name__ == "__main__":
    PARTS = ("overlaps", "slides", "joints", "printing")
    if sys.argv[1:]:                    # one part
        raise SystemExit(0 if main(sys.argv[1]) else 1)
    jobs = [subprocess.Popen([sys.executable, __file__, p], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for p in PARTS]     # independent, so side by side
    for p, j in zip(PARTS, jobs):
        print(p + "\n" + j.communicate()[0], end="")
    good = not any(j.returncode for j in jobs)
    print("ALL OK" if good else "FAILED")
    raise SystemExit(0 if good else 1)
