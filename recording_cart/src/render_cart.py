"""Renders the cart and its printed parts to ../images/, and checks that nothing collides.

    pip install manifold3d trimesh numpy matplotlib pyrender
    python3 render_cart.py
"""
import os

import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

import recording_cart as rc

HERE = os.path.dirname(os.path.abspath(__file__))
IMG = os.path.join(HERE, "..", "images")
WOOD = "#c9a26b"
PRINT = "#c0442f"
CTX = {"casters": "#3a3a3a", "boom_clamp": "#1f1f1f", "scarlett": "#a3202c", "scarlett_knobs": "#222222", "laptop": "#b9bcc0",
       "power_bar": "#1e1e1e", "outlets": "#f2c12e", "headphones": "#2b2b2b"}
_RND = None


def _look_at(eye, target, up=(0, 0, 1)):
    f = np.asarray(target, float) - eye; f /= np.linalg.norm(f)
    r = np.cross(f, up); r /= np.linalg.norm(r)
    u = np.cross(r, f)
    pose = np.eye(4)
    pose[:3, 0], pose[:3, 1], pose[:3, 2], pose[:3, 3] = r, u, -f, eye
    return pose


def figure(parts, path, elev=20, azim=-60, title=None, size=(1000, 900), zoom=1.0):
    """parts: name -> (Manifold, color). azim measured from +x, ccw; the cart's front is -y."""
    import pyrender
    global _RND
    scene = pyrender.Scene(bg_color=[1, 1, 1, 1], ambient_light=[0.25] * 3)
    pts = []
    for name, (man, color) in parts.items():
        t = rc.to_trimesh(man)
        pts.append(t.vertices)
        rgb = list(matplotlib.colors.to_rgb(color))
        mat = pyrender.MetallicRoughnessMaterial(baseColorFactor=rgb + [1], metallicFactor=0.0, roughnessFactor=0.8)
        scene.add(pyrender.Mesh.from_trimesh(t, material=mat, smooth=False))
    p = np.vstack(pts)
    lo, hi = p.min(0), p.max(0)
    c, r = (lo + hi) / 2, np.linalg.norm(hi - lo) / 2
    e, a = np.radians(elev), np.radians(azim)
    d = np.array([np.cos(e) * np.cos(a), np.cos(e) * np.sin(a), np.sin(e)])
    up = (0, 0, 1) if abs(elev) < 85 else (0, 1, 0)
    eye = c + d * r / np.tan(np.radians(11)) / zoom
    scene.add(pyrender.PerspectiveCamera(yfov=np.radians(22), aspectRatio=size[0] / size[1], znear=50.0, zfar=20000.0), pose=_look_at(eye, c, up))
    for de, da, inten in ((35, -40, 2.2), (10, 120, 1.0), (-50, 30, 0.6)):
        ee, aa = np.radians(elev + de), np.radians(azim + da)
        ld = np.array([np.cos(ee) * np.cos(aa), np.cos(ee) * np.sin(aa), np.sin(ee)])
        scene.add(pyrender.DirectionalLight(intensity=inten), pose=_look_at(c + ld * r * 3, c, up))
    if _RND is None:
        _RND = pyrender.OffscreenRenderer(*size)
    _RND.viewport_width, _RND.viewport_height = size
    color, depth = _RND.render(scene)
    color = color.copy(); color[depth == 0] = 255
    fig = plt.figure(figsize=(size[0] / 100, size[1] / 100), dpi=100)
    ax = fig.add_axes([0, 0, 1, 1]); ax.imshow(color); ax.set_axis_off()
    if title:
        ax.text(0.03, 0.97, title, transform=ax.transAxes, fontsize=14, va="top")
    fig.savefig(path, facecolor="white")
    plt.close(fig)


def everything(context=True):
    parts = {k: (m, WOOD) for k, m in rc.wood().items()}
    parts.update({k: (m, PRINT) for k, m in rc.printed().items()})
    if context:
        parts.update({k: (m, CTX[k]) for k, m in rc.context().items()})
    return parts


def checks():
    """Every pair of solid parts must not overlap (touching faces are fine)."""
    solid = {k: m for k, m in rc.wood().items()}
    solid.update(rc.printed())
    ctx = rc.context()
    solid.update({k: ctx[k] for k in ("casters", "laptop", "boom_clamp")})
    solid["power_bar"] = ctx["power_bar"] + ctx["outlets"]   # strip with its outlets
    solid["scarlett"] = ctx["scarlett"] + ctx["scarlett_knobs"]   # body with its feet and knobs
    names = list(solid)
    bad = []
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            v = (solid[names[i]] ^ solid[names[j]]).volume()
            if v > 1.0:
                bad.append((names[i], names[j], v))
    for a, b, v in bad:
        print(f"  OVERLAP {a} / {b}: {v:.0f} mm3")
    # the 4i4 stands on the ledges by its feet and clears the flanges
    feet_z = rc.TOP_Z0 - rc.RAIL_FLANGE_T - rc.IF_TOP_CLR - rc.IF_H - rc.FOOT_H
    ledge_top = rc.TOP_Z0 - rc.RAIL_H + rc.RAIL_LEDGE_T
    print(f"  4i4 feet bottom {feet_z:.1f}, ledge top {ledge_top:.1f}  ({'ok' if abs(feet_z - ledge_top) < 0.01 else 'MISMATCH'})")
    reach = rc.IF_CLR + rc.RAIL_LEDGE_W - (rc.FOOT_INSET + rc.FOOT_D / 2)
    print(f"  ledge reaches {reach:.1f} mm past the feet's inner edges ({'ok' if reach > 2 else 'TOO NARROW'})")
    print(f"  4i4 hangs {rc.TOP_Z0 - ledge_top + rc.RAIL_LEDGE_T:.0f} mm under the top; "
          f"{ledge_top - rc.RAIL_LEDGE_T - rc.SHELF_Z1:.0f} mm above the cable shelf")
    print(f"  overall: {rc.W:.0f} W x {rc.W:.0f} D x {rc.TOP_Z:.0f} H mm; side panels {rc.SIDE_H:.0f} tall")
    return not bad


def main():
    os.makedirs(IMG, exist_ok=True)
    print("checks:")
    ok = checks()
    print("  all clear" if ok else "  FAILED")
    figure(everything(), os.path.join(IMG, "cart_front.png"), elev=18, azim=-62, title="Front: 4i4 under the top, headphone hook on the right")
    figure(everything(), os.path.join(IMG, "cart_back.png"), elev=18, azim=125, title="Back: power strip on its own tabs, cord slot above it")
    figure(everything(context=False), os.path.join(IMG, "cart_bare.png"), elev=22, azim=-55, title="Just the build: plywood + printed parts")
    # close-ups
    top = {k: v for k, v in everything().items() if k in ("top", "side_right", "cable_dock", "laptop", "headphone_hook", "headphones")}
    clip = rc.box(rc.W - 200, rc.W + 50, 120, rc.W - 90, 600, 760)
    top = {k: (m ^ clip, c) for k, (m, c) in top.items() if not (m ^ clip).is_empty()}
    figure(top, os.path.join(IMG, "cable_dock_in_place.png"), elev=35, azim=-25, title="Cable dock beside the laptop's ports")
    bay = {k: v for k, v in everything().items() if k in ("top", "side_left", "side_right", "cable_shelf", "interface_rail_left",
                                                          "interface_rail_right", "scarlett", "scarlett_knobs", "back")}
    clip = rc.box(-80, rc.W + 10, -20, rc.W + 10, rc.SHELF_Z0, rc.TOP_Z)
    bay = {k: (m ^ clip, c) for k, (m, c) in bay.items() if not (m ^ clip).is_empty()}
    figure(bay, os.path.join(IMG, "interface_bay.png"), elev=-12, azim=-70, title="The 4i4 slides into the rails from the front", size=(1100, 600), zoom=1.5)
    # left side: boom clamp notch and mic cable hole
    near = {k: v for k, v in everything().items() if k in ("top", "side_left", "back", "cable_shelf", "boom_clamp", "bottom")}
    clip = rc.box(-120, rc.W + 10, rc.CLAMP_Y - 200, rc.W + 10, rc.SHELF_Z0 - 60, rc.TOP_Z + 260)
    near = {k: (m ^ clip, c) for k, (m, c) in near.items() if not (m ^ clip).is_empty()}
    figure(near, os.path.join(IMG, "boom_clamp_notch.png"), elev=12, azim=200, title="Left side: clamp notch and mic cable hole", zoom=1.0)
    no_clamp = {k: v for k, v in near.items() if k != "boom_clamp"}
    figure(no_clamp, os.path.join(IMG, "boom_clamp_notch_empty.png"), elev=12, azim=200, title="Same, without the clamp", zoom=1.0)
    # printed parts laid out as printed
    layout, x = {}, 0.0
    for name, (m, qty) in rc.print_parts().items():
        lo, hi = np.array(m.bounding_box()[:3]), np.array(m.bounding_box()[3:])
        layout[name] = (m.translate([x - lo[0], -lo[1], -lo[2]]), PRINT)
        x += hi[0] - lo[0] + 15
    figure(layout, os.path.join(IMG, "printed_parts.png"), elev=40, azim=-70, title="Printed parts, in print orientation", size=(1100, 650))


if __name__ == "__main__":
    main()
