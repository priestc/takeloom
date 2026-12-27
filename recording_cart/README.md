# Recording Cart

> There's also a [fully 3D-printed version](printed/README.md) with no plywood or screws.

A rolling plywood box that carries the laptop at seated desk height, with the Scarlett 4i4 hanging under the top like a drawer. It replaces the wire side table: cables get their own shelf, the power strip moves to the back, and the headphones and laptop cables each get a fixed place.

It's built for function, not looks. It's an open-front box of 18 mm plywood on four locking casters. Four small PETG parts handle the mounting.

![Cart from the front](images/cart_front.png)

| | |
|---|---|
| Footprint | 480 × 480 mm square (box and casters). Sized so the power strip's end tabs land on the back panel |
| Top | 480 × 480 mm, flush all round, **700 mm** off the floor |
| Mic boom arm | Clamps on the top's left edge toward the back. A notch in the left side under the top gives the clamp's jaw and knob room, and a hole beside it lets the mic cable into the cable bay |
| 4i4 | Hangs under the top's front edge, knobs facing you, ~650 mm off the floor |
| Cable shelf | 140 mm below the top. Chargers and spare cable go here |
| Power strip | Your 8-outlet metal strip, screwed to the outside of the back by its own end tabs. A long cord slot runs just above it |
| Headphones | Hook on the right side, next to the 4i4's headphone jack |
| Laptop cables | A dock on the top's right edge holds the 4i4 USB and power cable ends at port height |

## Layout

![Cart from the back](images/cart_back.png)

- **Top.** The laptop sits on it. A 60 mm desk grommet near the right rear corner brings the 4i4 USB cable and the laptop power cable up from the cable shelf.
- **Interface bay** (between the top and the cable shelf). The 4i4 slides into two printed rails from the front until it hits their rear stops. It stands on its four rubber feet on the rails' ledges: the feet are only 4–6 mm in from the sides, so the ledges are 26 mm wide and run the full depth, carrying the front feet too. The rubber grips the ledges, so a tug on the rear cables won't pull it out. Its front panel ends up flush with the top's front edge. Its rear jacks face into the bay, which has ~270 mm behind the 4i4 for cable bends, coils and the laptop charger brick.
- **Left side.** The boom arm's C-clamp grips the top's left edge, centred 360 mm back from the front. Since the top is flush, the left side panel has a 90 mm wide × 110 mm deep notch under the top there. The clamp's lower jaw reaches in under the top through it, and the tightening knob has room to turn. Just in front of the notch, a 32 × 60 mm rounded hole lets the mic cable into the cable bay. It's big enough to pass an XLR plug.
- **Cable shelf.** There's a 40 mm gap between the shelf and the back panel, so cables can drop to the floor space below without a hole.
- **Back.** One full-width panel that covers the sides' back edges. The power strip (17.32 × 1.57 × 1.45 in body, a mounting tab at each end) screws straight to it through its own tabs; nothing printed. About 464 mm with the tabs, it nearly spans the 480 mm back. A 380 × 40 mm slot with rounded ends runs just above the strip and opens into the cable bay over the shelf, so every plug's cord loops straight up through it. The strip's own cord hangs down to the wall outlet.
- **Lower bay.** Open storage, e.g. mic stand base, cables, a case. Heavy things here make the cart steadier.

![The 4i4 slides into the rails](images/interface_bay.png)

![Left side: clamp notch and mic cable hole](images/boom_clamp_notch.png)

![Cable dock next to the laptop](images/cable_dock_in_place.png)

The **cable dock** is the "holder" for the two cables that go into the laptop. Each cable presses down into its slot just behind the plug, so the plug sits 7.5 mm above the top, which is the height of the laptop's USB-C ports. Unplug the laptop and both plugs stay parked right where they were. To plug back in, slide the laptop up against them. Screw the dock down where the laptop's ports land: front to back on the top's right edge, as drawn, or on the left edge if you'd rather plug in on that side.

## Measure these first

The 4th gen 4i4's body is measured (7 1/8 × 4 1/2 × 2.24 in = 181 × 114.3 × 56.9 mm, height without the feet; set as `IF_W`, `IF_D`, `IF_H`). Its feet are ~16 mm round, one per corner, about 13 mm in from each edge (`FOOT_D`, `FOOT_INSET`, judged from photos) and the rails are sized around it. The rest are still estimates: check each of these and change the constant at the top of [`src/recording_cart.py`](src/recording_cart.py) before printing:

| Measure | Constant | Default | Why |
|---|---|---|---|
| Height of the 4i4's rubber feet | `FOOT_H` | 4 mm | The rails leave room for the body plus its feet. Feet shorter than 4 mm just leave a little vertical play, and gravity keeps the 4i4 seated either way. Feet taller than 4 mm won't fit. |
| USB cable and power cable diameter (calipers, just behind the plug) | `CABLE_D` | 4.5, 5.0 mm | The dock slots snap around them. |
| Height of the laptop's USB-C port centre above the desk | `CABLE_Z` | 7.5 mm | Puts the parked plugs level with the port. |
| Power strip end tabs: how far they reach past the body | `BAR_TAB` | 12 mm | Only checks that the tabs fit on the 480 mm back. Tip to tip under 480 mm is all that matters. |
| Boom arm clamp: width along the edge, and how far below the top its jaw and knob reach | `CLAMP_W`, `NOTCH_H` | 66 mm, 110 mm notch | From the photo. The notch must clear the jaw and let the knob turn |
| Your casters' overall height | `CASTER_H` | 100 mm | Sets the side panel height so the top lands at 700 mm. |
| Your plywood's real thickness | `T` | 18 mm | Changes the back and shelf widths. |

If 700 mm turns out wrong at your chair, change `TOP_Z`. The side panels and back follow it.

## Cut list (18 mm plywood)

| Part | Qty | Size (mm) | Notes |
|---|---|---|---|
| Top | 1 | 480 × 480 | 60 mm hole for a desk grommet, centred 60 mm from the right edge and 90 mm from the back edge |
| Bottom | 1 | 480 × 480 | |
| Side | 2 | 462 (deep) × 564 (tall) | The back covers their back edges. Left side only: notch 90 wide × 110 deep from the top edge, 315–405 mm from the front; cable hole 32 × 60 mm, rounded ends, centred 284 mm from the front, its top 15 mm below the top edge |
| Back | 1 | 480 × 564 | 380 × 40 mm slot with rounded ends, centred across the width, its top edge 92 mm below the panel's top edge |
| Cable shelf | 1 | 444 × 422 | |

Everything fits on one 4 × 8 ft sheet with a lot left over. Most stores will rip the sheet into 480 mm strips for you, which leaves only crosscuts.

## Shopping list

| Qty | Item | Notes |
|---|---|---|
| 1 | 18 mm (3/4") plywood | See cut list |
| 4 | 3" (75 mm) swivel casters **with brakes**, plate mount | ~100 mm overall. Locking all four keeps the cart from creeping while you play. |
| 16 | Caster screws, #12 × 5/8" pan head | Or what the casters specify. Keep them under 18 mm so they don't come through the bottom. |
| ~30 | #8 × 1-1/2" (4 × 40 mm) wood screws + wood glue | For the box |
| 6 | #8 × 5/8" (4 × 16 mm) **flat-head** wood screws | Rails (4), headphone hook (2) |
| 2 | #8 × 3/4" (4 × 20 mm) pan-head wood screws + washers | Power strip, through its end tabs |
| 2 | #8 × 1" (4 × 25 mm) flat-head wood screws | Cable dock |
| 1 | 60 mm (2-3/8") desk grommet | Optional. A bare sanded hole works too. |
| — | Velcro cable ties | For the cable shelf |
| — | PETG filament | ~170 g for all printed parts |

## Printed parts

![Printed parts in print orientation](images/printed_parts.png)

STLs are in [`stl/`](stl/), already in print orientation. None needs supports.

| Part | Qty | Orientation |
|---|---|---|
| `interface_rail_right.stl`, `interface_rail_left.stl` | 1 each | Standing on its front end (118 mm tall) |
| `headphone_hook.stl` | 1 | On its side |
| `cable_dock.stl` | 1 | As used, flat |

Use PETG with 4 walls and 30% infill. The headphone hook and rails carry load across their layer lines, so don't cut back the walls.

## Build order

1. Cut the panels, the 60 mm grommet hole in the top and the cord slot in the back (drill a 40 mm hole at each end, then saw between them).
2. Glue and screw the sides onto the bottom, then the back across the sides' back edges and the bottom's. Before the glue sets, check that the box is square by measuring both diagonals.
3. Fit the cable shelf with its top face 140 mm below the sides' top edges, front flush and 40 mm clear of the back. Glue it and screw it in through the sides.
4. Screw the top on from above (countersink the screws), flush on all four edges.
5. Turn the box over and screw the casters to the bottom, centred 45 mm in from each edge.
6. Interface rails: slide both rails onto the 4i4 and set it under the top, front panel flush with the front edge and centred. Then screw the flanges up into the top. Fitting the rails around the 4i4 gets the spacing right without measuring.
7. Headphone hook on the right side, its arm ~70 mm below the top surface, near the front. Power strip on the back, its top 15 mm under the slot, screwed through both end tabs. Cable dock on the top where the laptop's ports land.
8. Run the 4i4 USB cable and the laptop power cable up through the grommet into the dock. Coil the slack on the cable shelf with velcro ties.

## Regenerating

```bash
pip install manifold3d trimesh numpy matplotlib pyrender
```

```bash
cd recording_cart/src && python3 recording_cart.py && python3 export_glb.py && python3 render_cart.py
```

`recording_cart.py` writes the STLs. `export_glb.py` writes `images/cart.glb`, the whole cart as one coloured 3D model you can open in any glTF viewer. `render_cart.py` writes the images and checks that no two parts overlap. On a headless Linux box, prefix it with `PYOPENGL_PLATFORM=egl`.
