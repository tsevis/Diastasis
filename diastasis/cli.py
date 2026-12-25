"""
Headless command-line interface for Diastasis.

Examples:
    python cli.py artwork.svg -o output/
    python cli.py artwork.svg -o output/ --mode flat --separate-files
    python cli.py --batch input_folder/ -o output/ --profile Print
"""

import argparse
import os
import sys
from typing import List, Optional

from .graph_solver import GraphSolver
from .main import estimate_processing_complexity, run_diastasis
from .trapping import TRAP_ORDERS
from .svg_export import (
    EXPORT_PROFILES,
    save_layers_to_files,
    save_layers_to_separate_files,
    save_single_layer_file,
)

TOUCH_POLICIES = {"strict": "any_touch", "corners": "edge_or_overlap"}
PRIORITY_ORDERS = ("source", "largest_first", "smallest_first")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="diastasis",
        description="Separate SVG artwork into production-ready layers (fewest layers possible).",
    )
    parser.add_argument("input", nargs="?", help="Input SVG file (omit when using --batch).")
    parser.add_argument("--batch", metavar="FOLDER", help="Process every .svg file in FOLDER.")
    parser.add_argument("-o", "--output", default="output", help="Output directory (default: output).")
    parser.add_argument(
        "--mode",
        choices=("overlaid", "flat", "color"),
        default="overlaid",
        help="overlaid: overlap-aware layering. flat: strict area-exclusive separation. "
        "color: one plate per ink color (screen-print / vinyl style).",
    )
    parser.add_argument(
        "--algorithm",
        choices=GraphSolver.AVAILABLE_ALGORITHMS,
        default="minimum_layers",
        help="How layers are assigned (default: minimum_layers). stacking_order keeps whole shapes in the "
        "artwork's order, on more layers; overlaid mode only.",
    )
    parser.add_argument(
        "--num-layers",
        type=int,
        default=None,
        help="Target layer count, required by the force_k algorithm.",
    )
    parser.add_argument(
        "--touch-policy",
        choices=sorted(TOUCH_POLICIES),
        default="strict",
        help="flat mode: strict = any contact conflicts; corners = corner-only touches may share a layer.",
    )
    parser.add_argument(
        "--priority",
        choices=PRIORITY_ORDERS,
        default="source",
        help="flat mode: which shape keeps contested area (default: source order).",
    )
    parser.add_argument("--clip", action="store_true", help="Clip shapes to visible boundaries first.")
    parser.add_argument(
        "--include-strokes",
        action="store_true",
        help="Treat each shape's painted footprint (fill + stroke width) as its geometry.",
    )
    parser.add_argument("--performance", action="store_true", help="Simplify geometry on very large files.")
    parser.add_argument(
        "--drop-slivers",
        type=float,
        default=0.0,
        metavar="RATIO",
        help="flat mode: drop fragments smaller than RATIO of the canvas area (e.g. 0.0001).",
    )
    parser.add_argument(
        "--color-tolerance",
        type=float,
        default=0.0,
        metavar="DIST",
        help="color mode: merge fills within DIST RGB distance onto one plate (0 = exact).",
    )
    parser.add_argument(
        "--unify-plate-colors",
        action="store_true",
        help="color mode: repaint every shape with its plate's representative ink.",
    )
    parser.add_argument(
        "--keep-whole-shapes",
        action="store_true",
        help="overlaid mode: never trim shapes. The stacked layers may then look different from the artwork.",
    )
    parser.add_argument(
        "--overprint",
        action="store_true",
        help="color mode: print whole shapes, also where other inks cover them "
        "(default: each plate holds only what is visible).",
    )
    parser.add_argument(
        "--trap-width",
        type=float,
        default=0.0,
        metavar="UNITS",
        help="color mode: spread each ink this far (SVG user units) under the inks printed after it, "
        "so slight misregistration shows no bare paper (0 = off).",
    )
    parser.add_argument(
        "--trap-order",
        choices=TRAP_ORDERS,
        default="luminance",
        help="color mode: which ink prints on top. luminance: darker over lighter (default). "
        "plate: later plates over earlier ones.",
    )
    parser.add_argument(
        "--merge-fragments",
        action="store_true",
        help="Union touching same-color shapes within each layer into one path per ink.",
    )
    parser.add_argument(
        "--single-clipped-layer",
        action="store_true",
        help="Also write one flat SVG with every result shape on a single layer "
        "(pairs with --clip for a non-overlapping clipped export).",
    )
    parser.add_argument(
        "--profile",
        choices=sorted(EXPORT_PROFILES),
        default="Illustrator-safe",
        help="Export profile (default: Illustrator-safe).",
    )
    parser.add_argument(
        "--recolor",
        action="store_true",
        help="Fill each layer with a distinct color instead of preserving original fills.",
    )
    parser.add_argument(
        "--separate-files",
        action="store_true",
        help="Also write one registered SVG file per layer.",
    )
    parser.add_argument("--estimate", action="store_true", help="Print a complexity estimate and exit.")
    parser.add_argument("-q", "--quiet", action="store_true", help="Suppress the per-file summary.")
    return parser


def _process_file(svg_path: str, args: argparse.Namespace) -> bool:
    """Process one SVG file. Returns True on success, never raises."""
    name = os.path.splitext(os.path.basename(svg_path))[0]

    try:
        result = run_diastasis(
            svg_path,
            algorithm=args.algorithm,
            num_layers=args.num_layers,
            mode=args.mode,
            flat_algorithm=args.algorithm,
            flat_num_layers=args.num_layers,
            flat_touch_policy=TOUCH_POLICIES[args.touch_policy],
            flat_priority_order=args.priority,
            clip_visible_boundaries=args.clip,
            performance_mode=args.performance,
            include_strokes=args.include_strokes,
            min_fragment_ratio=args.drop_slivers,
            color_tolerance=args.color_tolerance,
            unify_plate_colors=args.unify_plate_colors,
            merge_fragments=args.merge_fragments,
            trap_width=args.trap_width,
            trap_order=args.trap_order,
            overprint=args.overprint,
            keep_appearance=not args.keep_whole_shapes,
        )
        if result[0] is None:
            print(f"error: {svg_path}: {result[2]}", file=sys.stderr)
            return False

        shapes, grouped_coloring, summary, width, height = result
        save_layers_to_files(
            shapes,
            grouped_coloring,
            args.output,
            name,
            width,
            height,
            preserve_original_colors=not args.recolor,
            export_profile=args.profile,
        )
        if args.separate_files:
            save_layers_to_separate_files(
                shapes,
                grouped_coloring,
                args.output,
                name,
                width,
                height,
                preserve_original_colors=not args.recolor,
                export_profile=args.profile,
            )
        if args.single_clipped_layer:
            # args.output already exists here (save_layers_to_files created it).
            save_single_layer_file(shapes, os.path.join(args.output, f"{name}_clipped.svg"), width, height)
    except Exception as exc:
        # A bad file must not abort a batch run or leak a traceback.
        print(f"error: {svg_path}: {exc}", file=sys.stderr)
        return False

    if not args.quiet:
        print(f"--- {os.path.basename(svg_path)} ---")
        print(summary)
    return True


def _batch_inputs(folder: str) -> List[str]:
    return sorted(
        os.path.join(folder, entry) for entry in os.listdir(folder) if entry.lower().endswith(".svg")
    )


def main(argv: Optional[List[str]] = None) -> int:
    args = build_arg_parser().parse_args(argv)

    if bool(args.input) == bool(args.batch):
        print("error: provide exactly one of an input file or --batch FOLDER", file=sys.stderr)
        return 2
    if args.algorithm == "force_k" and (args.num_layers is None or args.num_layers <= 0):
        print("error: --num-layers is required (and must be positive) with force_k", file=sys.stderr)
        return 2
    if args.algorithm == "stacking_order" and args.mode == "flat":
        print("error: stacking_order is for overlaid mode; flat pieces never overlap", file=sys.stderr)
        return 2
    if args.overprint and args.mode != "color":
        print("error: --overprint needs --mode color", file=sys.stderr)
        return 2
    if args.trap_width < 0:
        print("error: --trap-width must not be negative", file=sys.stderr)
        return 2
    if args.trap_width > 0 and args.mode != "color":
        print("error: --trap-width needs --mode color (one plate per ink)", file=sys.stderr)
        return 2
    if args.input and not os.path.isfile(args.input):
        print(f"error: input file not found: {args.input}", file=sys.stderr)
        return 2
    if args.batch and not os.path.isdir(args.batch):
        print(f"error: batch folder not found: {args.batch}", file=sys.stderr)
        return 2

    if args.estimate:
        targets = [args.input] if args.input else _batch_inputs(args.batch)
        failures = 0
        for svg_path in targets:
            try:
                estimate = estimate_processing_complexity(svg_path)
            except Exception as exc:
                print(f"error: {svg_path}: {exc}", file=sys.stderr)
                failures += 1
                continue
            print(
                f"{os.path.basename(svg_path)}: {estimate['shape_count']} shapes, "
                f"{estimate['candidate_pairs']} candidate pairs, "
                f"complexity {estimate['complexity_label']}, "
                f"~{estimate['eta_seconds']:.1f}s"
            )
        return 0 if failures == 0 else 1

    if args.input:
        return 0 if _process_file(args.input, args) else 1

    targets = _batch_inputs(args.batch)
    if not targets:
        print(f"error: no .svg files in {args.batch}", file=sys.stderr)
        return 1

    failures = sum(0 if _process_file(svg_path, args) else 1 for svg_path in targets)
    print(f"Processed {len(targets) - failures}/{len(targets)} files into {args.output}")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
