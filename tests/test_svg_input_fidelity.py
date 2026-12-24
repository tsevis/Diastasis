"""Input forms real design tools write, which must be read as an SVG renderer reads them."""

import networkx as nx
import pytest
from shapely.geometry import Point

from diastasis.graph_solver import GraphSolver
from diastasis.main import run_diastasis
from diastasis.svg_export import shape_element_markup
from diastasis.svg_parser import SVGParser

CANVAS = 'width="100" height="100" viewBox="0 0 100 100"'


def _load(tmp_path, body, attrs=CANVAS):
    path = tmp_path / "in.svg"
    path.write_text(f'<svg xmlns="http://www.w3.org/2000/svg" {attrs}>{body}</svg>')
    return SVGParser().load_svg(str(path))


def _fills(shapes):
    return [shape.metadata["fill"] for shape in shapes]


def test_css_class_sets_fill_and_loses_only_to_inline_style(tmp_path):
    shapes, _, _ = _load(
        tmp_path,
        "<style>/* x */ rect{fill:#111111} .a,.b{fill:#ff0000} #c{fill:#00ff00}</style>"
        '<rect width="5" height="5"/>'
        '<rect class="z b" fill="#999999" width="5" height="5"/>'
        '<rect id="c" class="a" width="5" height="5"/>'
        '<rect class="a" style="fill:#0000ff" width="5" height="5"/>',
    )
    assert _fills(shapes) == ["#111111", "#ff0000", "#00ff00", "#0000ff"]


def test_css_class_on_group_is_inherited(tmp_path):
    shapes, _, _ = _load(
        tmp_path, '<style>.g{fill:#ff0000}</style><g class="g"><rect width="5" height="5"/></g>'
    )
    assert _fills(shapes) == ["#ff0000"]


def test_css_inside_media_block_does_not_leak(tmp_path):
    shapes, _, _ = _load(
        tmp_path,
        "<style>@media print{.a{fill:#000001}} .a{fill:#ff0000} @media print{.a{fill:#000002}}</style>"
        '<rect class="a" width="5" height="5"/>',
    )
    assert _fills(shapes) == ["#ff0000"]


@pytest.mark.parametrize(
    "transform, bounds",
    [("translate(10-5)", (10, -5, 15, 0)), ("translate(.5.5)", (0.5, 0.5, 5.5, 5.5))],
)
def test_minified_transform_numbers(tmp_path, transform, bounds):
    shapes, _, _ = _load(tmp_path, f'<rect transform="{transform}" width="5" height="5"/>')
    assert shapes[0].geometry.bounds == pytest.approx(bounds)


def test_minified_polygon_points(tmp_path):
    shapes, _, _ = _load(tmp_path, '<polygon points="10,10 50-5 50,50"/>')
    assert shapes[0].geometry.bounds == (10, -5, 50, 50)


def test_missing_fill_is_black(tmp_path):
    shapes, _, _ = _load(tmp_path, '<rect width="5" height="5"/>')
    assert _fills(shapes) == ["#000000"]


def test_current_color_resolves_to_inherited_color(tmp_path):
    shapes, _, _ = _load(tmp_path, '<g color="#ff0000"><rect fill="currentColor" width="5" height="5"/></g>')
    assert _fills(shapes) == ["#ff0000"]


def test_stroke_only_circle_becomes_a_ring_in_the_stroke_colour(tmp_path):
    shapes, _, _ = _load(
        tmp_path, '<circle cx="50" cy="50" r="40" fill="none" stroke="#ff0000" stroke-width="2"/>'
    )
    assert _fills(shapes) == ["#ff0000"]
    assert not shapes[0].geometry.contains(Point(50, 50))
    assert shapes[0].geometry.contains(Point(90.5, 50))
    assert shapes[0].native_shape is None


def test_open_strokes_are_not_closed(tmp_path):
    shapes, _, _ = _load(
        tmp_path,
        '<g fill="none" stroke="#ff0000" stroke-width="2"><path d="M10 10H90V90"/>'
        '<line x1="0" y1="50" x2="20" y2="50"/></g>',
    )
    assert not shapes[0].geometry.intersects(Point(50, 50))  # the closing diagonal
    assert shapes[1].geometry.bounds == (0, 49, 20, 51)


def test_unpainted_shapes_are_skipped(tmp_path):
    shapes, _, _ = _load(
        tmp_path,
        '<rect fill="none" width="100" height="100"/>'
        '<rect display="none" width="9" height="9"/>'
        '<g style="display:none"><rect width="9" height="9"/></g>'
        '<rect visibility="hidden" width="9" height="9"/>'
        '<rect fill="#ff0000" width="5" height="5"/>',
    )
    assert _fills(shapes) == ["#ff0000"]


def test_evenodd_hole_survives_native_path_export(tmp_path):
    shapes, _, _ = _load(tmp_path, '<g fill-rule="evenodd"><path d="M10 10H90V90H10Z M30 30H70V70H30Z"/></g>')
    assert shapes[0].geometry.area == 80 * 80 - 40 * 40
    assert shapes[0].d_attribute
    assert 'fill-rule="evenodd"' in shape_element_markup(shapes[0], "#000000")


def test_viewbox_origin_is_moved_to_zero(tmp_path):
    shapes, width, height = _load(
        tmp_path, '<rect x="-50" y="-40" width="10" height="10"/>', 'viewBox="-50 -50 100 100"'
    )
    assert (width, height) == (100, 100)
    assert shapes[0].geometry.bounds == (0, 10, 10, 20)


def test_percentages_resolve_against_the_viewport(tmp_path):
    shapes, _, _ = _load(tmp_path, '<rect width="100%" height="50%"/>', 'viewBox="0 0 400 200"')
    assert shapes[0].geometry.bounds == (0, 0, 400, 100)


def test_percentage_root_size_uses_the_default_canvas(tmp_path):
    _, width, height = _load(tmp_path, '<rect width="5" height="5"/>', 'width="100%" height="100%"')
    assert (width, height) == (800, 600)


def test_infinite_shape_does_not_abort_the_file(tmp_path):
    shapes, _, _ = _load(
        tmp_path, '<rect width="1e999" height="5"/><rect fill="#ff0000" width="5" height="5"/>'
    )
    assert _fills(shapes) == ["#ff0000"]


def test_use_keeps_its_place_in_paint_order(tmp_path):
    shapes, _, _ = _load(
        tmp_path,
        '<defs><rect id="q" width="5" height="5"/></defs>'
        '<use href="#q" fill="#0000ff"/><rect fill="#ff0000" width="5" height="5"/>',
    )
    assert _fills(shapes) == ["#0000ff", "#ff0000"]


def test_write_layered_svg_writes_exactly_the_chosen_path(tmp_path):
    shapes, width, height = _load(tmp_path, '<rect width="5" height="5"/>')
    from diastasis.svg_export import write_layered_svg

    chosen = tmp_path / "art_layered.svg"
    write_layered_svg(shapes, {0: [0]}, str(chosen), width, height)
    assert [p.name for p in tmp_path.glob("art*")] == ["art_layered.svg"]


def test_background_recolouring_runs_on_a_real_graph_not_a_slow_view(tmp_path, monkeypatch):
    # networkx subgraph views filter on every lookup, which made this pass dominate the run.
    seen = []
    original = GraphSolver.solve_coloring

    def spy(self, graph, *args, **kwargs):
        seen.append(nx.is_frozen(graph))
        return original(self, graph, *args, **kwargs)

    monkeypatch.setattr(GraphSolver, "solve_coloring", spy)
    path = tmp_path / "bg.svg"
    # The largest shape shares its layer, so the rest is recoloured without it.
    path.write_text(
        f'<svg xmlns="http://www.w3.org/2000/svg" {CANVAS}><rect width="40" height="40"/>'
        '<rect x="30" y="30" width="20" height="20"/><rect x="80" y="80" width="9" height="9"/></svg>'
    )
    run_diastasis(str(path))
    assert seen == [False, False]


def test_background_layer_is_exported_beneath_the_artwork(tmp_path):
    path = tmp_path / "bg.svg"
    path.write_text(
        f'<svg xmlns="http://www.w3.org/2000/svg" {CANVAS}><rect width="100" height="100"/>'
        '<rect x="10" y="10" width="20" height="20"/><rect x="20" y="20" width="20" height="20"/>'
        '<rect x="60" y="10" width="20" height="20"/><rect x="70" y="20" width="20" height="20"/></svg>'
    )
    _, layers, _, _, _ = run_diastasis(str(path))
    assert layers[min(layers)] == [0]


def test_important_stylesheet_paint_beats_inline_style(tmp_path):
    shapes, _, _ = _load(
        tmp_path,
        "<style>.a{fill:#ff0000 !important} rect.a{fill:#00ff00}</style>"
        '<rect class="a" style="fill:#0000ff" width="5" height="5"/>',
    )
    assert _fills(shapes) == ["#ff0000"]


def test_viewbox_origin_keeps_original_curves_on_export(tmp_path):
    shapes, _, _ = _load(
        tmp_path, '<path d="M110 110C150 110 150 150 110 150Z"/>', 'viewBox="100 100 100 100"'
    )
    markup = shape_element_markup(shapes[0], "#000000")
    assert 'd="M110 110C150 110 150 150 110 150Z"' in markup
    assert 'transform="translate(-100 -100)"' in markup
