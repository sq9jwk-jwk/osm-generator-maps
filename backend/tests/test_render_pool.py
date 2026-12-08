import threading
from pathlib import Path

import pytest

from app.render import pool
from app.render.base import RenderRequest

REQ = RenderRequest(Path("x.mbtiles"), Path("style.json"), 256, "png")
GROUPS = [[(5, g, y) for y in range(4)] for g in range(10)]


class FakeEngine:
    def __init__(self, log):
        self.closed = False
        log.append(self)

    def open(self, req):
        pass

    def close(self):
        self.closed = True


def test_worker_count():
    gb = 1024**3
    assert pool.worker_count(3, 100, None) == 3
    assert pool.worker_count(12, 100, 32 * gb) == pool.MAX_ENGINES
    assert pool.worker_count(8, 2, 32 * gb) == 2
    assert pool.worker_count(8, 100, gb) == 2  # RAM limit
    assert pool.worker_count(8, 100, 0) == 1
    assert pool.worker_count(8, 0, None) == 1


def test_every_tile_once_and_metatile_stays_on_one_engine():
    engines, seen, reports = [], [], []
    lock = threading.Lock()

    def save(engine, tile):
        with lock:
            seen.append((engine, tile))

    pool.render_groups(lambda: FakeEngine(engines), REQ, 3, GROUPS, save, reports.append)
    assert sorted(t for _, t in seen) == sorted(t for g in GROUPS for t in g)
    for group in GROUPS:
        assert len({e for e, t in seen if t in group}) == 1
    assert len(engines) == 3 and all(e.closed for e in engines)
    assert reports[-1] == 40


@pytest.mark.parametrize("where", ["save", "report"])
def test_error_or_cancel_stops_and_closes(where):
    engines = []
    release = threading.Event()

    def save(engine, tile):
        if where == "save":
            raise ValueError("boom")
        release.wait(0.05)

    def report(done):
        if where == "report":
            raise InterruptedError("cancelled")

    error = ValueError if where == "save" else InterruptedError
    with pytest.raises(error):
        pool.render_groups(lambda: FakeEngine(engines), REQ, 2, GROUPS, save, report)
    assert all(e.closed for e in engines)
