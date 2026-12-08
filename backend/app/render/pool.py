"""Render a tile plan with several engine instances in parallel.

Each thread owns one engine (for MapLibre Native: its own helper process) and takes
whole metatiles from a shared queue, so no metatile is rendered twice.
"""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable
from pathlib import Path

from .base import RenderEngine, RenderRequest

Tile = tuple[int, int, int]

ENGINE_RAM = 400 * 1024**2  # one helper takes about 250 MB, plus Xvfb and headroom
# Measured on 16 cores: fastest at 4-8 engines, slower at 12 (PNG encoding shares one GIL).
MAX_ENGINES = 8


def available_memory() -> int | None:
    """``MemAvailable`` in bytes, or None where /proc/meminfo does not exist."""
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    except OSError:
        pass
    return None


def worker_count(threads: int, groups: int, memory: int | None) -> int:
    """How many engines to start: limited by CPU share, work, free RAM and ``MAX_ENGINES``; at least 1."""
    n = min(threads, groups, MAX_ENGINES)
    if memory is not None:
        n = min(n, memory // ENGINE_RAM)
    return max(1, n)


def render_groups(
    new_engine: Callable[[], RenderEngine],
    req: RenderRequest,
    workers: int,
    groups: list[list[Tile]],
    save: Callable[[RenderEngine, Tile], None],
    report: Callable[[int], None],
) -> None:
    """Call ``save(engine, tile)`` for every tile.

    ``report(done)`` runs about once a second in the calling thread; an exception
    from it (cancel) or from ``save`` stops all threads and is raised here.
    """
    pending = deque(groups)
    stop = threading.Event()
    lock = threading.Lock()
    errors: list[BaseException] = []
    done = 0

    def work(engine: RenderEngine) -> None:
        nonlocal done
        try:
            while not stop.is_set():
                try:
                    group = pending.popleft()
                except IndexError:
                    return
                for tile in group:
                    if stop.is_set():
                        return
                    save(engine, tile)
                    with lock:
                        done += 1
        except BaseException as exc:  # noqa: BLE001 - re-raised in the calling thread
            errors.append(exc)
            stop.set()

    engines: list[RenderEngine] = []
    threads: list[threading.Thread] = []
    try:
        # Opened one after another: parallel `xvfb-run -a` can race for a display number.
        for _ in range(workers):
            engine = new_engine()
            engines.append(engine)
            engine.open(req)
        for engine in engines:
            thread = threading.Thread(target=work, args=(engine,), daemon=True)
            thread.start()
            threads.append(thread)
        while alive := [t for t in threads if t.is_alive()]:
            alive[0].join(1.0)
            report(done)
    finally:
        stop.set()
        for thread in threads:
            thread.join()
        for engine in engines:
            engine.close()
    if errors:
        raise errors[0]
    report(done)  # the final count, also when the threads finished before the first tick
