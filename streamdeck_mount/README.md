# Stream Deck + kick-drum saddle

A TPU tray that sits on top of a bass drum and holds the Stream Deck +, so you can reach the deck from the drum throne while recording drums.

![The saddle on a 24" kick, holding a stand-in for the Stream Deck +](images/on_the_drum.png)

| | |
|---|---|
| ![The saddle](images/saddle.png) | ![End view: the underside matches the shell](images/saddle_end_view.png) |

**Status:** designed, not yet printed. Print the fit test first (see below).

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

## Files

| Path | What it is |
|---|---|
| `stl/kick_saddle.stl` | The saddle, posed for printing (on end) |
| `stl/kick_saddle_fit_test.stl` | First 22 mm of it, to check the fit |
| `src/kick_saddle.py` | Generator. `pip install manifold3d trimesh numpy`, then `python3 kick_saddle.py` writes the STLs |
| `images/` | Renders |

## License

MIT, like the rest of Takeloom. See [LICENSE](../LICENSE).
