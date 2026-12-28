"""Renders the printed cart to ../images/ and exports it as a coloured glTF model.

    pip install manifold3d trimesh numpy matplotlib pyrender
    python3 render_printed.py
"""
import os

import numpy as np
import trimesh

import printed_cart as pc
import recording_cart as rc
from export_glb import Z_UP_TO_Y_UP, _rgba
from render_cart import CTX as CART_CTX, figure as _figure

IMG = os.path.join(pc.HERE, "..", "images")
# The filaments: SUNLU PETG 4-pack, plus part rolls of black and bone white. Colours are
# sampled from the shop photos, bone white from a photo of the spool; black is a guess.
FILAMENT = {"green": "#607f42", "brown": "#3a1f14", "oak": "#baa181", "beige": "#efccbf", "black": "#242424", "bone": "#e4dbbf"}
# Which part is printed in what; the first matching prefix wins. Each colour fits two 1 kg rolls.
PLAN = (("base", "brown"), ("wall", "green"), ("fit_test", "green"), ("top_front", "oak"), ("top_rear", "beige"),
        ("shelf", "oak"), ("speaker_rib", "oak"), ("key", "bone"), ("peg", "bone"), ("usb_cradle", "bone"), ("usb_lid", "bone"), ("", "black"))
MID_CUT = 160.0        # the speaker picture is cut away here
CTX = {**CART_CTX, "ballast": "#d3d7da", "speakers": "#26282b", "speaker_drivers": "#8d949a", "usb_plugs": "#c9ccd0", "usb_cables": "#e8e9eb"}


def color(part):
    return FILAMENT[next(c for prefix, c in PLAN if part.startswith(prefix))]


def linear(hex_color):
    """Renderers and glTF want linear light; hex colours are sRGB and look washed out without this."""
    v = np.array(_rgba(hex_color)[:3]) / 255
    return tuple(np.where(v <= 0.04045, v / 12.92, ((v + 0.055) / 1.055) ** 2.4))


def linear_rgba(hex_color):
    return [round(v * 255) for v in linear(hex_color)] + [255]


def figure(parts, path, **kw):
    _figure({n: (m, linear(c)) for n, (m, c) in parts.items()}, path, **kw)


def everything(context=True):
    parts = {**pc.tiles(), **pc.small_in_place(), "keys": pc.keys_in_place()}
    out = {n: (m, color(n)) for n, m in parts.items()}
    if context:
        out.update({n: (m, CTX[n]) for n, m in pc.context().items()})
    return out


def exploded():
    out = {}
    lift = {"base": 0, "wall_lower": 90, "shelf": 330, "wall_upper": 220, "top": 420}
    for n, (m, c) in everything(False).items():
        group = next((g for g in lift if n.startswith(g)), None)
        if group:
            dx = 0 if n == "wall_upper_back" else 45 if "right" in n else -45
            dy = 110 if n == "wall_upper_back" else 45 if "rear" in n else -45
            out[n] = (m.translate([dx, dy, lift[group]]), c)
        elif n.startswith("speaker_rib"):
            out[n] = (m.translate([0, 45, 70]), c)
    return out


def clipped(parts, clip):
    return {k: (m ^ clip, c) for k, (m, c) in parts.items() if not (m ^ clip).is_empty()}


def main():
    os.makedirs(IMG, exist_ok=True)
    img = lambda n: os.path.join(IMG, n)
    all_, W = everything(), rc.W
    figure(all_, img("cart_front.png"), elev=18, azim=-62)
    figure(all_, img("cart_back.png"), elev=18, azim=125)
    figure(exploded(), img("exploded.png"), elev=20, azim=-60, size=(1000, 1200))
    under = {k: v for k, v in all_.items() if k.startswith(("top", "interface", "scarlett", "keys"))}
    figure(clipped(under, rc.box(-9, W + 9, -20, W + 9, 580, 720)), img("top_underside.png"), elev=-40, azim=-70, size=(1100, 800))
    left = {k: v for k, v in all_.items() if k != "laptop"}
    figure(clipped(left, rc.box(-120, W + 9, 180, W + 60, 440, 900)), img("boom_clamp.png"), elev=12, azim=200)
    low = {k: v for k, v in all_.items() if k.startswith(("base", "casters", "ballast"))}
    figure(low, img("ballast.png"), elev=38, azim=-60, size=(1100, 800))
    bay = {k: v for k, v in all_.items() if k.startswith(("base", "casters", "ballast", "wall_lower", "speaker"))}
    figure(clipped(bay, rc.box(MID_CUT, W + 60, -20, W + 60, 0, 600)), img("speakers.png"), elev=16, azim=205, size=(1100, 900))
    bare = {k: v for k, v in all_.items() if k.startswith(("top", "usb"))}
    figure(bare, img("laptop_bay.png"), elev=42, azim=-70, size=(1200, 850))
    # the right-hand USB slide, plugged in and pulled back, with the lid left off the laptop
    near = {k: v for k, v in bare.items() if k.startswith(("top", "key")) or "right" in k}
    base = pc.laptop() ^ rc.box(0, W, 0, W, 0, pc.LAP_FLOOR + pc.LAP_H_DECK)
    for name, pull in (("usb_in.png", 0.0), ("usb_out.png", pc.USB_TRAVEL)):
        now = {**near, "laptop": (base, CTX["laptop"])}
        now.update({n: (m, FILAMENT["bone"]) for n, m in pc.usb_slides(pull).items() if "right" in n})
        now.update({n: (m, CTX[n]) for n, m in pc.usb_gear(pull).items()})
        figure(clipped(now, rc.box(345, W + 30, 215, 345, 640, 730)), img(name), elev=38, azim=-48, size=(900, 800))
    lay, x = {}, 0
    parts = pc.print_parts()
    for n in ("fit_test", "key", "peg", "interface_rail_right", "headphone_hook", "strip_bracket_left", "usb_track_test", "usb_cradle_hub", "usb_lid_hub"):
        m = pc.on_bed(parts[n][0])
        lay[n] = (m.translate([x, 0, 0]), color(n))
        x += m.bounding_box()[3] + 15
    figure(lay, img("small_parts.png"), elev=40, azim=-70, size=(1100, 600), zoom=1.3)

    figure({"plug_gauge": (pc.plug_gauge(), "#8fa7b3")}, img("plug_gauge.png"), elev=62, azim=-90, size=(1100, 420), zoom=2.0)

    figure({"gap_gauge": (pc.gap_gauge(), "#8fa7b3")}, img("gap_gauge.png"), elev=55, azim=-80, size=(1100, 800), zoom=1.2)

    scene = trimesh.Scene()
    for n, (m, c) in all_.items():
        t = rc.to_trimesh(m)
        t.apply_transform(Z_UP_TO_Y_UP)
        t.visual = trimesh.visual.ColorVisuals(t, face_colors=linear_rgba(c))
        group = "gear" if n in CTX else "printed"
        scene.add_geometry(t, node_name=f"{group}-{n}", geom_name=f"{group}-{n}")
    scene.export(img("cart.glb"))


if __name__ == "__main__":
    main()
