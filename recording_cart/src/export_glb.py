"""Exports the assembled cart as one coloured glTF binary for a 3D viewer.

Nodes are named "<group>-<part>", group being wood, printed or gear (bought things:
casters, 4i4, laptop, power bar, headphones), so a viewer can toggle each group.
Units are mm; the model is turned Y-up (glTF's convention) with the cart's front facing +Z.

    pip install manifold3d trimesh numpy
    python3 export_glb.py            # writes ../images/cart.glb
"""
import os

import numpy as np
import trimesh

import recording_cart as rc

HERE = os.path.dirname(os.path.abspath(__file__))
COLORS = {"wood": "#c9a26b", "printed": "#c0442f"}
GEAR = {"casters": "#3a3a3a", "boom_clamp": "#1f1f1f", "scarlett": "#a3202c", "scarlett_knobs": "#222222", "laptop": "#b9bcc0",
        "power_bar": "#1e1e1e", "outlets": "#f2c12e", "headphones": "#2b2b2b"}
Z_UP_TO_Y_UP = np.array([[1, 0, 0, 0], [0, 0, 1, 0], [0, -1, 0, 0], [0, 0, 0, 1]], float)   # (x, y, z) -> (x, z, -y)


def _rgba(hex_color):
    h = hex_color.lstrip("#")
    return [int(h[i:i + 2], 16) for i in (0, 2, 4)] + [255]


def main(path=os.path.join(HERE, "..", "images", "cart.glb")):
    groups = [("wood", rc.wood(), lambda k: COLORS["wood"]),
              ("printed", rc.printed(), lambda k: COLORS["printed"]),
              ("gear", rc.context(), lambda k: GEAR[k])]
    scene = trimesh.Scene()
    for group, parts, color in groups:
        for name, man in parts.items():
            mesh = rc.to_trimesh(man)
            mesh.apply_transform(Z_UP_TO_Y_UP)
            mesh.visual = trimesh.visual.ColorVisuals(mesh, face_colors=_rgba(color(name)))
            scene.add_geometry(mesh, node_name=f"{group}-{name}", geom_name=f"{group}-{name}")
    scene.export(path)
    print(f"wrote {os.path.relpath(path)} ({os.path.getsize(path) / 1024:.0f} KB, {len(scene.geometry)} parts)")


if __name__ == "__main__":
    main()
