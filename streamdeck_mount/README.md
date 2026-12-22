# Stream Deck + kick-drum saddle

A TPU tray that sits on top of a bass drum and holds the Stream Deck +, so you can reach the deck from the drum throne while recording drums.

![The saddle on a 24" kick, holding a stand-in for the Stream Deck +](images/on_the_drum.png)

| | |
|---|---|
| ![The saddle](images/saddle.png) | ![End view: the underside matches the shell](images/saddle_end_view.png) |

**Status:** a fit test confirmed that the arc matches the 23.75" shell and the pocket fits the Stream Deck +. The full tray isn't printed yet.

## How it works

- **The underside matches the shell.** It's a concave cylinder with the drum's radius, so the tray sits flush instead of rocking on a single line the way the deck's flat base does now. It's sized for a shell measured at 23.75" across (a 24" kick). TPU flexes enough that small errors in the measurement don't matter.
- **The deck's stand base drops into a pocket.** The pocket is 141 × 141 mm for the 140 × 140 mm base. The left and right walls are vertical and 8 mm tall. The front and back walls (toward the heads) are 6 mm, 45° ramps. To slide out the front or back, the deck has to climb a ramp, so it settles back into the middle when the kick vibrates. Lift it straight up to take it off.
- **Nothing is attached to the drum.** No clamps or screws, and nothing touches the lugs or the finish except soft TPU. The tray is 148 × 157 mm, small enough to fit between the two rows of lugs.

## Printing

| Setting | Value |
|---|---|
| Filament | TPU 95A (soft enough to grip the shell, stiff enough to hold its shape) |
| Orientation | **On end**, as `stl/kick_saddle.stl` is already posed: the 157 mm side is vertical. All surfaces are then vertical or 45°, so it needs **no supports**. Printed flat, the curved underside would need supports, and TPU supports are hard to remove |
| Brim | 5–8 mm. The part stands 157 mm tall on a narrow end, so the brim keeps it from tipping |
| Walls / infill | 3 walls, 15–20 % gyroid |
| Speed | TPU speed (slow). Roughly 80–100 g |

### Fit test first

`stl/kick_saddle_fit_test.stl` is the first 22 mm of the same print, for a few grams of TPU. Use it to check two things before printing the whole tray:

1. Set it on the drum. It should sit flush across the shell's curve without rocking.
2. Set the deck's stand base in it between the side walls. It should go in snugly, without forcing.

If either is off, change the numbers at the top of `src/kick_saddle.py` and regenerate: `SHELL_DIAMETER_IN` for the curve, `BASE_W` / `CLEAR` for the pocket.

## Two-material version (Bambu H2D)

A rigid PETG tray with TPU only where it touches the drum. It uses far less TPU (about 23 cm³ instead of 158), and it's stiffer.

| | |
|---|---|
| ![Two-material saddle from above](images/2mat_top.png) | ![From below: the TPU grip pads](images/2mat_below.png) |

- **Grip pads.** 2 mm of TPU under the front and back 30 mm of the tray: these are the only parts that touch the shell. They grip the finish and soak up the kick's vibration. The PETG between them is held 2 mm off the shell.
- **Plain PETG pocket.** The stand base sits in the same 141 mm pocket as the all-TPU saddle, now in rigid PETG. The deck's own rubber underside keeps it from sliding.
- **Locked in, not glued.** TPU's bond to PETG hasn't been tested yet, and a bond between two materials is a weak point in any case. So each pad is also held mechanically: 18 dovetail keys of TPU run up from the pads into the PETG. Each one is wider inside the PETG than where it leaves the pad, so a pad can't be pulled off even with no bond at all. The keys stop 2 mm short of the band's ends, so a pad can't slide out lengthwise either. To make room for them, the PETG floor is 4 mm thick at the crown (the all-TPU saddle's is 3).
- **Fewer nozzle switches.** It prints on end like the one-piece saddle, with no supports. The H2D only switches nozzles while it prints the two pad bands; the middle 97 mm is PETG alone.

![Cross-section through a pad band, showing the dovetail keys](images/2mat_keys_section.png)

**Status:** the all-TPU fit test confirmed that the arc matches the shell and the pocket fits the Stream Deck (and it released easily from the textured plate). The two-material version isn't printed yet. Print `3mf/kick_saddle_2mat_fit_test.3mf` first: it's the first 22 mm, all pad band. Pull hard on the pad. With the keys, it should tear before it lets go of the PETG.

### Printing on the H2D

- **Open `3mf/kick_saddle_2mat.3mf`** (or the fit test). It's one object with two parts: **PETG core** on filament 1 and **TPU grip** on filament 2. Set filament 1 to your PETG and filament 2 to Generic TPU.
- **TPU must go on the right nozzle**: the H2D won't print TPU from the left. Feed it into the **top** inlet at the back (Right Extruder) and set the right nozzle to **Ext** on the printer's screen. The PETG goes to the **left** nozzle, through the **bottom** inlet. In the send dialog, map filament 2 to the right nozzle's TPU and filament 1 to the left nozzle's PETG.
- **Bond:** the dovetail keys hold the TPU on their own. If your Bambu Studio has a multi-material interlocking option (it sometimes appears as "interlocking beam"), it can't hurt to turn it on as well.
- **Brim:** 5–8 mm, as with the one-piece saddle. The part stands 157 mm tall on its end.
- **Supports:** none.

The STLs are also in `stl/` (`kick_saddle_2mat_petg.stl` + `kick_saddle_2mat_tpu.stl`, already lined up), if you'd rather build the object yourself.

## Files

| Path | What it is |
|---|---|
| `stl/kick_saddle.stl` | The saddle, posed for printing (on end) |
| `stl/kick_saddle_fit_test.stl` | First 22 mm of it, to check the fit |
| `3mf/kick_saddle_2mat.3mf` | Two-material version (PETG + TPU), ready to open in Bambu Studio |
| `3mf/kick_saddle_2mat_fit_test.3mf` | Its first 22 mm |
| `stl/kick_saddle_2mat_*.stl` | The two-material version's parts, one STL per material |
| `src/kick_saddle_2mat.py` | Two-material generator: `python3 kick_saddle_2mat.py` writes its STLs and 3MFs |
| `src/kick_saddle.py` | Generator. `pip install manifold3d trimesh numpy`, then `python3 kick_saddle.py` writes the STLs |
| `images/` | Renders |

## License

MIT, like the rest of Takeloom. See [LICENSE](../LICENSE).
