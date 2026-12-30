"""Animates how a USB slide works: ../images/usb_slide.mp4.

    pip install manifold3d trimesh numpy matplotlib pyrender pillow      (and ffmpeg on the path)
    python3 animate_usb.py                 # the whole film
    python3 animate_usb.py still 2 4.5     # one frame of scene 2 at 4.5 s, to usb_still.png
    python3 animate_usb.py steps           # the test parts step by step: ../images/usb_test_steps.png
"""
import functools
import os
import subprocess
import sys
import tempfile

import numpy as np

import printed_cart as pc
import recording_cart as rc
from render_cart import _look_at
from render_printed import FILAMENT, IMG, linear

FPS, SIZE, SS = 24, (1280, 960), 2
HEAD, FOOT = 96, 128                # strips for the title and the caption
PLUG = "hub"
OUT = pc.USB_TRAVEL
BASE, LID, TABLE = FILAMENT["bone"], "#7fa35a", FILAMENT["beige"]     # lid recoloured, to tell the parts apart
PLUG_C, CABLE_C, LAP_C, ARROW = "#3f6fa3", "#30343a", "#a9afb6", "#e2491f"
box = rc.box


def ease(t, a, b):
    x = min(1.0, max(0.0, (t - a) / (b - a)))
    return x * x * (3 - 2 * x)


def local(m):
    """Cart -> slide frame, right-hand slide."""
    return m.translate([-(pc.LAP_X + pc.LAP_U), -pc.USB_Y, 0])


@functools.lru_cache(None)
def solids():
    near = box(-42, 88, -58, 36, 672, 740)
    top = local(pc.top()) ^ near
    lap = local(pc.laptop() ^ box(0, rc.W, 0, rc.W, 0, pc.LAP_FLOOR + pc.LAP_H_DECK)) ^ near
    return {"top": top, "lap": lap, "base": pc.usb_cradle(PLUG), "lid": pc.usb_lid(), "plug": pc.usb_plug(PLUG)}


@functools.lru_cache(400)
def cable(pull):
    return local(pc.usb_cable(1, pull)) ^ box(-42, 88, -58, 36, 672, 740)


def stub():
    x = pc.PLUG_GAP[PLUG] + pc.PLUGS[PLUG][0] + 5
    return rc.A_TO_X(rc.cyl_z(0, 0, 0, 34, 5, 32), [[0, 0, 1], [1, 0, 0], [0, 1, 0]]).translate([x, 0, pc.USB_Z])


def arrow(at, d, n=14.0):
    """A flat arrow with its tail at `at`, pointing along the unit axis d, lying in the plane that has t or z."""
    from manifold3d import CrossSection, Manifold
    cs = CrossSection([[(0, -1.3), (n - 6, -1.3), (n - 6, -3.8), (n, 0), (n - 6, 3.8), (n - 6, 1.3), (0, 1.3)]])
    m = Manifold.extrude(cs, 1.6).translate([0, 0, -0.8])
    m = {"+s": lambda: m, "-s": lambda: m.rotate([0, 0, 180]), "+z": lambda: rc.A_TO_X(m, [[0, 0, 1], [0, 1, 0], [1, 0, 0]]),
         "-z": lambda: rc.A_TO_X(m, [[0, 0, 1], [0, 1, 0], [-1, 0, 0]])}[d]()
    return m.translate(at)


def cradle(pull=0.0, up=0.0, lid_on=True, wire=True):
    s = solids()
    out = {"base": (s["base"], BASE), "plug": (s["plug"], PLUG_C)}
    if lid_on:
        out["lid"] = (s["lid"], LID)
    out = {k: (m.translate([pull, 0, up]), c) for k, (m, c) in out.items()}
    if wire:
        out["cable"] = (cable(round(pull, 2)).translate([0, 0, up]), CABLE_C)
    return out


def cut(parts, clip, keep=()):
    return {k: (m if k in keep else m ^ clip, c) for k, (m, c) in parts.items()}


# Each scene: (seconds, function of time -> parts, camera (elev, azim, centre, radius), title, caption)
def turned(parts, deg):
    """Rolled over about the plug, by hand."""
    return {k: (m.translate([0, 0, -694]).rotate([deg, 0, 0]).translate([0, 0, 694]), c) for k, (m, c) in parts.items()}


def scene_cradle(t):
    s = solids()
    drop, off = 26 * (1 - ease(t, 0.8, 2.6)), 34 * (1 - ease(t, 3.6, 5.2))
    parts = {"base": (s["base"], BASE), "plug": (s["plug"].translate([0, 0, -drop]), PLUG_C), "cable": (stub().translate([0, 0, -drop]), CABLE_C)}
    if t > 3.0:
        parts["lid"] = (s["lid"].translate([-off, 0, 0]), LID)
    cap = "Upside down: press the plug in. The opening at the back squeezes its soft boot." if t < 3.2 else "The lid slides in over it from the laptop end, and clicks." if t < 5.5 else "Turn it over. The finger hole is right over the plug, so you push in line with it."
    cam, k = (38, -128, (12, 0, 694), 32), ease(t, 8.4, 10.0)
    if k > 0:
        cap = "Cut open: the thin wall in front of the plug pulls it out. The pocket behind it pushes it in."
        parts = cut(parts, box(-20, 99, -40 + 40 * k, 40, 600, 800))
        cam = (38 - 18 * k, -128 + 40 * k, (12, 0, 694), 32 - 10 * k)
    return turned(parts, 180 * (1 - ease(t, 5.6, 7.0))), cam, "1. The cradle is a block with a lid underneath", cap


def scene_track(t):
    s = solids()
    z, x = 24 * (1 - ease(t, 1.6, 3.2)), -pc.USB_LOAD + (pc.USB_LOAD + OUT) * ease(t, 4.2, 6.2)
    parts = {"top": (s["top"], TABLE)}
    if t > 1.2:
        parts["base"] = (s["base"].translate([x, 0, z]), BASE)
    if 3.4 < t < 6.3:
        parts["arrow"] = (arrow([x + 6, 4, 706], "+s", 16), ARROW)
    cap = ("The track is cut into the tabletop itself. There is no separate rail." if t < 1.8 else
           "With the laptop out, the cradle goes in at the end of the track..." if t < 3.8 else
           "...and slides into it. The laptop then blocks the way back out.")
    cam = (42, -40, (18, -6, 696), 58)
    if t > 7.2:
        k = ease(t, 7.2, 8.8)
        parts = cut(parts, box(-60, 99 - 81 * k, -60, 60, 600, 800))
        cap = "Cut open: the cradle's foot sits under the edges of the track."
        cam = (42 - 28 * k, -40 + 50 * k, (18 + 9 * k, -6, 696), 58 - 26 * k)
    return parts, cam, "2. The track is part of the tabletop", cap


def scene_slide(t):
    s = solids()
    pull = OUT * (1 - ease(t, 1.0, 2.4) + ease(t, 3.6, 5.0) - ease(t, 8.2, 9.6) + ease(t, 11.0, 12.4))
    parts = {"top": (s["top"], TABLE), "lap": (s["lap"], LAP_C), **cradle(pull)}
    if 0.6 < t < 2.5 or 7.8 < t < 9.7:
        parts["arrow"] = (arrow([pull + 24, 4, 704], "-s"), ARROW)
    if 3.2 < t < 5.1 or 10.6 < t < 12.5:
        parts["arrow"] = (arrow([pull + 6, 4, 704], "+s"), ARROW)
    k = ease(t, 6.0, 7.6)
    if k > 0:
        parts = cut(parts, box(-60, 99, -60 + 60 * k, 60, 600, 800), keep=("arrow",))
    cap = ("With a fingertip in the hole, push the cradle in. The plug goes into the laptop." if t < 2.8 else "Pushed in, there is 11 mm of empty track behind the cradle." if t < 3.6 else "Pull it back 11 mm along the track, and the plug comes out." if t < 6.0 else
           "Cut down the middle: the cable runs through a hidden tunnel inside the table." if t < 10.6 else
           "Pulled back, the end of the track stops it.")
    return parts, (46 - 30 * k, -52 - 30 * k, (22 + 2 * k, -4 + 4 * k, 697), 54 - 14 * k), "3. It slides 11 mm, in and out", cap


@functools.lru_cache(None)
def play():
    """How far the cradle can rise before it meets the track's lips."""
    s, z = solids(), 0.0
    while (s["base"].translate([0, 0, z + 0.02]) ^ s["top"]).volume() < 0.3:
        z += 0.02
    return z


def scene_lift(t):
    s = solids()
    tug = max(ease(t, a, a + 0.25) - ease(t, a + 1.0, a + 1.25) for a in (2.2, 4.0, 5.8))
    parts = {"top": (s["top"], TABLE), **cradle(0.0, play() * tug)}
    parts = cut(parts, box(-50, 12, -60, 60, 600, 800))
    if tug > 0.05:
        parts["arrow"] = (arrow([11, 0, 702 + 1.5 * tug], "+z", 12), ARROW)
    cap = ("Cut across the track: the cradle's foot is wider than the opening above it." if t < 2.1 else
           f"Pull up and it moves {play():.1f} mm, then the tabletop stops it. It can only slide in and out.")
    return parts, (10, 14, (12, -8, 698), 30), "4. It can't lift off", cap


def scene_laptop(t):
    s = solids()
    pull, up = OUT * ease(t, 0.8, 2.0), 30 * ease(t, 2.8, 5.0)
    parts = {"top": (s["top"], TABLE), "lap": (s["lap"].translate([0, 0, up]), LAP_C), **cradle(pull)}
    if 0.4 < t < 2.1:
        parts["arrow"] = (arrow([pull + 6, 4, 704], "+s"), ARROW)
    return parts, (36, -52, (18, -6, 706), 62), "5. Pull both cradles back to take the laptop", "The cradles stay on the cart, lined up for next time."


SCENES = [(13.5, scene_cradle), (11.5, scene_track), (14.0, scene_slide), (8.0, scene_lift), (6.5, scene_laptop)]
_R = None


def steps():
    """Six stills with the test print's own parts, in one picture."""
    from PIL import Image
    s, plug, grip = solids(), "charger", "e"
    table, mine = {"top": (pc.usb_bench(), TABLE)}, {"base": (pc.usb_cradle(plug, grip), BASE), "plug": (pc.usb_plug(plug), PLUG_C), "lid": (s["lid"], LID)}
    lap = {"lap": (local(pc.laptop()), LAP_C), "counter": (box(-330, 110, -215, 75, 676, pc.LAP_FLOOR - 0.01), "#d8d9da")}
    close = {"lap": (lap["lap"][0] ^ box(-60, 1, -48, 48, 0, pc.LAP_FLOOR + pc.LAP_H_DECK), LAP_C)}
    red = lambda at, d, n=16.0: {"arrow": (arrow(at, d, n), ARROW)}
    move = lambda parts, *d: {k: (m.translate(d), c) for k, (m, c) in parts.items()}
    apart = lambda dz, ds: turned({**mine, "plug": (mine["plug"][0].translate([0, 0, -dz]), PLUG_C), "lid": (s["lid"].translate([-ds, 0, 0]), LID)}, 180)
    load = apart(20, 0); load.pop("lid")
    cam = (42, -50, (22, 0, 690), 48)
    panels = [({**load, **red([12, -17, 722], "-z", 16)}, (38, -128, (12, 0, 700), 32),
               "1. Press the plug in", "Turn the cradle upside down. The letter, D to G, is on its side."),
              ({**apart(0, 22), **red([-32, -14, 701], "+s")}, (38, -128, (2, 0, 694), 34),
               "2. Slide the lid on", "From the plug's metal end, until it clicks. The two thin ribs go against the plug."),
              ({**table, **move(mine, -34, 0, 0), **red([-26, -20, 704], "+s", 20)}, (42, -50, (10, 0, 690), 56),
               "3. Turn it over, slide it into the table", "From the end with the two feelers, the plug's metal end last."),
              ({**table, **move(mine, OUT, 0, 0), **lap, **red([66, 0, 694], "-s", 16)}, (34, -52, (-100, -40, 730), 180),
               "4. Put both on the same flat surface", "Push the table up against the laptop's right side, at its rear port. Line the plug up by eye."),
              ({**table, **mine, **close, **red([34, 0, 704], "-s")}, cam,
               "5. Push in = plugged in", "Fingertip in the hole. Hold the table still with the other hand."),
              ({**table, **move(mine, OUT, 0, 0), **close, **red([28, 0, 704], "+s")}, cam,
               "6. Pull back = unplugged", "11 mm, until the track stops it.")]
    out = Image.new("RGB", (2 * SIZE[0], 3 * SIZE[1]), "white")
    for i, panel in enumerate(panels):
        SCENES.append((1, lambda t, q=panel: q))
        out.paste(draw(len(SCENES) - 1, 0), (i % 2 * SIZE[0], i // 2 * SIZE[1]))
        SCENES.pop()
    out.save(os.path.join(IMG, "usb_test_steps.png"))


def draw(i, t):
    import pyrender
    from PIL import Image, ImageDraw, ImageFont
    global _R
    parts, (elev, azim, c, r), title, cap = SCENES[i][1](t)
    w, h = SIZE[0], SIZE[1] - HEAD - FOOT
    scene = pyrender.Scene(bg_color=[1, 1, 1, 1], ambient_light=[0.22] * 3)
    for m, col in parts.values():
        if m.is_empty():
            continue
        mat = pyrender.MetallicRoughnessMaterial(baseColorFactor=[*linear(col), 1], metallicFactor=0.0, roughnessFactor=0.8)
        scene.add(pyrender.Mesh.from_trimesh(rc.to_trimesh(m), material=mat, smooth=False))
    ray = lambda e, a: np.array([np.cos(np.radians(e)) * np.cos(np.radians(a)), np.cos(np.radians(e)) * np.sin(np.radians(a)), np.sin(np.radians(e))])
    c = np.array(c, float)
    scene.add(pyrender.PerspectiveCamera(yfov=np.radians(22), aspectRatio=w / h, znear=20.0, zfar=3000.0), pose=_look_at(c + ray(elev, azim) * r / np.tan(np.radians(11)), c))
    for de, da, power in ((35, -40, 1.7), (10, 120, 0.7), (15, 35, 0.8)):
        scene.add(pyrender.DirectionalLight(intensity=power), pose=_look_at(c + ray(elev + de, azim + da) * r * 3, c))
    if _R is None:
        _R = pyrender.OffscreenRenderer(w * SS, h * SS)
    rgb, depth = _R.render(scene)
    rgb = rgb.astype(np.float32)
    # ink lines where the surface bends or jumps, so edges read on plain colours
    d = np.where(depth == 0, 3000.0, depth)
    inv = 1.0 / d                                               # linear across a flat face, so only edges show
    bend = np.maximum(abs(inv[2:, 1:-1] + inv[:-2, 1:-1] - 2 * inv[1:-1, 1:-1]), abs(inv[1:-1, 2:] + inv[1:-1, :-2] - 2 * inv[1:-1, 1:-1])) * d[1:-1, 1:-1] ** 2
    ink = np.clip((bend - 0.03) / 0.10, 0, 1) * 0.6
    rgb[1:-1, 1:-1] *= (1 - ink)[..., None]
    rgb[depth == 0] = 255
    im = Image.new("RGB", SIZE, "white")
    im.paste(Image.fromarray(rgb.astype(np.uint8)).resize((w, h), Image.LANCZOS), (0, HEAD))
    dr = ImageDraw.Draw(im)
    font = lambda n, bold: ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", n, index=1 if bold else 0)
    dr.text((44, 28), title, font=font(42, True), fill="#1c1c1c")
    lines, line = [], ""
    for word in cap.split():
        if dr.textlength(f"{line} {word}", font=font(32, False)) > w - 88:
            lines.append(line); line = word
        else:
            line = f"{line} {word}".strip()
    for n, line in enumerate(lines + [line]):
        dr.text((44, HEAD + h + 22 + 42 * n), line, font=font(32, False), fill="#1c1c1c")
    return im


def render_scene(i, path):
    p = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "%dx%d" % SIZE, "-r", str(FPS), "-i", "-",
                          "-c:v", "libx264", "-crf", "20", "-pix_fmt", "yuv420p", path], stdin=subprocess.PIPE)
    for f in range(round(SCENES[i][0] * FPS)):
        p.stdin.write(draw(i, f / FPS).tobytes())
    p.stdin.close()
    if p.wait():
        raise RuntimeError("ffmpeg failed")


def main():
    if sys.argv[1:2] == ["still"]:
        draw(int(sys.argv[2]) - 1, float(sys.argv[3])).save(sys.argv[4] if len(sys.argv) > 4 else "usb_still.png")
    elif sys.argv[1:2] == ["steps"]:
        steps()
    elif sys.argv[1:2] == ["scene"]:
        render_scene(int(sys.argv[2]), sys.argv[3])
    else:
        with tempfile.TemporaryDirectory() as tmp:
            paths = [os.path.join(tmp, f"{i}.mp4") for i in range(len(SCENES))]
            jobs = [subprocess.Popen([sys.executable, __file__, "scene", str(i), p]) for i, p in enumerate(paths)]
            if any([j.wait() for j in jobs]):
                raise SystemExit("a scene failed")
            with open(os.path.join(tmp, "list"), "w") as f:
                f.writelines(f"file '{p}'\n" for p in paths)
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", os.path.join(tmp, "list"), "-c", "copy", "-movflags", "+faststart",
                            os.path.join(IMG, "usb_slide.mp4")], check=True)


if __name__ == "__main__":
    main()
