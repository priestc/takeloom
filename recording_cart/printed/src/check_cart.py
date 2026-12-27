"""Checks the printed cart: overlaps, loose bits, bed fit, pockets, pegs and overhangs."""
import numpy as np

import printed_cart as pc
import recording_cart as rc

BED = (310.0, 310.0, 320.0)      # H2D, leaving room for a brim


def overhangs(m):
    """Area (cm2) of faces that point down more than 50 degrees past vertical, off the bed."""
    t = rc.to_trimesh(pc.on_bed(m))
    down = (t.face_normals[:, 2] < -0.77) & (t.triangles_center[:, 2] > 0.3)
    return t.area_faces[down].sum() / 100


def main():
    ok = True

    def check(good, msg):
        nonlocal ok
        ok &= bool(good)
        print(("  ok    " if good else "  FAIL  ") + msg)

    tiles, small, ctx = pc.tiles(), pc.small_in_place(), pc.context()
    solid = {**tiles, **small, "keys": pc.keys_in_place()}
    solid.update({k: ctx[k] for k in ("casters", "laptop", "boom_clamp", "headphones", "ballast", "speakers")})
    solid["power_bar"] = ctx["power_bar"] + ctx["outlets"]
    solid["scarlett"] = ctx["scarlett"] + ctx["scarlett_knobs"]
    names, bad = list(solid), []
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            v = (solid[a] ^ solid[b]).volume()
            if v > 1:
                bad.append(f"{a}/{b} {v:.0f} mm3")
    check(not bad, "no parts overlap " + "; ".join(bad))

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

    for n, (m, q) in pc.print_parts().items():
        b = pc.on_bed(m).bounding_box()
        fits = all(b[i + 3] <= BED[i] for i in range(3))
        parts = len(m.decompose())
        want = 3 if n == "fit_test" else 1
        check(fits and parts == want, f"{n:24s} {b[3]:4.0f} x {b[4]:4.0f} x {b[5]:4.0f}  pieces {parts}  flat overhang {overhangs(m):5.1f} cm2")
    print("ALL OK" if ok else "FAILED")
    return ok


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
