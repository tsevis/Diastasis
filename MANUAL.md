# Diastasis Manual

Diastasis takes one SVG and splits it into layers you can print, cut or stack.

1. [Quick start](#quick-start)
2. [Which mode to use](#which-mode-to-use)
3. [The window](#the-window)
4. [Overlaid Complexity](#overlaid-complexity)
5. [Flat Complexity](#flat-complexity)
6. [Color Separation](#color-separation)
7. [Options for every mode](#options-for-every-mode)
8. [Saving](#saving)
9. [Reading the results](#reading-the-results)
10. [Command line](#command-line)
11. [Algorithms](#algorithms)
12. [SVG support](#svg-support)
13. [Troubleshooting](#troubleshooting)

## Quick start

```bash
pip install -e ".[gui]"
python gui.py
```

1. Click `Select SVG`. To follow along, use `docs/examples/sunrise.svg`.
2. Pick a mode tab.
3. Click `Process`. The preview switches to `Separated`.
4. Read the `Results` box, then save with one of the three buttons under it.

## Which mode to use

| You want | Mode |
|---|---|
| One plate per ink: screen print, vinyl, risograph | `Color Separation` |
| Pieces that never overlap: cutting, inlay, mosaic | `Flat Complexity` |
| Shapes as whole as possible, on as few layers as possible | `Overlaid Complexity` |

**Stacking order.** A layer holds shapes from different depths of the artwork,
so a part that was covered could end up on top once the layers are put together.
Every mode prevents that by default: `Flat` and `Color Separation` cut hidden
parts away, and `Overlaid` trims only the parts that would surface.

## The window

- **Quality Preset**
  - `Accurate` and `Balanced`: `minimum_layers`, full geometry.
  - `Fast`: `largest_first` with Performance Mode on.
- **Export Profile**: see [Saving](#saving).
- **Estimate Complexity**: shape count, candidate pairs, graph density and a
  rough time. It also runs when you select a file.
- **Batch Process Folder**: asks for an input and an output folder, then
  processes every `.svg` with the current settings.
- **Preview**: `Original` or `Separated`. The separated view follows the active
  tab.
- **Dark Mode**: switches the appearance.

## Overlaid Complexity

![Overlaid Complexity](docs/images/overlaid.png)

Shapes that overlap go on different layers; shapes that do not may share one.
The largest shape gets a layer of its own, as it is normally the background.
Layers are numbered in paint order, so earlier artwork is exported underneath.

Shapes stay whole except where fewer layers would bring a covered part to the
top. Only that part is trimmed, and the results say how many shapes it touched.

- **Keep the artwork's look**: on by default. Turn it off to keep every shape
  whole; the stacked layers may then look different from the artwork.
- The `stacking_order` algorithm needs neither: it keeps shapes whole and in
  order, on as many layers as the longest chain of overlaps. Artwork made of
  overlapping tiles can need a great many.

When a part under a translucent shape has to be trimmed, transparency is mixed
into solid colors first, so nothing goes missing beneath it.

## Flat Complexity

![Flat Complexity](docs/images/flat.png)

Every area belongs to exactly one shape, and pieces that touch go on different
layers.

- **Touch Policy**
  - `No edge/corner touching`: any contact separates two pieces.
  - `Allow corner touching`: pieces that meet only at a point may share a layer.
- **Overlap Priority**: who keeps a contested area.
  - `Source order`: the shape on top, as in the artwork.
  - `Largest first` or `Smallest first`: by area.
- **Drop slivers below**: removes fragments smaller than this share of the
  canvas. `0.0001` means 0.01%. `0` keeps everything.

## Color Separation

![Color Separation](docs/images/color.png)

One plate per fill color. The results list each plate's ink and shape count.
A plate holds only what is visible, so inks do not print on top of each other.

- **Merge tolerance**: colors within this RGB distance of a plate's first color
  join it. `0` is an exact match. Raise it to merge near-identical inks.
- **Unify plate colors**: repaints each shape with its plate's average ink, for
  true single-ink plates.
- **Overprint**: prints whole shapes, also where other inks cover them.
- **Trap width**: see below.

Translucent shapes are split where they cross others, and each part goes to the
plate of its mixed color. Gradients are collected on one plate.

### Trapping

Where two inks only touch, a press that is slightly off leaves a gap of bare
paper. Trap width spreads each ink that distance under its neighbours on the
plates printed after it. The upper ink keeps its edge, so the visible outline
does not move.

- The width is in SVG user units, the same as the artwork's coordinates.
- The spread never reaches bare paper or changes a plate's outer silhouette.
- `Darker over lighter` prints the lightest ink first, and numbers the plates in
  that order. `Plate order` follows the plate numbers, for a press run in a
  sequence you chose.
- Shapes on the same plate never trap each other, and the plate without a plain
  color is skipped.
- With inks that are not opaque on paper, the trap shows as a slightly darker
  seam.

This is spread only; choking is the same operation seen from the other plate.
It has been checked against synthetic cases, not on a physical press.

## Options for every mode

- **Clip Shapes To Visible Boundaries**: cuts away what other shapes cover
  before separating.
- **Preserve Original Colors On Export**: on by default. Turn it off to give
  each layer one distinct color and check the separation by eye.
- **Stroke-Aware Footprints**: grows filled shapes by half their stroke width.
  Without it, the stroke of a filled shape is not part of the result.
- **Merge Touching Same-Color Fragments**: joins same-color shapes on a layer
  into one path, which removes the hairline seams between neighbouring tiles.
- **Performance Mode**: simplifies the geometry of files with 1200 shapes or
  more. Use it when speed matters more than exact detail.

## Saving

- **Save Layers As...**: one SVG with a group per layer.
- **Save Layers As Separate Files...**: one SVG per layer, all on the same
  canvas with the same crop marks, so they stay in register.
- **Save Clipped 1-Layer As...**: every resulting shape on a single layer. Turn
  on `Clip Shapes To Visible Boundaries` first for pieces that do not overlap.

| Export Profile | Path decimals | Crop marks |
|---|---|---|
| `Illustrator-safe` | 3 | Yes |
| `Print` | 4 | Yes |
| `Web` | 2 | No |

Shapes the separation did not alter keep their original path data and curves.
Altered shapes, and shapes that had a transform, are written as polygons.

## Reading the results

- **Layers used**, and the **proven minimum**: when they are equal, the results
  say the count is provably optimal and no separation can use fewer.
- **Overlap pairs** or **conflict edges**: how tangled the artwork is.
- **Tiny fragments**: pieces under 0.02% of the canvas. Many of them suggest
  dropping slivers or merging fragments.
- **Layer area share**: how much of the artwork each layer carries.

## Command line

```bash
diastasis artwork.svg -o output/                      # one file
diastasis --batch folder/ -o output/                  # a whole folder
diastasis artwork.svg --estimate                      # complexity only
diastasis artwork.svg --mode flat --separate-files    # one file per layer
diastasis artwork.svg --mode color --color-tolerance 12 --unify-plate-colors
diastasis artwork.svg --mode color --trap-width 0.5
diastasis artwork.svg --clip --single-clipped-layer   # clipped, on one layer
```

| Option | Values | Meaning |
|---|---|---|
| `-o`, `--output` | folder | Where files go. Default `output` |
| `--mode` | `overlaid`, `flat`, `color` | Default `overlaid` |
| `--algorithm` | see [Algorithms](#algorithms) | Default `minimum_layers` |
| `--keep-whole-shapes` | | Overlaid mode: never trim |
| `--num-layers` | number | Needed by `force_k` |
| `--touch-policy` | `strict`, `corners` | Flat mode |
| `--priority` | `source`, `largest_first`, `smallest_first` | Flat mode |
| `--drop-slivers` | ratio | Flat mode |
| `--color-tolerance` | distance | Color mode |
| `--unify-plate-colors` | | Color mode |
| `--overprint` | | Color mode: print hidden parts too |
| `--trap-width` | units | Color mode only |
| `--trap-order` | `luminance`, `plate` | Color mode |
| `--clip` | | Clip to visible boundaries |
| `--include-strokes` | | Stroke-aware footprints |
| `--merge-fragments` | | One path per ink on each layer |
| `--performance` | | Simplify large files |
| `--separate-files` | | Also write one SVG per layer |
| `--single-clipped-layer` | | Also write `name_clipped.svg` |
| `--profile` | `Illustrator-safe`, `Print`, `Web` | Export profile |
| `--recolor` | | One distinct color per layer |
| `-q`, `--quiet` | | No summary |

One file that fails does not stop a batch. The exit code is `0` when every file
succeeded, `1` when one failed and `2` for wrong options.

## Algorithms

- `minimum_layers` (default) tries several strategies, refines the best and, on
  small graphs, searches exactly.
- `stacking_order` keeps whole shapes in the artwork's order, on more layers.
  `Overlaid` only.
- `largest_first`, `smallest_last`, `DSATUR`, `independent_set`,
  `random_sequential`, `connected_sequential_bfs` and
  `connected_sequential_dfs` are single greedy passes, kept for speed and for
  reproducing older results.
- `force_k` uses the number of layers you give it and accepts conflicts. Use it
  only when production fixes the count.

## SVG support

**Read:** `rect`, `circle`, `ellipse`, `polygon`, `polyline`, `path`, `line`;
`use` of shapes, groups and symbols; nested `svg`; transforms, including on
groups; `viewBox`; percentages; `nonzero` and `evenodd` holes; linear and radial
gradients; opacity; clipping paths; inherited paint; `currentColor`; CSS in
`<style>` with tag, class and id selectors; `display` and `visibility`.

Shapes with only a stroke become the outline of that stroke, in its color.
Dashes are drawn solid.

Two results are close rather than exact:

- Group opacity is applied to each shape in the group, so shapes that overlap
  inside it show through each other.
- When transparency is mixed into solid colors, a translucent shape over a
  gradient, or a translucent gradient over another, mixes approximately.

**Not supported.** Prepare these in your drawing program first:

| In the file | What happens | Before exporting |
|---|---|---|
| Text | Ignored | Convert to outlines |
| Images | Ignored | Trace, or leave out |
| Patterns | Replaced by one solid color, with a warning | Expand |
| Blend modes and filters | Ignored | Flatten transparency |
| Masks | Whole shape is used | Apply with Pathfinder |
| CSS like `.a .b` or `:hover`, and `@media` | Ignored, with a warning | Use presentation attributes |
| Units inside shapes (`10mm`) | Read as plain numbers | Export in pixels |

## Troubleshooting

**`ModuleNotFoundError` when starting.** The Python you ran does not have the
dependencies. Install them into that same Python:

```bash
python -m pip install -e ".[gui]"
```

Or run `./run_gui.sh`, which looks for one that has them. To choose it yourself:
`PYTHON=/path/to/python ./run_gui.sh`.

**`no library called "cairo"`.** Install the native library:
`brew install cairo` on macOS, `apt install libcairo2` on Debian and Ubuntu.

**The separated preview does not match the artwork.** Check that
`Keep the artwork's look` is on, then see [SVG support](#svg-support).

**Processing is slow.** Try the `Fast` preset. If the results report many tiny
fragments, drop slivers.

**Too many color plates.** Raise the merge tolerance a little at a time.
