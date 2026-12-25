"""Gradients, transparency, clipping and <use> of groups, from file to exported markup."""

import pytest
from shapely.geometry import Point
from shapely.ops import unary_union

from diastasis.main import run_diastasis
from diastasis.svg_export import build_layered_svg_string
from diastasis.svg_parser import SVGParser
from diastasis.transparency import flatten_transparency

CANVAS = 'width="100" height="100" viewBox="0 0 100 100"'
RED_BLUE = '<stop offset="0" stop-color="#ff0000"/><stop offset="1" stop-color="#0000ff"/>'


def _write(tmp_path, body, attrs=CANVAS):
    path = tmp_path / "in.svg"
    path.write_text(f'<svg xmlns="http://www.w3.org/2000/svg" {attrs}>{body}</svg>')
    return str(path)


def _load(tmp_path, body, attrs=CANVAS):
    return SVGParser().load_svg(_write(tmp_path, body, attrs))[0]


def _run(tmp_path, body, **options):
    shapes, layers, _, width, height = run_diastasis(_write(tmp_path, body), **options)
    return shapes, layers, build_layered_svg_string(shapes, layers, width, height, True, "Web")


def _fills(shapes):
    return [shape.metadata["fill"] for shape in shapes]


def test_use_of_group_expands_every_shape_with_inherited_paint(tmp_path):
    shapes = _load(
        tmp_path,
        '<defs><g id="q" transform="translate(1 0)"><rect width="5" height="5"/>'
        '<rect x="10" width="5" height="5" fill="#00ff00"/></g></defs>'
        '<use href="#q" x="20" fill="#ff0000"/>',
    )
    assert _fills(shapes) == ["#ff0000", "#00ff00"]
    assert shapes[0].geometry.bounds == (21, 0, 26, 5)


def test_use_of_symbol_scales_its_viewbox(tmp_path):
    shapes = _load(
        tmp_path,
        '<symbol id="s" viewBox="0 0 10 10"><rect width="10" height="10"/></symbol>'
        '<use href="#s" x="5" y="5" width="20" height="20"/>',
    )
    assert shapes[0].geometry.bounds == pytest.approx((5, 5, 25, 25))


def test_circular_use_draws_nothing_extra(tmp_path):
    shapes = _load(
        tmp_path,
        '<g id="a"><rect width="5" height="5"/><use href="#a" x="9"/></g>'
        '<defs><g id="b"><use href="#c"/><rect width="5" height="5"/></g><g id="c"><use href="#b"/></g></defs>'
        '<use href="#b"/>',
    )
    assert len(shapes) == 2


def test_exponential_use_nesting_is_capped(tmp_path, monkeypatch):
    from diastasis import svg_use

    monkeypatch.setattr(svg_use, "MAX_CLONED_ELEMENTS", 500)
    levels = "".join(f'<g id="l{i}">' + f'<use href="#l{i - 1}"/>' * 10 + "</g>" for i in range(1, 9))
    body = f'<defs><g id="l0"><rect width="1" height="1"/></g>{levels}</defs><use href="#l8"/>'
    assert len(_load(tmp_path, body + '<rect width="5" height="5"/>')) <= 501


def test_nested_svg_offsets_and_scales(tmp_path):
    shapes = _load(
        tmp_path,
        '<svg x="10" y="20" width="50" height="50" viewBox="0 0 10 10"><rect width="10" height="10"/></svg>',
    )
    assert shapes[0].geometry.bounds == pytest.approx((10, 20, 60, 70))


def test_clip_path_cuts_shapes_of_a_transformed_group(tmp_path):
    shapes = _load(
        tmp_path,
        '<clipPath id="c"><rect width="30" height="30"/><circle cx="60" cy="60" r="5"/></clipPath>'
        '<g transform="translate(10 0)" clip-path="url(#c)"><rect width="90" height="90"/></g>',
    )
    assert shapes[0].geometry.bounds == pytest.approx((10, 0, 75, 65), abs=0.01)
    assert not shapes[0].geometry.intersects(Point(50, 20))
    assert shapes[0].native_shape is None


def test_clip_path_in_bounding_box_units_from_css(tmp_path):
    shapes = _load(
        tmp_path,
        '<style>.k{clip-path:url(#c)}</style><clipPath id="c" clipPathUnits="objectBoundingBox">'
        '<rect width=".5" height="1"/></clipPath><rect class="k" x="20" width="40" height="10"/>',
    )
    assert shapes[0].geometry.bounds == pytest.approx((20, 0, 40, 10))


def test_clip_path_leaves_uncut_shapes_native(tmp_path):
    shapes = _load(
        tmp_path,
        '<clipPath id="c"><rect width="90" height="90"/></clipPath>'
        '<circle clip-path="url(#c)" cx="50" cy="50" r="10"/>',
    )
    assert shapes[0].native_shape


def test_gradient_is_exported_in_canvas_coordinates(tmp_path):
    _, _, svg = _run(
        tmp_path,
        f'<linearGradient id="base">{RED_BLUE}</linearGradient>'
        '<linearGradient id="g" href="#base" x1="0" x2="1"/>'
        '<rect x="20" width="40" height="10" fill="url(#g)"/>',
    )
    assert svg.count("<linearGradient") == 1
    assert 'gradientUnits="userSpaceOnUse"' in svg
    assert 'gradientTransform="matrix(40 0 0 10 20 0)"' in svg
    assert 'stop-color="#FF0000"' in svg and 'stop-color="#0000FF"' in svg


def test_missing_gradient_uses_the_fallback_colour(tmp_path):
    shapes = _load(tmp_path, '<rect fill="url(#nope) #00ff00" width="5" height="5"/>')
    assert _fills(shapes) == ["#00ff00"]


def test_opacity_multiplies_through_groups_and_reaches_the_export(tmp_path):
    _, _, svg = _run(
        tmp_path,
        '<g opacity=".5"><rect fill="rgba(255,0,0,.5)" fill-opacity="50%" width="9" height="9"/></g>',
    )
    assert 'fill="#FF0000"' in svg
    assert 'fill-opacity="0.125"' in svg


def test_fully_transparent_shape_is_skipped(tmp_path):
    assert _fills(
        _load(tmp_path, '<rect opacity="0" width="9" height="9"/><rect width="5" height="5"/>')
    ) == ["#000000"]


@pytest.mark.parametrize("options", [{"mode": "flat"}, {"mode": "color"}])
def test_transparency_is_mixed_into_solid_inks(tmp_path, options):
    shapes, _, _ = _run(
        tmp_path,
        '<rect width="20" height="20" fill="#ff0000"/>'
        '<rect x="10" width="20" height="20" fill="#0000ff" opacity=".5"/>',
        **options,
    )
    inks = {shape.metadata["fill"]: shape.geometry.bounds for shape in shapes}
    assert inks == {
        "#ff0000": (0, 0, 10, 20),
        "#800080": (10, 0, 20, 20),
        "#8080FF": (20, 0, 30, 20),
    }


CHAIN = '<rect y="50" width="100" height="40"/>' + "".join(
    f'<rect x="{x}" width="12" height="9" fill="{fill}"/>'
    for x, fill in ((0, "#ff0000"), (30, "#00ff00"), (10, "#0000ff"), (20, "#ffff00"))
)


def _wrongly_stacked(shapes, layers):
    """Overlapping pairs whose layers put the lower shape on top."""
    position = {sid: layer for layer, ids in layers.items() for sid in ids}
    return [
        (i, j)
        for i in range(len(shapes))
        for j in range(i + 1, len(shapes))
        if position[i] >= position[j] and shapes[i].geometry.intersection(shapes[j].geometry).area > 0
    ]


def test_fewest_layers_trim_only_what_would_surface(tmp_path):
    # Two layers do for the chain, but any two reverse one of its overlaps.
    shapes, layers, _ = _run(tmp_path, CHAIN)
    assert len(layers) == 3  # the chain's two, and the background
    assert _wrongly_stacked(shapes, layers) == []
    assert sum(shape.native_shape is None for shape in shapes) == 1


def test_trimming_mixes_translucent_covers_before_cutting_beneath_them(tmp_path):
    # Cutting beneath a see-through shape would leave a hole showing paper.
    shapes, _, svg = _run(tmp_path, CHAIN.replace("<rect", '<rect opacity="0.5"'))
    assert "fill-opacity" not in svg
    assert all(shape.metadata["opacity"] is None for shape in shapes)


def test_whole_shapes_can_be_kept_instead(tmp_path):
    shapes, layers, _ = _run(tmp_path, CHAIN, keep_appearance=False)
    assert all(shape.native_shape for shape in shapes)
    assert _wrongly_stacked(shapes, layers)


def test_stacking_order_keeps_whole_shapes_on_the_longest_overlap_chain(tmp_path):
    shapes, layers, _ = _run(tmp_path, CHAIN, algorithm="stacking_order")
    assert all(shape.native_shape for shape in shapes)
    assert _wrongly_stacked(shapes, layers) == []
    assert len(layers) == 4


def test_color_plates_print_only_what_is_visible(tmp_path):
    body = (
        '<rect width="60" height="60" fill="#ff0000"/><rect x="20" y="20" width="60" height="60" fill="#0000ff"/>'
        '<circle cx="40" cy="40" r="10" fill="#ff0000"/>'
    )
    shapes, _, _ = _run(tmp_path, body, mode="color")
    assert shapes[0].geometry.area == 60 * 60 - 40 * 40
    assert shapes[2].native_shape  # uncut shapes keep their curves
    overprinted, _, _ = _run(tmp_path, body, mode="color", overprint=True)
    assert overprinted[0].geometry.area == 60 * 60


def test_use_of_a_nested_svg_draws_it_again(tmp_path):
    body = '<svg id="i"><rect width="10" height="10"/></svg><use href="#i" x="50"/>'
    assert [shape.geometry.bounds[0] for shape in _load(tmp_path, body)] == [0, 50]


def test_percentages_in_a_symbol_measure_its_own_viewport(tmp_path):
    body = '<symbol id="s"><rect width="100%" height="50%"/></symbol><use href="#s" x="5" width="20" height="20"/>'
    assert _load(tmp_path, body)[0].geometry.bounds == (5, 0, 25, 10)


@pytest.mark.parametrize(
    ("overflow", "width"), [("", 20), (' overflow="visible"', 80), (' style="overflow:visible"', 80)]
)
def test_nested_viewport_clips_what_overflows(tmp_path, overflow, width):
    body = f'<svg x="5" width="20" height="20"{overflow}><rect width="80" height="80"/></svg>'
    assert _load(tmp_path, body)[0].geometry.bounds == (5, 0, 5 + width, width)


@pytest.mark.parametrize(
    "broken",
    [
        '<clipPath id="c" transform="scale(1e999)"><rect width="9" height="9"/></clipPath>'
        '<rect clip-path="url(#c)" width="5" height="5"/>',
        '<clipPath id="c"><rect width="9" height="9"/></clipPath>'
        '<g clip-path="url(#c)" transform="translate(1e999)"><rect width="5" height="5"/></g>',
    ],
)
def test_unusable_transform_loses_one_shape_not_the_file(tmp_path, broken):
    assert len(_load(tmp_path, broken + '<circle r="4"/>')) == 1


def test_long_reference_chains_through_deep_groups_do_not_crash(tmp_path):
    links = "".join(f'<g id="l{i}">{"<g>" * 60}<use href="#l{i + 1}"/>{"</g>" * 60}</g>' for i in range(30))
    body = f'<rect width="5" height="5"/><use href="#l0"/><defs>{links}<rect id="l30" width="1" height="1"/></defs>'
    assert _load(tmp_path, body)


def test_translucent_stack_gives_each_visible_area_once(tmp_path):
    body = "".join(f'<circle cx="{20 + i}" cy="50" r="15" fill="red" opacity="0.5"/>' for i in range(8))
    shapes, _, _ = _run(tmp_path, body, mode="flat")
    parts = flatten_transparency(_load(tmp_path, body))
    covered = unary_union([part.geometry for part in parts]).area
    assert sum(part.geometry.area for part in parts) == pytest.approx(covered, rel=1e-6)
    assert shapes
