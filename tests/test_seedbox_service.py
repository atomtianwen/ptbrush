from datetime import datetime, timedelta
from types import SimpleNamespace

from config.config import BrushConfig, SeedboxConfig
from model import Torrent
from seedbox import EvictionDecision, SeedboxTorrentState
from tasks.services import BrushService

GIB = 1024 ** 3
NOW = datetime(2026, 1, 1, 12, 0, 0)


def _service(max_total=3, min_disk_space=2 * GIB):
    service = BrushService.__new__(BrushService)
    service._config = SimpleNamespace(
        seedbox=SeedboxConfig(max_total_torrents=max_total),
        brush=BrushConfig(min_disk_space=min_disk_space),
    )
    return service


def _candidate(size):
    return Torrent(id=1, name="new", created_time=NOW, free_end_time=NOW + timedelta(days=1),
                   size=size, site="M-Team", seeders=5, leechers=20)


def _decision(name, disk_bytes):
    state = SeedboxTorrentState(name, name, disk_bytes, disk_bytes, disk_bytes * 3, True, False, NOW, NOW)
    return EvictionDecision(state, 1, 3.0, 0, "分享率已达到3")


def _context(free_space, states=0, decisions=None):
    return {"free_space": free_space, "states": [object()] * states, "decisions": decisions or []}


def test_plan_adds_directly_when_space_and_slots_are_enough():
    assert _service()._plan_seedbox_candidate(_candidate(5 * GIB), _context(20 * GIB)) == []


def test_plan_evicts_releasable_torrent_when_space_is_short():
    decision = _decision("old", 10 * GIB)

    plan = _service()._plan_seedbox_candidate(_candidate(5 * GIB), _context(3 * GIB, 1, [decision]))

    assert plan == [decision]


def test_plan_refuses_when_nothing_is_releasable():
    assert _service()._plan_seedbox_candidate(_candidate(5 * GIB), _context(3 * GIB, 1)) is None


def test_plan_respects_total_torrent_limit():
    assert _service(max_total=1)._plan_seedbox_candidate(_candidate(1 * GIB), _context(20 * GIB, 1)) is None


def test_candidates_require_leechers_to_outnumber_seeders():
    import peewee
    from db import Torrent as TorrentDB

    test_db = peewee.SqliteDatabase(":memory:")
    service = BrushService.__new__(BrushService)
    service._config = SimpleNamespace(seedbox=SeedboxConfig(), brush=BrushConfig())
    now = datetime.now()
    with test_db.bind_ctx([TorrentDB]):
        test_db.create_tables([TorrentDB])
        for torrent_id, name, seeders, leechers in [("1", "crowded", 60, 100), ("2", "hungry", 10, 25), ("3", "edge", 5, 10)]:
            TorrentDB.create(name=name, site="M-Team", torrent_id=torrent_id, seeders=seeders,
                             leechers=leechers, size=GIB, published_time=now - timedelta(hours=1),
                             free_end_time=now + timedelta(days=1))

        names = {torrent.name for torrent in service.get_seedbox_candidates(now, set())}

    assert names == {"hungry", "edge"}
