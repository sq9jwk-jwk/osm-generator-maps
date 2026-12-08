"""Pack a rendered output directory (``z/x/y.ext``) into a raster MBTiles file.

MBTiles 1.3: SQLite with ``metadata(name, value)`` and
``tiles(zoom_level, tile_column, tile_row, tile_data)``, where ``tile_row`` is
always TMS (y = 0 at the south). One file is much easier to copy to a phone or
SD card than hundreds of thousands of small files (aprs-station reads it
directly).

Non-standard metadata key ``tile_size`` keeps the rendered pixel size
(128/256/512). The geographic grid does not depend on it (see CLAUDE.md §3).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path

from . import xyz

MBTILES_FORMATS = {"png": "png", "png8": "png", "jpg": "jpg"}
BATCH = 500

Progress = Callable[[int, int], None]


def output_file(root: Path) -> Path:
    """MBTiles of a render output: kept next to the tiles, excluded from the ZIP."""
    return root / f"{root.name}.mbtiles"


def output_tiles(root: Path, scheme: str) -> Iterator[tuple[int, int, int, Path]]:
    """Yield ``(z, x, tms_row, path)`` for every finished tile in ``root``.

    ``scheme`` is the numbering of the files on disk ("xyz" or "tms").
    Unfinished ``.part`` files and anything that does not look like a tile are skipped.
    """
    for zdir in sorted(root.iterdir()):
        if not (zdir.is_dir() and zdir.name.isdigit()):
            continue
        z = int(zdir.name)
        if z > xyz.MAX_ZOOM:
            continue
        for xdir in sorted(zdir.iterdir()):
            if not (xdir.is_dir() and xdir.name.isdigit()):
                continue
            x = int(xdir.name)
            for f in sorted(xdir.iterdir()):
                stem, _, ext = f.name.partition(".")
                if not (f.is_file() and stem.isdigit() and ext in ("png", "jpg")):
                    continue
                y = int(stem)
                if x >= xyz.tiles_per_axis(z) or y >= xyz.tiles_per_axis(z):
                    continue
                row = y if scheme == "tms" else xyz.xyz_to_tms_y(y, z)
                yield z, x, row, f


def _bounds(tiles: list[tuple[int, int, int]]) -> xyz.BBox | None:
    """Bounding box of the tiles on their highest zoom (``(z, x, tms_row)``)."""
    if not tiles:
        return None
    zmax = max(t[0] for t in tiles)
    top = [(x, xyz.xyz_to_tms_y(row, z)) for z, x, row in tiles if z == zmax]
    west, _, _, north = xyz.tile_bounds(zmax, min(x for x, _ in top), min(y for _, y in top))
    _, south, east, _ = xyz.tile_bounds(zmax, max(x for x, _ in top), max(y for _, y in top))
    return west, south, east, north


def pack(
    root: Path,
    out: Path,
    meta: dict[str, object],
    progress: Progress | None = None,
    cancel: Callable[[], bool] | None = None,
) -> int:
    """Write ``out`` (atomically via ``.part``) from the output in ``root``.

    ``meta`` is the output's ``metadata.json``. Returns the number of tiles.
    Raises ``InterruptedError`` when ``cancel()`` becomes true.
    """
    scheme = str(meta.get("scheme", "xyz"))
    fmt = MBTILES_FORMATS.get(str(meta.get("format", "png")), "png")
    tiles = list(output_tiles(root, scheme))
    if not tiles:
        raise ValueError("Wynik nie zawiera kafelków")

    part = out.with_name(out.name + ".part")
    part.unlink(missing_ok=True)
    try:
        _write(part, tiles, meta, fmt, progress, cancel)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    part.replace(out)
    return len(tiles)


def _write(
    part: Path,
    tiles: list[tuple[int, int, int, Path]],
    meta: dict[str, object],
    fmt: str,
    progress: Progress | None,
    cancel: Callable[[], bool] | None,
) -> None:
    con = sqlite3.connect(part)
    try:
        con.executescript(
            """
            PRAGMA journal_mode = OFF;
            PRAGMA synchronous = OFF;
            CREATE TABLE metadata (name TEXT, value TEXT);
            CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB);
            """
        )
        total = len(tiles)
        for i in range(0, total, BATCH):
            if cancel and cancel():
                raise InterruptedError("cancelled")
            chunk = tiles[i : i + BATCH]
            con.executemany(
                "INSERT INTO tiles VALUES (?, ?, ?, ?)",
                ((z, x, row, f.read_bytes()) for z, x, row, f in chunk),
            )
            if progress:
                progress(min(i + BATCH, total), total)
        # Index after the bulk insert: faster, and the reader needs it
        con.execute("CREATE UNIQUE INDEX tile_index ON tiles (zoom_level, tile_column, tile_row)")

        coords = [(z, x, row) for z, x, row, _ in tiles]
        zooms = [z for z, _, _ in coords]
        bounds = _bounds(coords)
        values: dict[str, object] = {
            "name": meta.get("name") or f"osm-tilegen {meta.get('job_id', '')}".strip(),
            "format": fmt,
            "type": "baselayer",
            "version": "1.3",
            "minzoom": min(zooms),
            "maxzoom": max(zooms),
            "attribution": meta.get("attribution", "© OpenStreetMap contributors (ODbL)"),
            "description": f"style {meta.get('style', '?')}, {meta.get('tile_size', 256)} px",
            "tile_size": meta.get("tile_size", 256),
            "json": json.dumps(
                {"osm-tilegen": {k: meta.get(k) for k in ("job_id", "map_id", "export_id", "style")}}
            ),
        }
        if bounds:
            w, s, e, n = bounds
            values["bounds"] = f"{w:.6f},{s:.6f},{e:.6f},{n:.6f}"
            values["center"] = f"{(w + e) / 2:.6f},{(s + n) / 2:.6f},{min(zooms)}"
        con.executemany("INSERT INTO metadata VALUES (?, ?)", ((k, str(v)) for k, v in values.items()))
        con.commit()
    finally:
        con.close()
