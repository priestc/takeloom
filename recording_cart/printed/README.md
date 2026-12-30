# Recording Cart, fully 3D-printed

The [plywood cart](../README.md) redesigned so everything except the casters is printed. There are no screws, bolts or glue in the structure. It keeps the same footprint, height and layout: 480 × 480 mm, top at 700 mm, 4i4 under the front edge, cable shelf, boom clamp notch, power strip on the back. It also holds a pair of M-Audio AV40 speakers, facing out of the back.

**Status:** designed, checked for collisions and sliced in software. Nothing has been printed yet, and the strength is estimated, not tested. Print the fit test first.

![Front](images/cart_front.png)
![Back](images/cart_back.png)

## How it goes together

![Exploded view](images/exploded.png)

- **Tiles.** The base, shelf and top are four tiles each. The walls are two tiers of four L-shaped corners, plus a panel above the speaker opening. All of them fit an H2D bed.
- **Keys** (bone white). One double-headed wedge, 61 of them, clamps every seam. The sides taper 5°, so tapping a key in pulls the seam shut. To take one out, hook it through its small hole.
- **Pegs.** 6 mm pegs line the tiles up before the keys go in.
- **Staggered seams.** The lower tier's wall seams are 60 mm away from the upper tier's, like bricks, so no seam runs the full height.
- **Lattice walls.** The walls are an open diamond mesh, solid only around the keys, pegs, hooks and shelf ledges, and in the posts beside the speaker opening. The bars are steep enough to print upright without supports, and the generator adds a small gusset wherever a solid patch would start in mid-air.
- **Mesh shelf.** The cable shelf is a thin grid of 20 mm holes on shallow ribs, 264 g in all. It is for cables and a USB hub, about 1 kg. By a rough calculation it sags 1 to 2 mm under that.
- **Labels.** Every part has its name sunk 0.4 to 0.6 mm into a face that nothing presses on: trays underneath, walls inside, the USB cradles on one side. Only the pegs are too small for one.
- **Hang-on parts.** The headphone hook and power strip brackets hook through windows in the walls. The 4i4 rails slide into dovetails in the top.

![Underside of the top](images/top_underside.png)

## Ballast

![The base with three blocks in it](images/ballast.png)

The base floor has eight wells for home-cast aluminium blocks, 1.5 × 2 × 6.25 in (38.1 × 50.8 × 158.75 mm). A block drops in from above, sits flush with the floor and stays put by gravity. Lift it out by the finger notch.

Put the first three at the **front**: two on the right, one on the left. The speakers sit at the back and cover most of the rear wells, so those are only reachable with the speakers out.

Calculated with the laptop, gear and speakers on board, but without the boom arm:

| Blocks | Total weight | Centre of gravity | To tip it left | To tip it backward |
|---|---|---|---|---|
| 0 | 17.4 kg | 401 mm up | 3.5 kg at 1 m | 2.5 kg at 1 m |
| 3 | 19.9 kg | 366 mm up | 4.1 kg at 1 m | 3.3 kg at 1 m |
| 8 | 24.1 kg | 324 mm up | 4.8 kg at 1 m | 3.8 kg at 1 m |

This assumes solid aluminium at 0.83 kg a block. Weigh yours: castings with bubbles in them are lighter. The speakers are counted as 6.34 kg for the pair; sources disagree on whether that is the pair or each one, and heavier speakers only make it steadier. "At 1 m" is measured out from the casters on that side.

## Laptop recess

![The top with its laptop recess](images/laptop_bay.png)

The top is shaped for a **Framework Laptop 13**, using the numbers in [Framework's own CAD](https://github.com/FrameworkComputer/Framework-Laptop-13) (CC BY 4.0). The laptop is centred left to right, and 27 mm forward of centre front to back: the left USB slide has to stay in front of the boom clamp. Its feet stand 13 mm below the surface, which puts the keyboard deck level with the tabletop, with about 1 mm of room around the edge. Small pads on all four sides close that to 0.3 mm against the CAD, so the laptop always lands in the same place for the USB slides.

- **Fan intake.** A 173 × 33 mm opening goes right through the top under the intake grille, so the fan draws cool air from the bay below.
- **Exhaust.** The hot air leaves through the hinge gap. A 19 mm deep trough behind it ramps the air up and back. It has a solid floor on purpose: a hole there would feed hot air back to the intake.
- **Laptop speakers.** Ramps at the front of both sides let the sound out.
- **Ports.** The rear port on each side has a USB slide, below. Open channels leave room for plugs up to about 12 mm wide in the front ports; the USB cradles take the space behind them.

The 13 Pro and the 16 have different undersides and won't match. The CAD is of the standard 13.

## USB slides

| Plugged in | Pulled back |
|---|---|
| ![Slide pushed in](images/usb_in.png) | ![Slide pulled back](images/usb_out.png) |

Each rear USB-C port has a cradle that slides in a track in the tabletop, flush with the surface. Put a fingertip in the hole over the plug and push it toward the laptop to plug in; pull it back 11 mm to unplug. The end of the track stops it, and the laptop then lifts out with 5.4 mm to spare. **[Watch the animation](images/usb_slide.mp4)** (53 s) to see how it works.

![Loading and sliding a cradle, step by step, with the test parts](images/usb_test_steps.png)

- **Finger hole.** 22 × 17 mm and 2.8 mm deep, with upright ends to push against. It is centred over the plug, so a push or pull is in line with it. An earlier version had the hole beside the plug, and a push there twisted the cradle. It can't be deeper: only 0.6 to 0.8 mm of roof is left between it and the plug.

- **The track is part of the tabletop.** The cradle's foot is wider than the opening above it, so the cradle slides but can't lift off. It has about 0.3 mm of play upward.
- **Putting a cradle in or out.** Take the laptop out. The cradle goes in at the end of the track, from the laptop recess. With the laptop in place it can't come back out.
- **One cradle per cable and side.** `usb_cradle_hub` is for the black hub cable, on the right. `usb_cradle_charger` is for the straight end of the grey charging cable, on the left, with a wider exit for its ribbed boot. They are mirror images; to swap sides, change `PLUG_SIDE`.
- **Loading a cable.** Take the laptop and cradle out and thread the plug up through its tunnel. Turn the cradle upside down, press the plug in, and slide the lid in over it from the laptop end until it clicks. Push the grooves on the lid toward the laptop end to open it. Your push goes through the solid top of the cradle, not the lid.
- **What holds the plug.** The pocket behind the plug pushes it in. The cradle's thin front wall, in the gap between the plug's body and the laptop, pulls it out. The front is one straight face, like the laptop's side. The gap was measured with the gap gauge below: 1.2 mm for the hub plug and 1.0 mm for the charger. The walls are 0.2 mm thinner.
- **Grip.** The hub's plug was snug in a test print. The charger's moved back and forth, because only its soft boot stopped it. Ribs on its metal body alone (tests A to C, of which B was best) didn't fix that, as metal can't give. Now the press fit is on the boot: the opening at the back is narrower than the boot by 0.3, 0.6 or 0.9 mm each side (`USB_GRIPS` d, e, f), and steps in right behind the metal body, which gives a push something solid to act on. D to F keep B's ribs; g is e without them. `USB_GRIP` sets the one for the cart (e for now).
- **Cable routes.** Nothing shows on the tabletop. Each cable runs through a tunnel inside it, from the back of the cradle's pocket down to an opening in the underside. The tunnel is one smooth bend: its floor is a 23 mm radius that starts level with the track, its corners are rounded and both openings flare, so nothing catches. A whole plug can be threaded through: with the cradle out, push the plug up from below and out through the pocket. Behind a pushed-in cradle, 11 mm of cable shows in the pocket.
- **One lid fits both.** Print two of `usb_lid`, with 0.2 mm layers: its thickness and the slots are whole layers, and one layer more was loose in the first test print.
- **Test prints.** The current one is in [`3d_prints/usb-cradle-test`](../../3d_prints/usb-cradle-test/print.toml), where 3D Studio (`3dstudio.lan`) picks it up.
- **Lining up.** If a plug is slightly off, set its `PLUG_TUNE` (toward the back, up) and reprint only that cradle, about 40 min.
- **Try it gently first.** Watch the plug meet the port before pushing. Forcing a misaligned plug can damage it.
- Test prints showed that both cables go through the tunnel and that the hub's plug is held snugly. This cradle, with the plug loaded from below, the finger hole over it and the charger's grip, is untested. A USB-C plug takes [5 to 20 N to push in and 8 to 20 N to pull out](https://mouser.com/pdfdocs/MolexUSBType-C.pdf).

## Speakers

![The speakers on their ribs, cut away](images/speakers.png)

A pair of M-Audio Studiophile AV40s sits side by side in the bay under the shelf, facing out of the back and tilted 30° up. The tweeters have a clear path from level up to 45°.

- Three ribs are pegged to the base. The speakers slide in through the back opening, lie on the slope and lean against the stops. Gravity holds them; nothing clamps them.
- Their bottom front edges end level with the back wall, so nothing sticks out.
- The backs stay open between the ribs for the bass port and cables. Run the cables down through the gap behind the shelf.
- The power strip hangs above the opening, higher than on the plywood cart.
- The speakers share a frame with the boom arm, so they can shake the mic. Use headphones while recording with it.

## Cost in time and plastic

Sliced in Bambu Studio for the H2D: 0.20 mm layers, no supports, with the walls and infill listed under Print.

| | |
|---|---|
| Filament | about 6.9 kg PETG. The walls are 1.7 kg of it |
| Print time, Generic PETG profile | about 235 h |
| Print time, Bambu PETG HF profile | about 207 h |
| Longest single print | `top_rear_left`, about 23 h with Generic PETG |

## Colours

Planned around SUNLU's PETG refill 4-pack (beige, coffee brown, olive green and oak, 1 kg each) plus part rolls of black and bone white. **One pack is not enough:** brown, oak, green and beige each need two rolls, so buy two packs.

| Filament | Parts | Needs | Rolls |
|---|---|---|---|
| Coffee brown | base | 1.92 kg | 2, with little to spare |
| Oak | front top tiles, shelf, speaker ribs | 1.50 kg | 2 |
| Olive green | walls | 1.70 kg | 2 |
| Beige | rear top tiles | 1.21 kg | 2 |
| Bone white | keys, pegs, USB cradles and lids | 0.31 kg | part roll |
| Black | 4i4 rails, headphone hook, strip brackets | 0.26 kg | part roll |

- The base prints at 8% infill so that it fits two brown rolls: two tiles, about 960 g, per roll. Don't use brown for test prints.
- The top is two colours because all four tiles together need 2.1 kg.
- The bone white roll is PETG and, judged from a photo, more than half full, so it has plenty. Check that the black label says PETG too.
- Don't use PLA for any part of the finished cart: it creeps under constant load. It's fine for trial prints of the USB cradle and lid.
- The render colours are sampled from the shop photos. Bone white is from a photo of the actual spool, corrected for its warm light. Black is a guess.

## Buy

| Qty | Item | Notes |
|---|---|---|
| 4 | Locking swivel casters with an **11 × 22 mm (7/16 × 7/8 in) grip-ring stem** | The push-in office-chair type. Plate casters need bolts, so they don't fit this version. Look for 75 mm (3 in) wheels, brakes on all four, and a rating of 20 kg or more each. **Buy them before printing the walls:** the wall height depends on the caster height |
| 2 packs | PETG, 4 × 1 kg each | See [Colours](#colours). Not PLA: it creeps under constant load |

## Measure these first

Constants are at the top of [`src/printed_cart.py`](src/printed_cart.py). The gear's own measurements still live in [`../src/recording_cart.py`](../src/recording_cart.py); that README lists which ones are estimates (4i4 foot height, cable diameters, boom clamp).

| Measure | Constant | Default |
|---|---|---|
| Caster height, floor to the shoulder under the stem | `CASTER_H` | 100 mm |
| Ballast blocks, at their largest | `BLOCK`, `BLOCK_CLR` | 158.75 × 50.8 × 38.1 mm, plus 1.5 mm of room all round |
| Speaker cabinet, without its feet | `SPK_W`, `SPK_H`, `SPK_D` | 155.6 × 222.3 × 184.2 mm, measured (6⅛ × 8¾ × 7¼ in) |
| Speaker tilt, a matter of taste | `SPK_TILT` | 30° |
| USB-C plug bodies: width and thickness with calipers or the plug gauge below | `PLUGS` | hub (Sabrent) 19.76 × 12.37 × 6.43 mm, charger (Ainope) 18.62 × 10.59 × 6.81 mm, both measured |
| Caster stem | `STEM_D`, `STEM_L` | 11, 22 mm |
| Power strip end tabs, and which face they're flush with | `strip_bracket()` | flush with the back |

![Plug gauge](images/plug_gauge.png)

**Plug gauge.** Print `plug_gauge.stl` (PLA is fine). The smallest slot a plug's body slides into is its size: use the W edge for the width and the T edge for the thickness. A cradle has to match within about 0.25 mm for the plug to line up with the port.

![Gap gauge](images/gap_gauge.png)

**Gap gauge.** Finds how thick a lip fits between each plug and the laptop, for the front of the cradles. Print `gap_gauge.stl` with **0.2 mm layers**, since the layers set the thickness. Let the laptop's edge overhang the table, hook a fork onto the plug's metal tip from below and plug it in. The size to use is the thickest one with which the plug still goes all the way in and connects.

The walls absorb a different caster height, so the top stays at 700 mm. With casters shorter than 60 mm, check that the wall tiles still fit the printer.

## Print

1. **`fit_test.stl`, one `key.stl` and one `peg.stl`** (about 1 h), with the same settings as the real parts. The key should wedge firmly with its face within about 1 mm of flush. If it stands proud, raise `KEY_CLR`; if it bottoms out loose, lower it. A change of 0.05 mm moves it about 0.6 mm. The caster stem should push in by hand and hold. If not, change `STEM_CLR`.
2. Regenerate if you changed anything, then print the rest. The STLs are already in print orientation and need no supports.

| Part | Qty | Settings |
|---|---|---|
| `base_*` | 4 | 3 walls, 8% gyroid, deck down |
| `shelf_*` | 4 | 3 walls, 12% gyroid, deck down |
| `top_*` | 4 | 3 walls, 12% gyroid, **deck up**: the deck bridges 38 mm between ribs |
| `top_rear_left` | (one of the above) | **30% infill**: the boom clamp squeezes it. A thin comb is printed in with it to hold up the clamp pad; pull it out from below afterwards |
| `wall_lower_*`, `wall_upper_*` | 4 each | **2 walls**, 12% gyroid, upright, brim |
| `wall_upper_back` | 1 | same as the other walls, diagonal on the bed |
| `speaker_rib_*` | 3 | 3 walls, 12% gyroid, on their sides |
| `fit_test` | 1 | 2 walls, 12% gyroid, like the wall tiles |
| `key` | 61 | 4 walls, 40% infill |
| `peg` | 49 | 4 walls |
| `interface_rail_*`, `headphone_hook`, `strip_bracket_*` | 1 each | 4 walls, 30% infill |
| `usb_cradle_*` | 1 each | 4 walls, 40% infill |
| `usb_lid` | 2 | 0.2 mm layers, 4 walls, 40% infill |
| `plug_gauge` | 1 | any |
| `gap_gauge` | 1 | 3 walls, 0.2 mm layers |
| `usb_test_table` | 1 | 3 walls, 15% infill. The right-hand track in a small block, 13 mm high like the laptop's recess is deep. It stands on the same flat surface as the laptop: push its two feelers against the laptop's right side and line it up with the rear port by eye |
| `usb_test_cradle_d`, `_e`, `_f`, `_g` | 1 each | The charger's cradle made for the test table's side, gripping the boot harder from d to f; g is e with the metal body left free. They need a `usb_lid`, which can be moved from one to the next |

## Build order

1. Join the base tiles upside down with 8 keys. Push the casters in and turn it over.
2. Stand the lower walls on their pegs in the base, joining them to each other with the sideways pegs as you go. Key them to the base.
3. Press the three speaker ribs onto their 6 pegs in the base. Add the upper walls the same way as the lower ones, with the back panel going on after the first rear corner and before the second: pegs hold it at both ends.
4. Join the shelf tiles upside down with 4 keys. Lower the shelf from above onto the ledges, over its 4 pegs. It can't go in once the top is on.
5. Join the top tiles upside down with 9 keys. Slide the 4i4 rails in from the front and lock each with 2 pegs from below. Lower the top on and key it to the walls.
6. Slide a bracket onto each end of the power strip, then hook both into the back together. The brackets won't go on once they're hanging.
7. Drop the aluminium blocks into the wells.
8. Slide the speakers in from the back, one at a time.
9. Hang the headphone hook, and slide in the 4i4.
10. With the laptop out, thread each USB cable up through its tunnel and load it in its cradle. Set the cradle in the recess at the end of its track and slide it outward until it stops, drawing the slack down from below.

## Limits

- **It's much lighter than the plywood cart**, so a boom arm tips it more easily. Load the ballast, and keep the arm over the cart when you roll it.
- **The lattice is for holding shape, not for hanging things.** Hang loads only from the solid patches.
- **Push it, don't lift it by the top.** The keys hold the tiers together, but the casters are only held by their grip rings and can drop out.
- **The shelf is only for cables and a hub.** Don't store heavy gear on it.
- **Don't sit or stand on it.** It's meant for a laptop and leaning elbows.

## Regenerating

```bash
pip install manifold3d trimesh numpy matplotlib pyrender
cd recording_cart/printed/src
python3 printed_cart.py     # STLs
python3 check_cart.py       # overlaps, bed fit, pockets, pegs
python3 render_printed.py   # images and images/cart.glb
python3 animate_usb.py      # images/usb_slide.mp4 (needs ffmpeg and pillow)
python3 animate_usb.py steps   # images/usb_test_steps.png
```
