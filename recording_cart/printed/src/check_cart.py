"""Checks the printed cart: overlaps, loose bits, bed fit, pockets, pegs and overhangs."""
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


def main():
    ok = True

    def check(good, msg):
        nonlocal ok
        ok &= bool(good)
        print(("  ok    " if good else "  FAIL  ") + msg)

    tiles, small, ctx = pc.tiles(), pc.small_in_place(), pc.context()
    solid = {**tiles, **small, "keys": pc.keys_in_place()}
    solid.update({k: ctx[k] for k in ("casters", "laptop", "boom_clamp", "headphones", "ballast", "speakers", "usb_plugs", "usb_cables")})
    solid["power_bar"] = ctx["power_bar"] + ctx["outlets"]
    solid["scarlett"] = ctx["scarlett"] + ctx["scarlett_knobs"]
    names, bad = list(solid), []
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            v = (solid[a] ^ solid[b]).volume()
            if v > 1:
                bad.append(f"{a}/{b} {v:.0f} mm3")
    check(not bad, "no parts overlap " + "; ".join(bad))

    # the USB slides: nothing may touch while they move, and pulled back they must clear the laptop's way out
    fixed = pc.union([m for n, m in {**tiles, **small}.items() if not n.startswith(("usb_cradle", "usb_wedge"))])
    lift = pc.union([ctx["laptop"].translate([0, 0, dz]) for dz in np.arange(0, 20, 2)])
    for pull in np.linspace(0, pc.USB_TRAVEL, 12):
        mv = pc.union([*pc.usb_slides(pull).values(), pc.usb_gear(pull)["usb_plugs"]])
        hit, lap = (mv ^ fixed).volume(), (mv ^ ctx["laptop"]).volume()
        click = 0.2 * 1.8 * 12 * 2           # the detent ridge rubs a little, on purpose
        if hit > click or lap > 0.5:
            check(False, f"USB slide at {pull:.0f} mm: {hit:.1f} mm3 into the cart, {lap:.1f} into the laptop")
    out_ = pc.union([*pc.usb_slides(pc.USB_TRAVEL).values(), pc.usb_gear(pc.USB_TRAVEL)["usb_plugs"]])
    check((out_ ^ lift).volume() < 0.1, f"pulled back, the laptop lifts out with {out_.min_gap(lift, 30):.1f} mm to spare")
    check((pc.union(list(pc.usb_slides(pc.USB_TRAVEL + 0.5).values())) ^ fixed).volume() > 5, "the end block stops the USB cradles")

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

    parts_ = pc.print_parts()
    for n in ("top_front_left", "top_front_right", "top_rear_left", "top_rear_right"):
        h = hanging(parts_[n][0])
        check(not h, f"{n} prints deck-up without supports " + str(h or ""))
    for n, (m, q) in parts_.items():
        b = pc.on_bed(m).bounding_box()
        fits = all(b[i + 3] <= BED[i] for i in range(3))
        parts = len(m.decompose())
        want = {"fit_test": 3, "top_rear_left": 2}.get(n, 1)      # the clamp pad's break-out comb
        check(fits and parts == want, f"{n:24s} {b[3]:4.0f} x {b[4]:4.0f} x {b[5]:4.0f}  pieces {parts}  flat overhang {overhangs(m):5.1f} cm2")
    print("ALL OK" if ok else "FAILED")
    return ok


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
