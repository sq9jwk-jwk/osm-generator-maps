import sqlite3
from pathlib import Path

import pytest

from app.tiles import mbtiles, xyz


def _output(root: Path, tiles: list[tuple[int, int, int]], scheme: str, ext: str = "png") -> None:
    """Fake render output: tiles given in XYZ, written with the requested numbering."""
    for z, x, y in tiles:
        yy = xyz.xyz_to_tms_y(y, z) if scheme == "tms" else y
        f = root / str(z) / str(x) / f"{yy}.{ext}"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(f"{z}/{x}/{y}".encode())


def _rows(path: Path) -> dict[tuple[int, int, int], bytes]:
    con = sqlite3.connect(path)
    try:
        return {(z, x, r): d for z, x, r, d in con.execute("SELECT * FROM tiles")}
    finally:
        con.close()


def _meta(path: Path) -> dict[str, str]:
    con = sqlite3.connect(path)
    try:
        return dict(con.execute("SELECT name, value FROM metadata"))
    finally:
        con.close()


TILES = [(12, 2287, 1346), (13, 4574, 2692), (13, 4575, 2693)]


@pytest.mark.parametrize("scheme", ["xyz", "tms"])
def test_pack_stores_tms_rows_for_both_schemes(tmp_path: Path, scheme: str) -> None:
    root = tmp_path / "job"
    _output(root, TILES, scheme)
    out = tmp_path / "out.mbtiles"
    n = mbtiles.pack(root, out, {"scheme": scheme, "format": "png8", "tile_size": 512, "job_id": "abc"})
    assert n == 3
    rows = _rows(out)
    for z, x, y in TILES:
        # tile_row is always TMS; content proves the right file landed in the row
        assert rows[(z, x, xyz.xyz_to_tms_y(y, z))] == f"{z}/{x}/{y}".encode()
    meta = _meta(out)
    assert meta["format"] == "png"
    assert (meta["minzoom"], meta["maxzoom"]) == ("12", "13")
    assert meta["tile_size"] == "512"
    w, s, e, n_ = (float(v) for v in meta["bounds"].split(","))
    exp_w, _, _, exp_n = xyz.tile_bounds(13, 4574, 2692)
    _, exp_s, exp_e, _ = xyz.tile_bounds(13, 4575, 2693)
    assert (w, s, e, n_) == pytest.approx((exp_w, exp_s, exp_e, exp_n), abs=1e-6)
    assert not out.with_name(out.name + ".part").exists()


def test_pack_skips_partial_and_foreign_files(tmp_path: Path) -> None:
    root = tmp_path / "job"
    _output(root, TILES[:1], "xyz", "jpg")
    (root / "12" / "2287" / "1347.jpg.part").write_bytes(b"x")
    (root / "metadata.json").write_text("{}")
    (root / "job.mbtiles").write_bytes(b"old")
    (root / "notes").mkdir()
    out = tmp_path / "out.mbtiles"
    assert mbtiles.pack(root, out, {"format": "jpg"}) == 1
    assert _meta(out)["format"] == "jpg"


def test_pack_without_tiles_fails(tmp_path: Path) -> None:
    (tmp_path / "job").mkdir()
    with pytest.raises(ValueError):
        mbtiles.pack(tmp_path / "job", tmp_path / "out.mbtiles", {})


def test_pack_cancel_leaves_no_files(tmp_path: Path) -> None:
    root = tmp_path / "job"
    _output(root, TILES, "xyz")
    out = tmp_path / "out.mbtiles"
    with pytest.raises(InterruptedError):
        mbtiles.pack(root, out, {}, cancel=lambda: True)
    assert not out.exists() and not out.with_name(out.name + ".part").exists()
