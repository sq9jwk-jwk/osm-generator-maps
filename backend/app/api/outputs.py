"""Generated outputs: list, streaming ZIP download, delete."""

from __future__ import annotations

import io
import json
import re
import shutil
import sqlite3
import unicodedata
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from ..core.config import get_settings
from ..jobs import queue
from ..tiles import mbtiles as mbtiles_mod
from ..tiles.mbtiles import output_file as mbtiles_file

router = APIRouter(prefix="/api/outputs", tags=["outputs"])


def _dir(job_id: str) -> Path:
    if not job_id.isalnum():
        raise HTTPException(400, "Zły identyfikator")
    d = get_settings().output_dir / job_id
    if not d.is_dir():
        raise HTTPException(404, "Nie ma takiego wyniku")
    return d


def _meta(d: Path) -> dict[str, Any]:
    f = d / "metadata.json"
    if not f.exists():
        raise HTTPException(409, "Render jeszcze się nie zakończył")
    meta: dict[str, Any] = json.loads(f.read_text(encoding="utf-8"))
    return meta


def _ensure_bounds(d: Path, meta: dict[str, Any]) -> None:
    """Older outputs have no ``bounds``: compute them from the tiles once and store them."""
    if meta.get("bounds"):
        return
    coords = [(z, x, row) for z, x, row, _ in mbtiles_mod.output_tiles(d, str(meta.get("scheme", "xyz")))]
    b = mbtiles_mod._bounds(coords)  # noqa: SLF001
    if b:
        meta["bounds"] = [round(v, 6) for v in b]
        (d / "metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")


_LETTERS = str.maketrans({"ł": "l", "Ł": "L", "ø": "o", "Ø": "O", "đ": "d", "Đ": "D"})


def download_name(meta: dict[str, Any], job_id: str, ext: str) -> str:
    """File name for a download: the user's name (ASCII, safe) or ``tiles-<id>``."""
    raw = str(meta.get("name") or "").translate(_LETTERS)
    ascii_ = unicodedata.normalize("NFKD", raw).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", ascii_).strip("._-")[:80]
    return f"{slug or 'tiles-' + job_id}.{ext}"


@router.get("")
def list_outputs() -> list[dict[str, Any]]:
    out = []
    root = get_settings().output_dir
    if not root.exists():
        return out
    for d in root.iterdir():
        meta_file = d / "metadata.json"
        if meta_file.exists():
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            try:
                _ensure_bounds(d, meta)
            except OSError:
                pass
            meta["size_bytes"] = sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
            mb = mbtiles_file(d)
            meta["mbtiles_bytes"] = mb.stat().st_size if mb.exists() else None
            out.append(meta)
    return sorted(out, key=lambda m: m.get("created_at", ""), reverse=True)


class _Sink(io.RawIOBase):
    """Non-seekable sink; zipfile then writes data descriptors (streamable)."""

    def __init__(self) -> None:
        self.buf = bytearray()

    def writable(self) -> bool:
        return True

    def write(self, b: Any) -> int:  # type: ignore[override]
        self.buf += b
        return len(b)


def zip_stream(root: Path) -> Iterator[bytes]:
    sink = _Sink()
    # Tiles are already compressed images, so STORED is fast and just as small.
    with zipfile.ZipFile(sink, "w", zipfile.ZIP_STORED) as zf:  # type: ignore[arg-type]
        for path in sorted(root.rglob("*")):
            # The MBTiles file duplicates the tiles: download it separately
            if path.is_file() and not path.name.endswith((".part", ".mbtiles")):
                zf.write(path, path.relative_to(root).as_posix())
                if sink.buf:
                    yield bytes(sink.buf)
                    sink.buf.clear()
    if sink.buf:
        yield bytes(sink.buf)


@router.get("/{job_id}/zip")
def download_zip(job_id: str) -> StreamingResponse:
    d = _dir(job_id)
    name = download_name(_meta(d), job_id, "zip")
    return StreamingResponse(
        zip_stream(d),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


class Rename(BaseModel):
    name: str


@router.patch("/{job_id}")
def rename_output(job_id: str, body: Rename) -> dict[str, Any]:
    """Set the display name (also the base of the download file names)."""
    d = _dir(job_id)
    meta = _meta(d)
    name = " ".join(body.name.split())[:120]
    if name:
        meta["name"] = name
    else:
        meta.pop("name", None)
    (d / "metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    mb = mbtiles_file(d)
    if mb.exists():  # keep the name inside an already packed MBTiles in step
        try:
            con = sqlite3.connect(mb)
            try:
                con.execute(
                    "UPDATE metadata SET value = ? WHERE name = 'name'", (name or f"osm-tilegen {job_id}",)
                )
                con.commit()
            finally:
                con.close()
        except sqlite3.Error:
            pass
    return {"name": name}


@router.get("/{job_id}/tiles/{z}/{x}/{y}")
def preview_tile(job_id: str, z: int, x: int, y: int) -> Response:
    """One rendered tile for the preview map; ``y`` is numbered as on disk (the output's scheme)."""
    d = _dir(job_id)
    for ext in ("png", "jpg"):
        f = d / str(z) / str(x) / f"{y}.{ext}"
        if f.is_file():
            return FileResponse(f, media_type="image/png" if ext == "png" else "image/jpeg")
    return Response(status_code=204)


@router.post("/{job_id}/mbtiles")
def create_mbtiles(job_id: str) -> dict[str, str]:
    """Queue packing the output into one MBTiles file (rebuilds an existing one)."""
    d = _dir(job_id)
    if not (d / "metadata.json").exists():
        raise HTTPException(409, "Render jeszcze się nie zakończył")
    meta = json.loads((d / "metadata.json").read_text(encoding="utf-8"))
    new_id = queue.enqueue(
        "mbtiles", {"output_id": job_id}, map_id=meta.get("map_id"), export_id=meta.get("export_id")
    )
    return {"job_id": new_id}


@router.get("/{job_id}/mbtiles")
def download_mbtiles(job_id: str) -> FileResponse:
    f = mbtiles_file(_dir(job_id))
    if not f.exists():
        raise HTTPException(404, "Plik MBTiles nie został jeszcze utworzony")
    return FileResponse(f, media_type="application/vnd.sqlite3", filename=download_name(_meta(_dir(job_id)), job_id, "mbtiles"))


@router.delete("/{job_id}")
def delete_output(job_id: str) -> dict[str, bool]:
    shutil.rmtree(_dir(job_id))
    return {"ok": True}
