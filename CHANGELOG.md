# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Trapping for color separation (`--trap-width UNITS` / `trap_width=`, GUI
  Color tab): each ink spreads under its neighbours on the plates printed
  after it, clipped to their footprint, so slight misregistration shows no
  bare paper. `--trap-order luminance|plate` picks which ink prints on top
  (default: darker over lighter), and plates are numbered in that order. Color
  mode only; other modes reject it.
- CSS `<style>` rules with tag, class and id selectors, as Illustrator writes
  them. They used to be ignored, which put every shape on one color plate.
- Gradients, opacity, clipping paths, nested `<svg>`, and `<use>` of groups and
  symbols are read and exported.
- `stacking_order` algorithm: whole shapes in the artwork's order, on more
  layers. Overlaid mode only.
- `--overprint` and `--keep-whole-shapes`, with matching GUI options, bring back
  the previous color and overlaid results.
- Screenshots, an example file and a rewritten manual.

### Changed
- The stacked layers look like the artwork. Overlaid mode trims the hidden parts
  that fewer layers would bring to the top, and color plates hold only what is
  visible.
- Shapes are read as an SVG renderer paints them: a missing `fill` is black,
  `currentColor` resolves, shapes with only a stroke become the outline of that
  stroke, `<line>` is read, and hidden or unpainted shapes are skipped.
- Overlaid layers are numbered in paint order, so the background is exported
  underneath the artwork instead of on top of it.
- Results and save buttons sit under the preview, and `Process` stays visible
  in short windows.
- `minimum_layers` no longer runs on a slow graph view or proves the same lower
  bound twice. The time estimate is recalibrated.
- The `gui` extra needs cairosvg 2.7.0 or later.

### Fixed
- Minified numbers (`translate(10-5)`) no longer fail the whole file.
- `evenodd` holes survive export when the original path data is kept.
- A `viewBox` that does not start at 0,0 no longer shifts the artwork.
- Percentage sizes resolve against the canvas.
- `<use>` keeps its place in the paint order.
- A shape with infinite coordinates is skipped instead of failing the file.
- `Save Layers As...` writes the file name you chose.
- `run_gui.sh` finds a Python that has the dependencies installed.

## [0.6.0] - 2026-07-17

### Added
- Merge touching same-color fragments (`--merge-fragments` /
  `merge_fragments=True`, GUI checkbox): within each layer, shapes that share
  a fill color are unioned into one consolidated path, removing hairline seams
  between adjacent same-color tiles and yielding one path per ink per layer —
  ideal for cut/print plates. Shapes of different colors on a layer stay
  separate. The summary reports the before/after shape count.
- CLI `--single-clipped-layer`: writes the one-flat-layer clipped export
  (`name_clipped.svg`) from the command line — previously GUI-only. Pairs with
  `--clip` for a non-overlapping single-layer file.

## [0.5.0] - 2026-07-17

### Added
- Color-based separation (`--mode color`): groups shapes into one plate per
  ink color — the screen-print / vinyl / risograph production model.
  - `--color-tolerance DIST` merges near-identical inks onto one plate to
    minimize plate count (RGB distance; 0 = exact).
  - `--unify-plate-colors` repaints each shape with its plate's representative
    ink for true single-ink plates.
  - Shapes with no resolvable fill are collected onto one plate.
- `diastasis/color_utils.py`: robust SVG color parsing (hex #rgb/#rrggbb,
  rgb()/rgba(), full CSS named-color set).
- GUI "Color Separation" tab (merge tolerance + unify controls) and a
  flat-mode sliver-drop field.

### Changed
- GUI tab builders extracted to `gui_tabs.py`; mode<->tab mapping via lookup
  tables.

## [0.4.0] - 2026-07-17

### Added
- GUI preview toggle (Original/Separated): the separated result renders in
  the preview canvas as soon as processing completes.
- Flat-mode sliver cleanup (`--drop-slivers RATIO` / `min_fragment_ratio`):
  drops sub-visible fragments left over from flattening, reported in the
  summary.
- `build_layered_svg_string` public API for in-memory layered documents.
- Pixel-level fidelity regression test (clipped export vs input render).

### Changed
- Layer colors beyond the base palette are deterministic (golden-angle hue
  walk) instead of random: re-runs produce identical output files.
- GUI option-gathering consolidated; interactive and batch runs are
  guaranteed to use identical pipeline options.

## [0.3.0] - 2026-07-17

### Added
- New default coloring algorithm `minimum_layers`: runs a portfolio of greedy
  strategies (with Kempe-chain interchange), iterated-greedy refinement, and an
  exact branch-and-bound pass on small graphs. Stops early when the proven
  lower bound is reached, so results are frequently provably optimal.
- Proven lower bound ("minimum proven required layers") now reported for both
  modes, with a "Layer count is provably optimal" note when it is met.
- SVG `transform` support (matrix, translate, scale, rotate, skewX, skewY),
  including inherited group transforms.
- Compound `<path>` support: multiple subpaths are combined according to the
  element's `fill-rule` (winding-aware `nonzero` by default, `evenodd` when
  specified), so holes and disjoint contours produce correct geometry.
- Curved path segments (Bezier/arc) are now sampled instead of collapsed to
  their endpoints, giving accurate overlap detection for curved artwork.
- Headless CLI (`cli.py`): single-file and batch processing, complexity
  estimates, and all pipeline options without the GUI.
- Per-layer file export (`save_layers_to_separate_files`): one registered
  SVG per layer with shared canvas and crop marks.
- High-fidelity export module (`svg_export.py`): untransformed basic shapes
  re-emit their original native markup instead of polygonized paths.
- `polyline` support, `defs`/`symbol`/`clipPath`/`mask` content excluded
  from direct rendering, and `use` references resolved with correct
  transform composition.
- Canvas size now follows the `viewBox` coordinate system, fixing wrong
  output scale for files sized in physical units (e.g. mm).
- Vectorized overlap/contact detection (shapely 2 bulk STRtree): contacts
  about 10x faster, overlaps about 2.5x faster at 3000 shapes.
- Rounded rectangles (`rx`/`ry`) analyzed as true rounded geometry with
  SVG defaulting/clamping rules, and re-emitted natively on export.
- SVG paint inheritance: `fill`/`stroke`/`stroke-width` resolve from
  ancestor groups, so preserved-color exports match the rendered artwork.
- Stroke-aware footprints (`--include-strokes` / `include_strokes=True`):
  each shape's geometry grows by half its effective stroke width so
  near-touching stroked shapes conflict correctly.
- GUI: "Save Layers As Separate Files..." button and a dedicated
  "Preserve Original Colors On Export" checkbox.
- Python packaging (`pyproject.toml`): `pip install -e .` provides the
  `diastasis` console command; code now lives in the `diastasis` package
  (with `gui.py`/`cli.py` launchers kept at the repo root).
- GitHub Actions workflow running lint and the test suite.

### Changed
- Layer lower bound now uses exact max-clique branch and bound instead of the
  slow Ramsey approximation (about 1000x faster on typical conflict graphs,
  and tighter).
- Flat flattening and visibility clipping subtract only spatially local
  geometry instead of one giant accumulated union (about 40x faster at
  1000+ shapes, identical output).
- Generated paths now carry `fill-rule="evenodd"` so holes render correctly.
- Removed empty placeholder modules `utils.py` and `performance_optimizer.py`.

### Fixed
- GUI exports no longer tie "preserve original colors" to the visibility
  clipping checkbox (long-standing wiring bug).
- GUI complexity-estimate errors no longer raise NameError in the
  deferred UI callback.
- Recalibrated complexity estimator (vectorized candidate counting, ETA
  model retuned to the optimized engine).
- Overlaid mode no longer wastes an extra layer when the largest (background)
  shape already occupies a layer of its own.
- `optimize_coloring` previously could only remove single-shape layers; it now
  performs a real iterated-greedy reduction that never increases layer count.
- Paths with transforms no longer export stale untransformed path data.

## [0.2.0] - 2026-02-20

### Added
- Dual processing modes in GUI: `Overlaid Complexity` and `Flat Complexity`.
- Flat-mode controls:
  - Touch policy (`No edge/corner touching`, `Allow corner touching`)
  - Overlap priority (`Source order`, `Largest first`, `Smallest first`)
- Optional clipping to visible boundaries (`Clip Shapes To Visible Boundaries`).
- Single-layer clipped export (`Save Clipped 1-Layer As...`).
- Preservation of original fill colors for clipped outputs.
- Performance mode toggle for weaker systems / very large files.
- Quality presets (`Accurate`, `Balanced`, `Fast`).
- Complexity estimation with shape count, candidate pairs, density, and ETA.
- Batch folder processing for SVG files using current settings.
- Export profiles (`Illustrator-safe`, `Print`, `Web`).
- Layer analytics in processing summary:
  - overlap/conflict metrics
  - tiny fragment count
  - per-layer area share
- `CHANGELOG.md` added.

### Changed
- Refactored GUI to share one input/preview workflow across both tabs.
- Improved dark-mode preview behavior (canvas now updates correctly on macOS).
- Increased left-panel width and improved multiline complexity report readability.
- Improved geometry handling for large files and robust shape sanitization paths.

### Fixed
- Multiple flat/overlaid processing regressions around shape separation and layer assignment.
- `force_k` stability and error handling paths.
- `NameError` in threaded GUI error callback.
- Topology exception handling in clipping/difference operations via safer geometry ops.
- MultiPolygon/GeometryCollection export path handling.

### Tests
- Expanded tests for:
  - geometry overlap/contact detection
  - flat behavior and policy handling
  - complexity estimation
  - export profile behavior
  - performance mode summaries
