"""
Two-material kick saddle for the Bambu H2D: a rigid PETG tray with TPU only where it touches the drum.

Grip pads: 2 mm of TPU under the front and back of the tray are the only parts touching the shell.
They grip the finish, protect it and soak up the kick's vibration. The PETG between them is held
2 mm off the shell. The pocket the stand base sits in is plain PETG, 141 mm for the 140 mm base
(the deck's own rubber underside keeps it from sliding).

So the pads don't depend on how well TPU bonds to PETG (untested), they're locked in mechanically:
dovetail keys of TPU run up into the PETG from each pad. The keys are wider inside the PETG than
at its surface, so a pad can't be pulled off even with no bond at all, and they stop short of the
band's ends so it can't slide out. Printed on end, each key is the same dovetail shape on every
layer, so they need no supports.

All the TPU is in the front and back BAND mm of the tray (toward the heads). Printed on end, as
the one-piece saddle is, the H2D only switches nozzles while printing those two bands; the middle
of the print is PETG alone. Same outside shape and same no-support print as kick_saddle.py.

    pip install manifold3d trimesh numpy
    python3 kick_saddle_2mat.py       # writes STLs and Bambu Studio 3MFs to ../stl/ and ../3mf/
"""
import io
import os
import zipfile

import math

import numpy as np

from manifold3d import CrossSection, Manifold

import kick_saddle as k

BAND = 30.0          # TPU is only in the front and back 30 mm
PAD = 2.0            # TPU under the tray, against the shell
CORE = 4.0           # PETG floor thickness at the crown, above the pads (room for the keys)
FLOOR = PAD + CORE   # the pocket floor's height at the crown (one-piece saddle: 3 mm)

# dovetail keys that lock the TPU into the PETG
KEY_NECK = 3.0       # key width where it leaves the TPU
KEY_HEAD = 6.0       # key width at its far end, inside the PETG
KEY_DEPTH = 2.5      # how far each key reaches into the PETG
KEY_PITCH = 16.0     # spacing across the drum
KEY_END = 2.0        # PETG left at each end of a key, so the key can't slide out along it

HERE = os.path.dirname(os.path.abspath(__file__))


def _regions():
    big = 1000.0
    lo, hi = -k.D / 2, k.D / 2
    bands = (k.box(-big, big, lo - 1, lo + BAND, -big, big) +
             k.box(-big, big, hi - BAND, hi + 1, -big, big))
    middle = k.box(-big, big, lo + BAND, hi - BAND, -big, big)
    return bands, middle


def _key(y0, y1):
    """One dovetail key along y, its neck at z = 0, reaching up into the PETG."""
    e = -0.2                         # overlaps the pad it grows from
    pts = [(-KEY_NECK / 2, e), (KEY_NECK / 2, e), (KEY_HEAD / 2, KEY_DEPTH), (-KEY_HEAD / 2, KEY_DEPTH)]
    # extrude along z, then turn so the extrusion runs along y from y0 to y1
    return CrossSection([pts]).extrude(y1 - y0).rotate([90, 0, 0]).translate([0, y1, 0])


def _keys():
    """Dovetail keys up from the grip pads into the PETG, following the curve."""
    lo, hi = -k.D / 2, k.D / 2
    keys = []
    pad_y = ((lo + KEY_END, lo + BAND - KEY_END), (hi - BAND + KEY_END, hi - KEY_END))
    n = int((k.W / 2 - KEY_HEAD) // KEY_PITCH)
    r = k.SHELL_R + PAD
    for i in range(-n, n + 1):
        a = math.degrees(math.asin(i * KEY_PITCH / r))
        for y0, y1 in pad_y:
            keys.append(_key(y0, y1).translate([0, 0, r]).rotate([0, a, 0]).translate([0, 0, -k.SHELL_R]))
    return _union(keys)


def _union(ms):
    out = ms[0]
    for m in ms[1:]:
        out = out + m
    return out


def parts():
    """(petg_core, tpu) in the use frame. Together they are the whole tray."""
    bands, middle = _regions()
    tray = k.saddle(FLOOR)
    near_shell = k.shell_cylinder(k.SHELL_R + PAD)
    # between the bands, lift the PETG off the shell: only the TPU pads touch the drum
    tray = tray - (middle ^ near_shell)
    tpu = tray ^ bands ^ (near_shell + _keys())
    return tray - tpu, tpu


def fit_test(depth=22.0):
    cut = k.box(-k.W, k.W, -k.D / 2 - 1, -k.D / 2 + depth, -100, 100)
    return tuple(m ^ cut for m in parts())


def print_pose(m, ref):
    """On end, like the one-piece saddle; `ref` is the whole object, so both parts move together."""
    lo = ref.rotate([90, 0, 0]).bounding_box()
    return m.rotate([90, 0, 0]).translate([0, 0, -lo[2]])


# ---------- Bambu Studio 3MF: one object, two parts, filament 1 = PETG, filament 2 = TPU ----------
NS = ('xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
      'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021" '
      'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" requiredextensions="p"')


def _mesh_xml(man, oid, offset):
    mesh = man.to_mesh()
    v = np.asarray(mesh.vert_properties)[:, :3] - offset
    f = np.asarray(mesh.tri_verts)
    out = io.StringIO()
    out.write(f'  <object id="{oid}" p:UUID="0000{oid:04d}-81cb-4c03-9d28-80fed5dfa1dc" type="model">\n'
              '   <mesh>\n    <vertices>\n')
    for x, y, z in v:
        out.write(f'     <vertex x="{x:.4f}" y="{y:.4f}" z="{z:.4f}"/>\n')
    out.write('    </vertices>\n    <triangles>\n')
    for a, b, c in f:
        out.write(f'     <triangle v1="{a}" v2="{b}" v3="{c}"/>\n')
    out.write('    </triangles>\n   </mesh>\n  </object>\n')
    return out.getvalue(), len(f)


def write_3mf(path, name, core, tpu, bed=(128, 128)):
    whole = core + tpu
    b = whole.bounding_box()
    offset = np.array([(b[0] + b[3]) / 2, (b[1] + b[4]) / 2, (b[2] + b[5]) / 2])
    height = b[5] - b[2]
    body, comps, part_cfg = [], [], []
    for pid, (mesh, pname, ext) in enumerate(((core, "PETG core", 1), (tpu, "TPU grip", 2)), start=1):
        xml, nf = _mesh_xml(mesh, pid, offset)
        body.append(xml)
        comps.append(f'    <component p:path="/3D/Objects/object_1.model" objectid="{pid}" '
                     f'p:UUID="0001{pid:04d}-b206-40ff-9872-83e8017abed1" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>')
        part_cfg.append(f'    <part id="{pid}" subtype="normal_part">\n'
                        f'      <metadata key="name" value="{pname}"/>\n'
                        f'      <metadata key="matrix" value="1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1"/>\n'
                        f'      <metadata key="extruder" value="{ext}"/>\n'
                        f'      <mesh_stat face_count="{nf}" edges_fixed="0" degenerate_facets="0" facets_removed="0" '
                        f'facets_reversed="0" backwards_edges="0"/>\n    </part>')
    oid = 3
    tr = f"1 0 0 0 1 0 0 0 1 {bed[0]} {bed[1]} {height / 2:.4f}"
    files = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
            ' <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
            ' <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>\n'
            ' <Default Extension="config" ContentType="text/xml"/>\n</Types>\n'),
        "_rels/.rels": (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
            ' <Relationship Target="/3D/3dmodel.model" Id="rel-1" '
            'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>\n</Relationships>\n'),
        "3D/_rels/3dmodel.model.rels": (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
            ' <Relationship Target="/3D/Objects/object_1.model" Id="rel-1" '
            'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>\n</Relationships>\n'),
        "3D/Objects/object_1.model": (
            f'<?xml version="1.0" encoding="UTF-8"?>\n<model unit="millimeter" xml:lang="en-US" {NS}>\n'
            ' <metadata name="BambuStudio:3mfVersion">1</metadata>\n <resources>\n' + "".join(body) +
            ' </resources>\n <build/>\n</model>\n'),
        "3D/3dmodel.model": (
            f'<?xml version="1.0" encoding="UTF-8"?>\n<model unit="millimeter" xml:lang="en-US" {NS}>\n'
            ' <metadata name="BambuStudio:3mfVersion">1</metadata>\n'
            f' <metadata name="Title">{name}</metadata>\n <resources>\n'
            f'  <object id="{oid}" p:UUID="00000001-61cb-4c03-9d28-80fed5dfa1dc" type="model">\n'
            '   <components>\n' + "\n".join(comps) + '\n   </components>\n  </object>\n </resources>\n'
            ' <build p:UUID="2c7c17d8-22b5-4d84-8835-1976022ea369">\n'
            f'  <item objectid="{oid}" p:UUID="00000001-b1ec-4553-aec9-835e5b724bb4" transform="{tr}" printable="1"/>\n'
            ' </build>\n</model>\n'),
        "Metadata/model_settings.config": (
            '<?xml version="1.0" encoding="UTF-8"?>\n<config>\n'
            f'  <object id="{oid}">\n    <metadata key="name" value="{name}"/>\n'
            '    <metadata key="extruder" value="1"/>\n' + "\n".join(part_cfg) + '\n  </object>\n'
            '  <plate>\n    <metadata key="plater_id" value="1"/>\n    <metadata key="plater_name" value=""/>\n'
            '    <metadata key="locked" value="false"/>\n'
            f'    <model_instance>\n      <metadata key="object_id" value="{oid}"/>\n'
            '      <metadata key="instance_id" value="0"/>\n      <metadata key="identify_id" value="110"/>\n'
            '    </model_instance>\n  </plate>\n'
            f'  <assemble>\n   <assemble_item object_id="{oid}" instance_id="0" transform="{tr}" offset="0 0 0" />\n'
            '  </assemble>\n</config>\n'),
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for fname, data in files.items():
            z.writestr(fname, data)


def main():
    stl = os.path.join(HERE, "..", "stl")
    tmf = os.path.join(HERE, "..", "3mf")
    os.makedirs(stl, exist_ok=True)
    os.makedirs(tmf, exist_ok=True)
    for name, (core, tpu) in (("kick_saddle_2mat", parts()), ("kick_saddle_2mat_fit_test", fit_test())):
        whole = core + tpu
        core_p, tpu_p = print_pose(core, whole), print_pose(tpu, whole)
        k.to_trimesh(core_p).export(os.path.join(stl, name + "_petg.stl"))
        k.to_trimesh(tpu_p).export(os.path.join(stl, name + "_tpu.stl"))
        write_3mf(os.path.join(tmf, name + ".3mf"), name, core_p, tpu_p)
        print(f"{name}: PETG {core.volume() / 1000:.1f} cm3, TPU {tpu.volume() / 1000:.1f} cm3, "
              f"overlap {(core ^ tpu).volume():.3f} mm3")


if __name__ == "__main__":
    main()
