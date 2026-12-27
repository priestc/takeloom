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
- **Hang-on parts.** The headphone hook and power strip brackets hook through windows in the walls. The 4i4 rails slide into dovetails in the top.

![Underside of the top](images/top_underside.png)

## Ballast

![The base with three blocks in it](images/ballast.png)

The base floor has eight wells for home-cast aluminium blocks, 1.5 × 2 × 6.25 in (38.1 × 50.8 × 158.75 mm). A block drops in from above, sits flush with the floor and stays put by gravity. Lift it out by the finger notch.

Put the first three at the **front**: two on the right, one on the left. The speakers sit at the back and cover most of the rear wells, so those are only reachable with the speakers out.

Calculated with the laptop, gear and speakers on board, but without the boom arm:

| Blocks | Total weight | Centre of gravity | To tip it left | To tip it backward |
|---|---|---|---|---|
| 0 | 17.4 kg | 400 mm up | 3.5 kg at 1 m | 2.7 kg at 1 m |
| 3 | 19.9 kg | 365 mm up | 4.1 kg at 1 m | 3.4 kg at 1 m |
| 8 | 24.0 kg | 322 mm up | 4.8 kg at 1 m | 4.0 kg at 1 m |

This assumes solid aluminium at 0.83 kg a block. Weigh yours: castings with bubbles in them are lighter. The speakers are counted as 6.34 kg for the pair; sources disagree on whether that is the pair or each one, and heavier speakers only make it steadier. "At 1 m" is measured out from the casters on that side.

## Laptop recess

![The top with its laptop recess](images/laptop_bay.png)

The top is shaped for a **Framework Laptop 13**, using the numbers in [Framework's own CAD](https://github.com/FrameworkComputer/Framework-Laptop-13) (CC BY 4.0). The laptop's feet stand 8 mm below the surface, with 1 mm of room around the edge.

- **Fan intake.** A 173 × 33 mm opening goes right through the top under the intake grille, so the fan draws cool air from the bay below.
- **Exhaust.** The hot air leaves through the hinge gap. A 15 mm deep trough behind it ramps the air up and back. It has a solid floor on purpose: a hole there would feed hot air back to the intake.
- **Laptop speakers.** Ramps at the front of both sides let the sound out.
- **Ports.** Channels on both sides leave room for plugs. The cable dock's slots are 40.6 mm apart, to line up with both right-hand ports.

The 13 Pro and the 16 have different undersides and won't match. The CAD is of the standard 13.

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
| Filament | about 6.8 kg PETG. The walls are 1.7 kg of it |
| Print time, Generic PETG profile | about 229 h |
| Print time, Bambu PETG HF profile | about 201 h |
| Longest single prints | the front top tiles and `top_rear_left`, about 17 h each with Generic PETG |

## Colours

Planned around SUNLU's PETG refill 4-pack (beige, coffee brown, olive green and oak, 1 kg each) plus part rolls of black and bone white. **One pack is not enough:** three of the colours need two rolls.

| Filament | Parts | Needs | Rolls |
|---|---|---|---|
| Coffee brown | base | 1.92 kg | 2, with little to spare |
| Oak | front top tiles, shelf, speaker ribs | 1.74 kg | 2 |
| Olive green | walls | 1.70 kg | 2 |
| Beige | rear top tiles | 0.92 kg | 1 |
| Bone white | keys and pegs | 0.29 kg | part roll |
| Black | 4i4 rails, headphone hook, strip brackets, cable dock | 0.26 kg | part roll |

- The base prints at 8% infill so that it fits two brown rolls: two tiles, about 960 g, per roll. Don't use brown for test prints.
- The top is two colours because all four tiles together need 2.1 kg.
- Check that the part rolls are PETG too. The keys are under constant load, so PLA would creep. If either roll is short, use green or beige.
- The render colours are sampled from the shop photos. Black and bone white are guesses.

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
| Caster stem | `STEM_D`, `STEM_L` | 11, 22 mm |
| Power strip end tabs, and which face they're flush with | `strip_bracket()` | flush with the back |

The walls absorb a different caster height, so the top stays at 700 mm. With casters shorter than 60 mm, check that the wall tiles still fit the printer.

## Print

1. **`fit_test.stl`, one `key.stl` and one `peg.stl`** (about 1 h), with the same settings as the real parts. The key should wedge firmly with its face within about 1 mm of flush. If it stands proud, raise `KEY_CLR`; if it bottoms out loose, lower it. A change of 0.05 mm moves it about 0.6 mm. The caster stem should push in by hand and hold. If not, change `STEM_CLR`.
2. Regenerate if you changed anything, then print the rest. The STLs are already in print orientation and need no supports.

| Part | Qty | Settings |
|---|---|---|
| `base_*` | 4 | 3 walls, 8% gyroid, deck down |
| `shelf_*` | 4 | 3 walls, 12% gyroid, deck down |
| `top_front_*` | 2 | 3 walls, 12% gyroid, **deck up**: the deck bridges 38 mm between ribs |
| `top_rear_*` | 2 | 3 walls, 12% gyroid, deck down |
| `top_rear_left` | (one of the above) | **30% infill**: the boom clamp squeezes it |
| `wall_lower_*`, `wall_upper_*` | 4 each | **2 walls**, 12% gyroid, upright, brim |
| `wall_upper_back` | 1 | same as the other walls, diagonal on the bed |
| `speaker_rib_*` | 3 | 3 walls, 12% gyroid, on their sides |
| `fit_test` | 1 | 2 walls, 12% gyroid, like the wall tiles |
| `key` | 61 | 4 walls, 40% infill |
| `peg` | 51 | 4 walls |
| `interface_rail_*`, `headphone_hook`, `strip_bracket_*`, `cable_dock` | 1 each | 4 walls, 30% infill |

## Build order

1. Join the base tiles upside down with 8 keys. Push the casters in and turn it over.
2. Stand the lower walls on their pegs in the base, joining them to each other with the sideways pegs as you go. Key them to the base.
3. Press the three speaker ribs onto their 6 pegs in the base. Add the upper walls the same way as the lower ones, with the back panel going on after the first rear corner and before the second: pegs hold it at both ends.
4. Join the shelf tiles upside down with 4 keys. Lower the shelf from above onto the ledges, over its 4 pegs. It can't go in once the top is on.
5. Join the top tiles upside down with 9 keys. Slide the 4i4 rails in from the front and lock each with 2 pegs from below. Lower the top on and key it to the walls.
6. Slide a bracket onto each end of the power strip, then hook both into the back together. The brackets won't go on once they're hanging.
7. Drop the aluminium blocks into the wells.
8. Slide the speakers in from the back, one at a time.
9. Hang the headphone hook, press the cable dock onto its 2 pegs, and slide in the 4i4.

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
```
