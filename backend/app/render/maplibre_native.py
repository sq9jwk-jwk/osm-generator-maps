"""MapLibre Native engine (variant A).

A long-lived node process (``renderer/helper.js``) runs ``@maplibre/maplibre-gl-native``.
It never touches the disk or the network: every resource it asks for (vector tiles,
glyphs, sprites) is answered here, over a small framed protocol on its stdin/stdout.

Tiles are rendered as metatiles (``metatile`` x ``metatile`` output tiles plus a
``buffer`` margin) at pixel ratio ``tile_px / 256`` and cut with Pillow. The map runs
in MapLibre's "static" mode: "tile" mode loads only the vector tile under the centre,
so the margin stays empty and labels are cut at metatile edges. With a margin about
as wide as a label (256 px), both neighbours place edge labels the same way. The job
orders tiles by metatile (see ``metatile_order``), and the last few metatiles are cached.

Headless: the prebuilt binary uses GLX, so without ``$DISPLAY`` the helper is
started under ``xvfb-run``. The binary is built for Ubuntu 24.04; on Debian 13 it
needs ICU 74, libjpeg8 and exactly libpng 1.6.43 (it aborts on any other libpng),
which we ship in ``renderer/lib`` (see ``scripts/fetch-renderer.sh``).
"""

from __future__ import annotations

import gzip
import json
import os
import re
import shutil
import sqlite3
import struct
import subprocess
import threading
from collections import OrderedDict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any
from urllib.parse import unquote, urlsplit

from PIL import Image

from ..core.config import get_settings
from ..tiles.xyz import tile_to_lonlat, xyz_to_tms_y
from .base import RenderRequest, metatile_of

BASE_URL = "http://osm-tilegen.invalid"  # .invalid never resolves: nothing leaves the machine
TILES_PATH = "/tiles/{z}/{x}/{y}.pbf"
LOGICAL_TILE = 256  # one output tile = 256 logical px at MapLibre zoom z - 1
# Ubuntu 24.04 libraries the prebuilt binary needs and Debian 13 lacks (scripts/fetch-renderer.sh).
REQUIRED_LIBS = ("libicuuc.so.74", "libicui18n.so.74", "libicudata.so.74", "libjpeg.so.8", "libpng16.so.16")


@dataclass(frozen=True)
class View:
    """What MapLibre renders for one metatile and where the metatile sits in the image.

    Sizes and offsets are logical px (one output tile = 256); ``zoom`` is MapLibre's.
    """

    zoom: float
    center: tuple[float, float]  # lon, lat
    width: int
    height: int
    left: int  # metatile's offset inside the rendered image
    top: int


def metatile_view(z: int, mx: int, my: int, n: int, buffer: int) -> View:
    """Viewport for the ``n`` x ``n`` metatile at ``z/mx/my`` with a ``buffer`` margin.

    The margin wraps around the antimeridian, but it is cut at the top and bottom of
    the world: MapLibre would otherwise shift the view to keep the poles out of it,
    and the tiles would not line up.
    """
    world = 2**z
    if n >= world:  # whole world visible: a margin would only repeat it
        buffer = 0
    top = min(buffer, my * LOGICAL_TILE)
    bottom = min(buffer, (world - my - n) * LOGICAL_TILE)
    width = n * LOGICAL_TILE + 2 * buffer
    height = n * LOGICAL_TILE + top + bottom
    cy = my + (height / 2 - top) / LOGICAL_TILE
    return View(z - 1, tile_to_lonlat(mx + n / 2, cy, z), width, height, buffer, top)


class RendererError(RuntimeError):
    pass


class _Helper:
    """The node process and its framed protocol."""

    def __init__(self, cmd: list[str], env: dict[str, str], resolve: Any) -> None:
        self._resolve = resolve
        self._stderr: deque[str] = deque(maxlen=40)
        self.proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env
        )
        threading.Thread(target=self._drain, daemon=True).start()

    def _drain(self) -> None:
        assert self.proc.stderr is not None
        for line in self.proc.stderr:
            self._stderr.append(line.decode("utf-8", "replace").rstrip())

    def stderr_tail(self) -> str:
        return "\n".join(self._stderr)

    def send(self, header: dict[str, Any], payload: bytes = b"") -> None:
        h = json.dumps(header).encode()
        stdin = self.proc.stdin
        assert stdin is not None
        try:
            stdin.write(struct.pack(">I", len(h)) + h + struct.pack(">I", len(payload)) + payload)
            stdin.flush()
        except BrokenPipeError as e:
            raise self._died() from e

    def _read_exact(self, n: int) -> bytes:
        out: IO[bytes] | None = self.proc.stdout
        assert out is not None
        data = out.read(n)
        if data is None or len(data) < n:
            raise self._died()
        return data

    def _died(self) -> RendererError:
        self.proc.poll()
        return RendererError(
            f"MapLibre Native helper stopped (exit {self.proc.returncode}):\n{self.stderr_tail()}"
        )

    def call(self, header: dict[str, Any]) -> tuple[dict[str, Any], bytes]:
        """Send a command and answer resource requests until its reply arrives."""
        self.send(header)
        while True:
            (hl,) = struct.unpack(">I", self._read_exact(4))
            msg = json.loads(self._read_exact(hl))
            (pl,) = struct.unpack(">I", self._read_exact(4))
            payload = self._read_exact(pl) if pl else b""
            if msg["type"] == "req":
                status, data = self._resolve(msg["url"])
                self.send({"cmd": "res", "rid": msg["rid"], "status": status}, data)
            elif msg["type"] == "err":
                raise RendererError(f"{msg['message']}\n{self.stderr_tail()}".strip())
            else:
                return msg, payload

    def close(self) -> None:
        if self.proc.poll() is None:
            try:
                self.send({"cmd": "quit"})
                self.proc.wait(timeout=5)
            except (RendererError, subprocess.TimeoutExpired, OSError):
                self.proc.kill()


def find_renderer_dir() -> Path:
    settings = get_settings()
    d = settings.renderer_dir
    if not (d / "helper.js").exists() or not (d / "node_modules" / "@maplibre" / "maplibre-gl-native").is_dir():
        raise RendererError(
            f"MapLibre Native renderer not found in {d} (run scripts/fetch-renderer.sh)"
        )
    missing = [so for so in REQUIRED_LIBS if not (d / "lib" / so).is_file()]
    if missing:
        raise RendererError(
            f"{d / 'lib'} lacks {', '.join(missing)} (run scripts/fetch-renderer.sh again, it must end with OK)"
        )
    if shutil.which(settings.node_bin) is None:
        raise RendererError(f"{settings.node_bin} not found (apt install nodejs)")
    return d


def problem() -> str | None:
    """Why the engine cannot start, or None (cheap checks only, for /api/health)."""
    try:
        helper_command(find_renderer_dir())
    except RendererError as e:
        return str(e)
    return None


def helper_command(renderer_dir: Path) -> tuple[list[str], dict[str, str]]:
    settings = get_settings()
    env = dict(os.environ)
    lib = renderer_dir / "lib"
    if lib.is_dir():  # always there after find_renderer_dir()
        env["LD_LIBRARY_PATH"] = os.pathsep.join(filter(None, [str(lib), env.get("LD_LIBRARY_PATH")]))
    cmd = [settings.node_bin, str(renderer_dir / "helper.js")]
    if not env.get("DISPLAY"):
        xvfb = shutil.which("xvfb-run")
        if xvfb is None:
            raise RendererError("No $DISPLAY and xvfb-run is missing (apt install xvfb xauth)")
        cmd = [xvfb, "-a", "-s", "-screen 0 64x64x24 -nolisten tcp", *cmd]
    return cmd, env


class MapLibreNativeEngine:
    name = "maplibre"

    def __init__(self) -> None:
        settings = get_settings()
        self.metatile = max(1, settings.render_metatile)
        self.buffer = max(0, settings.render_buffer)
        self._helper: _Helper | None = None
        self._db: sqlite3.Connection | None = None
        self._style_dir: Path | None = None
        self._fonts_dir = settings.styles_dir / "fonts"
        self._px = 256
        self._cache: OrderedDict[tuple[int, int, int], Image.Image] = OrderedDict()

    # ------------------------------------------------------------ lifecycle

    def open(self, req: RenderRequest) -> None:
        from ..api.preview import build_style  # one place that rewrites styles to local data

        self._px = req.tile_px
        self._style_dir = req.style_path.parent
        self._db = sqlite3.connect(f"file:{req.mbtiles}?mode=ro", uri=True, check_same_thread=False)
        style = build_style(self._style_dir.name, req.mbtiles, TILES_PATH, BASE_URL)
        cmd, env = helper_command(find_renderer_dir())
        self._helper = _Helper(cmd, env, self._resolve)
        self._helper.call({"cmd": "load", "style": style, "ratio": self._px / LOGICAL_TILE})

    def close(self) -> None:
        if self._helper is not None:
            self._helper.close()
            self._helper = None
        if self._db is not None:
            self._db.close()
            self._db = None
        self._cache.clear()

    # ------------------------------------------------------------ resources

    def _resolve(self, url: str) -> tuple[int, bytes]:
        parts = urlsplit(url)
        if f"{parts.scheme}://{parts.netloc}" != BASE_URL:
            return 404, b""  # anything else (e.g. a style's remote URL) is not available offline
        path = unquote(parts.path)
        try:
            if path.startswith("/tiles/"):
                return self._tile(path)
            if path.startswith("/styles/fonts/"):
                return self._glyphs(path)
            if path.startswith("/styles/"):
                return self._sprite(path)
        except (ValueError, OSError):
            return 404, b""
        return 404, b""

    def _tile(self, path: str) -> tuple[int, bytes]:
        z, x, y = (int(v) for v in path.removeprefix("/tiles/").removesuffix(".pbf").split("/"))
        assert self._db is not None
        row = self._db.execute(
            "SELECT tile_data FROM tiles WHERE zoom_level=? AND tile_column=? AND tile_row=?",
            (z, x, xyz_to_tms_y(y, z)),
        ).fetchone()
        if row is None:
            return 204, b""
        data: bytes = row[0]
        if data[:2] == b"\x1f\x8b":
            data = gzip.decompress(data)
        return 200, data

    def _glyphs(self, path: str) -> tuple[int, bytes]:
        # /styles/fonts/<font>[,<font>...]/<range>.pbf: first font we have wins.
        stack, rng = path.removeprefix("/styles/fonts/").rsplit("/", 1)
        if not re.fullmatch(r"\d+-\d+\.pbf", rng):
            return 404, b""
        fonts = [f.strip() for f in stack.split(",")]
        for font in [*fonts, "Noto Sans Regular"]:
            f = self._fonts_dir / font / rng
            if "/" not in font and ".." not in font and f.is_file():
                return 200, f.read_bytes()
        # A range we do not ship: "no content" leaves those characters out. A 404 would
        # abort the whole render, and OSM names hold characters from any script.
        return 204, b""

    def _sprite(self, path: str) -> tuple[int, bytes]:
        # /styles/<style>/sprite[@2x].{json,png}; only the style being rendered.
        assert self._style_dir is not None
        name = path.rsplit("/", 1)[-1]
        if not name.startswith("sprite") or path != f"/styles/{self._style_dir.name}/{name}":
            return 404, b""
        f = self._style_dir / name
        if not f.is_file() and "@2x" in name:
            f = self._style_dir / name.replace("@2x", "")
        return (200, f.read_bytes()) if f.is_file() else (404, b"")

    # ------------------------------------------------------------ rendering

    def _render(self, view: View) -> Image.Image:
        assert self._helper is not None
        hdr, raw = self._helper.call(
            {"cmd": "render", "zoom": view.zoom, "center": list(view.center),
             "width": view.width, "height": view.height}
        )
        return Image.frombuffer("RGBA", (hdr["width"], hdr["height"]), raw, "raw", "RGBA", 0, 1)

    def _render_metatile(self, z: int, mx: int, my: int, n: int) -> Image.Image:
        if z == 0:
            # MapLibre has no zoom -1: render the world at zoom 0 (512 px) and scale down.
            img = self._render(View(0, (0.0, 0.0), 512, 512, 0, 0))
            return img.resize((self._px, self._px), Image.Resampling.LANCZOS)
        view = metatile_view(z, mx, my, n, self.buffer)
        img = self._render(view)
        ratio = self._px / LOGICAL_TILE
        left, top = round(view.left * ratio), round(view.top * ratio)
        return img.crop((left, top, left + n * self._px, top + n * self._px))

    def render_image(self, z: int, x: int, y: int) -> Image.Image:
        mx, my, n = metatile_of(z, x, y, self.metatile)
        key = (z, mx, my)
        meta = self._cache.get(key)
        if meta is None:
            meta = self._render_metatile(z, mx, my, n)
            self._cache[key] = meta
            while len(self._cache) > 4:
                self._cache.popitem(last=False)
        else:
            self._cache.move_to_end(key)
        px = self._px
        left, top = (x - mx) * px, (y - my) * px
        tile = meta.crop((left, top, left + px, top + px))
        if tile.getextrema()[3][0] == 255:  # fully opaque: no alpha channel needed
            tile = tile.convert("RGB")
        return tile
