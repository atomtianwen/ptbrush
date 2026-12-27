from datetime import datetime, timedelta

from seedbox import (
    RetentionRule,
    SeedboxCandidate,
    SeedboxTorrentState,
    eviction_order,
    is_slow_download,
    plan_evictions,
    rank_candidates,
)
from web.config_io import merge_with_mask


NOW = datetime(2026, 1, 1, 12, 0, 0)
GIB = 1024 ** 3


def _candidate(torrent_id, age_hours, seeders, leechers, size=5 * GIB):
    return SeedboxCandidate(
        torrent_id=torrent_id,
        size=size,
        seeders=seeders,
        leechers=leechers,
        published_time=NOW - timedelta(hours=age_hours),
        free_end_time=NOW + timedelta(hours=24),
    )


def _state(name, ratio, idle_hours, completed=True, parked=False, downloaded=10 * GIB, age_hours=200):
    return SeedboxTorrentState(
        hash=name,
        name=name,
        disk_bytes=downloaded,
        downloaded=downloaded,
        uploaded=int(downloaded * ratio),
        completed=completed,
        parked=parked,
        added_time=NOW - timedelta(hours=age_hours),
        last_activity_time=NOW - timedelta(hours=idle_hours),
    )


def test_rank_candidates_prefers_fresh_demand_over_large_old_torrent():
    ranked = rank_candidates([
        _candidate("old-large", 20, 50, 20, size=40 * GIB),
        _candidate("fresh", 1, 3, 12),
        _candidate("quiet", 2, 20, 1),
    ], NOW)

    assert ranked[0].torrent_id == "fresh"


def test_downloading_torrent_is_never_evicted():
    decisions = eviction_order([
        _state("downloading", 0.1, 500, completed=False),
    ], NOW, RetentionRule())

    assert decisions == []


def test_ratio_tiers_protect_low_ratio_torrents():
    decisions = eviction_order([
        _state("low-active", 0.4, 10),
        _state("base-not-idle", 1.5, 48),
        _state("high-not-idle", 2.5, 12),
    ], NOW, RetentionRule())

    assert decisions == []


def test_eviction_order_releases_reached_target_before_lower_tiers():
    decisions = eviction_order([
        _state("low-dead", 0.5, 200),
        _state("base-idle", 1.2, 80),
        _state("high-idle", 2.2, 30),
        _state("target", 3.1, 0),
        _state("parked-empty", 0, 1, completed=False, parked=True, downloaded=0),
    ], NOW, RetentionRule())

    assert [item.torrent.name for item in decisions] == [
        "parked-empty",
        "target",
        "high-idle",
        "base-idle",
        "low-dead",
    ]


def test_plan_evictions_returns_none_when_retained_torrents_cannot_free_enough_space():
    decisions = eviction_order([_state("target", 3.0, 0, downloaded=2 * GIB)], NOW, RetentionRule())

    assert plan_evictions(decisions, required_space=5 * GIB, required_count=0) is None


def test_plan_evictions_uses_minimum_prefix():
    decisions = eviction_order([
        _state("target", 3.0, 0, downloaded=6 * GIB),
        _state("high-idle", 2.2, 30, downloaded=6 * GIB),
    ], NOW, RetentionRule())

    plan = plan_evictions(decisions, required_space=5 * GIB, required_count=1)

    assert [item.torrent.name for item in plan] == ["target"]


def test_web_config_save_keeps_seedbox_section():
    old = {
        "brush": {"work_time": ""},
        "downloader": {"password": "secret"},
        "seedbox": {"target_ratio": 3.0},
    }
    new = {
        "brush": {"work_time": "1-3"},
        "downloader": {"password": "***"},
        "sites": [],
    }

    merged = merge_with_mask(old, new)

    assert merged["seedbox"] == {"target_ratio": 3.0}
    assert merged["downloader"]["password"] == "secret"


def test_slow_download_is_parked_after_two_hours_below_ten_percent():
    added = NOW - timedelta(hours=2, minutes=1)

    assert is_slow_download(False, 0.05, added, NOW, 2, 0.10) is True
    assert is_slow_download(False, 0.15, added, NOW, 2, 0.10) is False
    assert is_slow_download(True, 0.05, added, NOW, 2, 0.10) is False
    assert is_slow_download(False, 0.05, NOW - timedelta(hours=1), NOW, 2, 0.10) is False
