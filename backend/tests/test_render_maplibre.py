"""MapLibre Native engine: metatile geometry, resources, and (when installed) a real render."""

import gzip
import math
import shutil
import sqlite3
from pathlib import Path

import pytest

from app.core.config import get_settings
from app.render.base import RenderRequest, metatile_of, metatile_order
from app.render.maplibre_native import (
    BASE_URL,
    LOGICAL_TILE,
    MapLibreNativeEngine,
    View,
    _Helper,
    find_renderer_dir,
    helper_command,
    metatile_view,
)
from app.tiles import xyz


def test_metatile_of_clamps_to_world():
    assert metatile_of(13, 4551, 2803, 4) == (4548, 2800, 4)
    assert metatile_of(13, 4548, 2800, 4) == (4548, 2800, 4)
    assert metatile_of(1, 1, 1, 4) == (0, 0, 2)  # world is 2x2 at z1
    assert metatile_of(0, 0, 0, 8) == (0, 0, 1)
    assert metatile_of(5, 7, 9, 1) == (7, 9, 1)


def test_metatile_order_groups_metatiles():
    plan = [(13, x, y) for x in range(4544, 4552) for y in range(2800, 2808)]
    out = metatile_order(plan, 4)
    assert sorted(out) == sorted(plan)
    keys = [metatile_of(*t, 4)[:2] for t in out]
    # each metatile appears as one contiguous run
    runs = [k for i, k in enumerate(keys) if i == 0 or keys[i - 1] != k]
    assert len(runs) == len(set(keys)) == 4


def test_view_interior_has_symmetric_margin():
    v = metatile_view(13, 4548, 2800, 4, 256)
    assert v.zoom == 12
    assert (v.width, v.height) == (4 * 256 + 512, 4 * 256 + 512)
    assert (v.left, v.top) == (256, 256)
    lon, lat = v.center
    assert lon == pytest.approx(xyz.tile_to_lonlat(4550, 2802, 13)[0])
    assert lat == pytest.approx(xyz.tile_to_lonlat(4550, 2802, 13)[1])


def test_view_margin_is_cut_at_the_poles():
    # top row of the world: no margin above, full margin below; centre shifts down
    v = metatile_view(4, 8, 0, 4, 256)
    assert (v.top, v.height) == (0, 4 * 256 + 256)
    assert v.width == 4 * 256 + 512 and v.left == 256
    lat_top = xyz.tile_to_lonlat(0, 0, 4)[1]
    # the image's top edge is exactly the world's top edge
    half = v.height / 2 / LOGICAL_TILE
    cy = (1 - math.asinh(math.tan(math.radians(v.center[1]))) / math.pi) / 2 * 16
    assert cy - half == pytest.approx(0, abs=1e-9)
    assert lat_top == pytest.approx(85.0511, abs=1e-3)
    # bottom row
    v = metatile_view(4, 8, 12, 4, 256)
    assert (v.top, v.height) == (256, 4 * 256 + 256)


def test_view_whole_world_has_no_margin():
    v = metatile_view(2, 0, 0, 4, 256)
    assert (v.width, v.height, v.left, v.top) == (1024, 1024, 0, 0)
    assert v.center == pytest.approx((0.0, 0.0), abs=1e-9)
    assert v.zoom == 1


# ------------------------------------------------------------------ resources

def _mbtiles(path: Path, z: int, x: int, y: int, data: bytes) -> Path:
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE metadata (name TEXT, value TEXT)")
        conn.execute("CREATE TABLE tiles (zoom_level INT, tile_column INT, tile_row INT, tile_data BLOB)")
        conn.execute("INSERT INTO tiles VALUES (?,?,?,?)", (z, x, xyz.xyz_to_tms_y(y, z), data))
    return path


def test_resolve_serves_only_local_resources(tmp_path):
    styles = get_settings().styles_dir
    e = MapLibreNativeEngine()
    e._db = sqlite3.connect(_mbtiles(tmp_path / "v.mbtiles", 3, 4, 2, gzip.compress(b"PBF")))
    e._style_dir = styles / "bright"
    try:
        assert e._resolve(f"{BASE_URL}/tiles/3/4/2.pbf") == (200, b"PBF")  # gunzipped
        assert e._resolve(f"{BASE_URL}/tiles/3/4/3.pbf") == (204, b"")
        assert e._resolve(f"{BASE_URL}/tiles/x/4/3.pbf")[0] == 404
        # glyphs: URL-encoded stack, first font we have wins, unknown falls back to Noto Sans Regular
        regular = (styles / "fonts" / "Noto Sans Regular" / "0-255.pbf").read_bytes()
        bold = (styles / "fonts" / "Noto Sans Bold" / "0-255.pbf").read_bytes()
        assert e._resolve(f"{BASE_URL}/styles/fonts/Nope,Noto%20Sans%20Bold/0-255.pbf") == (200, bold)
        assert e._resolve(f"{BASE_URL}/styles/fonts/Metropolis%20Medium/0-255.pbf") == (200, regular)
        assert e._resolve(f"{BASE_URL}/styles/fonts/..%2F..%2Fx/0-255.pbf")[0] in (200, 404)
        assert e._resolve(f"{BASE_URL}/styles/fonts/Noto%20Sans%20Bold/..%2F..%2Fx")[0] == 404
        assert e._resolve(f"{BASE_URL}/styles/fonts/Noto%20Sans%20Bold/8448-8703.pbf") == (204, b"")
        # sprites of the rendered style only
        png = (styles / "bright" / "sprite@2x.png").read_bytes()
        assert e._resolve(f"{BASE_URL}/styles/bright/sprite@2x.png") == (200, png)
        assert e._resolve(f"{BASE_URL}/styles/positron/sprite.png")[0] == 404
        assert e._resolve(f"{BASE_URL}/styles/bright/style.json")[0] == 404
        # nothing from the network
        assert e._resolve("https://tiles.example.com/3/4/2.pbf")[0] == 404
    finally:
        e.close()


# ------------------------------------------------------------------ real render

def _renderer_ready() -> bool:
    d = get_settings().renderer_dir
    return (
        shutil.which(get_settings().node_bin) is not None
        and (d / "node_modules" / "@maplibre" / "maplibre-gl-native").is_dir()
    )


TATRY = Path(__file__).resolve().parents[2] / "scripts" / "testdata" / "tatry.mbtiles"


@pytest.mark.skipif(not _renderer_ready() or not TATRY.exists(),
                    reason="needs node + renderer/node_modules (scripts/fetch-renderer.sh) and tatry.mbtiles")
def test_real_render_sizes_and_alignment():
    style = get_settings().styles_dir / "classic" / "style.json"
    out = {}
    for px in (128, 256, 512):
        e = MapLibreNativeEngine()
        e.open(RenderRequest(TATRY, style, px, "png"))
        try:
            img = e.render_image(13, 4550, 2802)
            assert img.size == (px, px)
            assert len(set(img.convert("RGB").getdata())) > 50  # real map, not a flat background
            out[px] = img
        finally:
            e.close()
    # metatile vs single tile: the same pixels for a tile next to the north pole margin
    singles = []
    for mt, buf in ((1, 0), (4, 256)):
        e = MapLibreNativeEngine()
        e.metatile, e.buffer = mt, buf
        e.open(RenderRequest(TATRY, style, 256, "png"))
        try:
            singles.append(e.render_image(3, 4, 2).convert("RGB").tobytes())
        finally:
            e.close()
    assert singles[0] == singles[1]


@pytest.mark.skipif(not _renderer_ready(),
                    reason="needs node + renderer/node_modules (scripts/fetch-renderer.sh)")
def test_label_with_characters_we_have_no_glyphs_for(tmp_path):
    """OSM names hold any character: a missing glyph range must not abort the render."""
    point = {"type": "Point", "coordinates": [0, 0]}
    style = {
        "version": 8,
        "glyphs": f"{BASE_URL}/styles/fonts/{{fontstack}}/{{range}}.pbf",
        "sources": {"s": {"type": "geojson", "data": {"type": "Feature", "properties": {}, "geometry": point}}},
        "layers": [{
            "id": "label", "type": "symbol", "source": "s",
            # U+2116 (range 8448-8703) and a CJK character, next to letters we do have
            "layout": {"text-field": "Abc № 漢", "text-font": ["Noto Sans Regular"], "text-size": 32},
        }],
    }
    e = MapLibreNativeEngine()
    cmd, env = helper_command(find_renderer_dir())
    e._helper = _Helper(cmd, env, e._resolve)
    try:
        e._helper.call({"cmd": "load", "style": style, "ratio": 1})
        img = e._render(View(1, (0.0, 0.0), 256, 256, 0, 0))
        assert img.getextrema()[3][1] > 0  # the rest of the label is drawn
    finally:
        e.close()
