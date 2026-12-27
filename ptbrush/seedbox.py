from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable, List, Optional, Sequence, TypeVar


ItemType = TypeVar("ItemType")


@dataclass
class SeedboxCandidate:
    torrent_id: str
    size: int
    seeders: int
    leechers: int
    published_time: datetime
    free_end_time: datetime


@dataclass
class SeedboxTorrentState:
    hash: str
    name: str
    disk_bytes: int
    downloaded: int
    uploaded: int
    completed: bool
    parked: bool
    added_time: datetime
    last_activity_time: Optional[datetime]


@dataclass
class RetentionRule:
    target_ratio: float = 3.0
    high_ratio: float = 2.0
    base_ratio: float = 1.0
    high_ratio_idle_hours: float = 24
    base_ratio_idle_hours: float = 72
    low_ratio_idle_hours: float = 168


@dataclass
class EvictionDecision:
    torrent: SeedboxTorrentState
    tier: int
    ratio: float
    idle_hours: float
    reason: str


def _percent_ranks(items: Sequence[ItemType], value: Callable[[ItemType], float]) -> List[float]:
    if len(items) <= 1:
        return [1.0 for _ in items]
    ordered = sorted(range(len(items)), key=lambda index: value(items[index]))
    ranks = [0.0 for _ in items]
    for position, index in enumerate(ordered):
        ranks[index] = position / (len(items) - 1)
    return ranks


def rank_candidates(candidates: Sequence[SeedboxCandidate], now: datetime) -> List[SeedboxCandidate]:
    if not candidates:
        return []

    freshness = _percent_ranks(
        candidates, lambda item: -(now - item.published_time).total_seconds())
    demand = _percent_ranks(candidates, lambda item: item.leechers)
    opportunity = _percent_ranks(
        candidates, lambda item: min(item.leechers / (item.seeders + 1), 3))
    free_remaining = _percent_ranks(
        candidates, lambda item: min((item.free_end_time - now).total_seconds(), 72 * 3600))
    compactness = _percent_ranks(candidates, lambda item: -item.size)

    scored = []
    for index, candidate in enumerate(candidates):
        priority = (
            0.35 * freshness[index]
            + 0.30 * demand[index]
            + 0.20 * opportunity[index]
            + 0.10 * free_remaining[index]
            + 0.05 * compactness[index]
        )
        scored.append((priority, -candidate.size, candidate))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [candidate for _, _, candidate in scored]


def torrent_ratio(torrent: SeedboxTorrentState) -> float:
    if torrent.downloaded <= 0:
        return float("inf")
    return torrent.uploaded / torrent.downloaded


def is_slow_download(
    completed: bool,
    progress: Optional[float],
    added_time: Optional[datetime],
    now: datetime,
    hours: float,
    min_progress: float,
) -> bool:
    if completed or progress is None or added_time is None:
        return False
    return progress < min_progress and now - added_time >= timedelta(hours=hours)


def eviction_decision(
    torrent: SeedboxTorrentState,
    now: datetime,
    rule: RetentionRule,
) -> Optional[EvictionDecision]:
    if not torrent.completed and not torrent.parked:
        return None

    ratio = torrent_ratio(torrent)
    activity_time = torrent.last_activity_time or torrent.added_time
    idle_hours = max((now - activity_time).total_seconds() / 3600, 0)
    age_hours = max((now - torrent.added_time).total_seconds() / 3600, 0)

    if torrent.downloaded <= 0:
        return EvictionDecision(torrent, 0, ratio, idle_hours, "挂起且没有产生下载量")
    if ratio >= rule.target_ratio:
        return EvictionDecision(torrent, 1, ratio, idle_hours, f"分享率已达到{rule.target_ratio:g}")
    if ratio >= rule.high_ratio:
        if idle_hours >= rule.high_ratio_idle_hours:
            return EvictionDecision(
                torrent, 2, ratio, idle_hours, f"分享率{ratio:.2f}且已空闲{idle_hours:.1f}小时")
        return None
    if ratio >= rule.base_ratio:
        if idle_hours >= rule.base_ratio_idle_hours:
            return EvictionDecision(
                torrent, 3, ratio, idle_hours, f"分享率{ratio:.2f}且已空闲{idle_hours:.1f}小时")
        return None
    if idle_hours >= rule.low_ratio_idle_hours and age_hours >= rule.low_ratio_idle_hours:
        return EvictionDecision(
            torrent, 4, ratio, idle_hours, f"分享率{ratio:.2f}且已长期空闲{idle_hours:.1f}小时")
    return None


def eviction_order(
    torrents: Sequence[SeedboxTorrentState],
    now: datetime,
    rule: RetentionRule,
) -> List[EvictionDecision]:
    decisions = [
        decision for decision in (eviction_decision(torrent, now, rule) for torrent in torrents)
        if decision is not None
    ]
    decisions.sort(key=lambda item: (item.tier, -item.idle_hours, -min(item.ratio, 1000)))
    return decisions


def plan_evictions(
    decisions: Sequence[EvictionDecision],
    required_space: int,
    required_count: int,
) -> Optional[List[EvictionDecision]]:
    selected = []
    freed_space = 0
    for decision in decisions:
        if freed_space >= required_space and len(selected) >= required_count:
            break
        selected.append(decision)
        freed_space += decision.torrent.disk_bytes
    if freed_space >= required_space and len(selected) >= required_count:
        return selected
    return None
