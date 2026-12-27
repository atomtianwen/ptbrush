#!/usr/bin/env python
# -*- encoding: utf-8 -*-
'''
@File    :   task.py
@Time    :   2024/11/04 09:56:17
@Author  :   huihuidehui 
@Version :   1.0
'''


from datetime import datetime, timedelta
import re
from typing import List, Optional
from loguru import logger
from config.config import PTBrushConfig, SiteModel
from model import Torrent
from db import Torrent as TorrentDB, BrushTorrent, QBStatus, database
from qbittorrent import QBitorrentTorrent, QBittorrent
from ptsite import TorrentFetch
from seedbox import (
    RetentionRule,
    SeedboxCandidate,
    SeedboxTorrentState,
    eviction_decision,
    eviction_order,
    is_slow_download,
    plan_evictions,
    rank_candidates,
)
import peewee


# 从PT站获取种子
class PtTorrentService():

    def fetcher(self):
        """
        抓取种子，并进行存储
        """
        sites = PTBrushConfig().sites
        logger.info(f"开始抓取PT站点FREE种子，准备处理{len(sites)}个站点")
        count = 0
        for site in sites:
            logger.info(f'开始处理站点:{site.name}, 正在初始化抓取器...')
            torrent_fetcher = TorrentFetch(
                site.name, cookie=site.cookie, headers=site.headers
            )
            for torrent in torrent_fetcher.free_torrents:
                logger.info(f"从{site.name}抓取到种子: {torrent.name}, 大小: {torrent.size/1024/1024:.2f}MB, 做种数: {torrent.seeders}, 下载数: {torrent.leechers}, 评分: {torrent.score}")
                self._insert_or_update_torrent(torrent)
                count += 1
            logger.info(f"站点{site.name}处理完成，已抓取{count}个种子")
        logger.info(f"抓取PT站点FREE种子完成，本轮共抓取到{count}个种子")

    def _insert_or_update_torrent(self, torrent: Torrent):
        updated_time = datetime.now()
        logger.info(f"正在更新种子信息: 站点={torrent.site}, ID={torrent.id}, 名称={torrent.name}")
        TorrentDB.insert(name=torrent.name, site=torrent.site, torrent_id=torrent.id, leechers=torrent.leechers, seeders=torrent.seeders,
                         size=torrent.size, free_end_time=torrent.free_end_time, score=torrent.score,
                         published_time=torrent.created_time, times_completed=torrent.times_completed,
                         ).on_conflict(conflict_target=[TorrentDB.site, TorrentDB.torrent_id], update=dict(
                             updated_time=updated_time, leechers=torrent.leechers, seeders=torrent.seeders, free_end_time=torrent.free_end_time, score=torrent.score,
                             published_time=torrent.created_time, times_completed=torrent.times_completed)).execute()


# 从qb获取种子状态、以及下载器状态、 清理临近过期的种子
class QBTorrentService():

    def __init__(self):
        self._config = PTBrushConfig()
        self._qb = QBittorrent(
            self._config.downloader.url,
            self._config.downloader.username,
            self._config.downloader.password,
            self._config.downloader.auth_type,
            self._config.downloader.api_key,
        )

    def fetch_qb_status(self):
        """
        获取qb状态
        """
        qb_status = self._qb.status
        logger.info(f"正在记录QB状态 - 上传速度: {qb_status.upspeed/1024/1024:.2f}MB/s, 下载速度: {qb_status.dlspeed/1024/1024:.2f}MB/s, 剩余空间: {qb_status.free_space_size/1024/1024/1024:.2f}GB")
        QBStatus.create(
            dlspeed=qb_status.dlspeed,
            upspeed=qb_status.upspeed,
            free_space_size=qb_status.free_space_size,
            up_total_size=qb_status.up_total_size,
            dl_total_size=qb_status.dl_total_size,

        )
        pass

    def clean_will_expired(self):
        """
        清理临近过期的种子
        """
        if self._config.seedbox.enabled:
            logger.info("盒子模式已启用，FREE即将结束时不取消下载")
            return
        logger.info(f'开始清理即将过期的种子')
        count = 0
        current_timestamp = datetime.now().timestamp()
        # 截止时间戳，1小时后
        # 当free时间不足1小时时，取消下载所有文件，但不删除种子，已下载的文件会继续做种.
        expire_timestamp = current_timestamp + 3600
        for torrent in self._qb.torrents:
            if torrent.completed:
                continue

            free_timestamp = torrent.free_end_time.timestamp()
            if free_timestamp > expire_timestamp:
                continue

            logger.info(
                f"删除Free即将结束的种子，种子名称:{torrent.name}, Free结束时间:{torrent.free_end_time}")

            # 直接删除种子
            self._qb.cancel_download(torrent.hash)
            count += 1

        logger.info(f"清理即将过期的种子完成，本次删除种子数:{count}")

    
    def fetcher(self):
        """
        获取所有正在刷流的种子，记录其信息
        """
        logger.info(f"开始抓取QB中种子状态")
        count = 0
        for torrent in self._qb.torrents:
            count += 1
            torrent_db, flag = TorrentDB.get_or_create(
                site=torrent.site, torrent_id=torrent.torrent_id, defaults={'name': torrent.name, 'brushed': True, 'free_end_time': torrent.free_end_time})
            torrent_db.brushed = True
            torrent_db.save()
            BrushTorrent.create(
                torrent=torrent_db,
                up_total_size=torrent.up_total_size,
                upspeed=torrent.upspeed,
                dl_total_size=torrent.dl_total_size,
                dlspeed=torrent.dlspeed,
            )
            logger.info(f"记录种子状态: {torrent.name} - 上传速度: {torrent.upspeed/1024/1024:.2f}MB/s, 下载速度: {torrent.dlspeed/1024/1024:.2f}MB/s, 已上传: {torrent.up_total_size/1024/1024:.2f}MB, 已下载: {torrent.dl_total_size/1024/1024:.2f}MB")
        logger.info(f"抓取QB中种子状态完成，本轮共记录{count}个种子状态")

    def clean_long_time_no_activate(self):
        """
        清理长时间未活动的种子
        """
        if self._config.seedbox.enabled:
            logger.info("盒子模式已启用，不按短时间无活跃删除种子，由分享率分级规则处理")
            self._prune_brush_records(self._qb.torrents)
            return

        if self._config.brush.max_no_activate_time <= 0:
            logger.info("长时间无活跃种子清理已关闭，跳过本次任务")
            return

        logger.info(f"开始清理长时间未活动的种子")
        qb_torrents = self._qb.torrents

        # 统计出所有正在刷流以及历史刷流的种子ID
        brush_torrents = BrushTorrent.select().group_by(BrushTorrent.torrent)
        torrents = set([brush_torrent.torrent for brush_torrent in brush_torrents])
        logger.info(f"当前数据库中共有{len(torrents)}个种子记录需要检查")
        
        # 处理每个torrent
        cleaned_count = 0
        for torrent in torrents:
            # 查询出所有记录
            brush_torrent_records = list(BrushTorrent.select().where(BrushTorrent.torrent == torrent).order_by(BrushTorrent.created_time.asc()))
            if not brush_torrent_records:
                continue

            # 查询对应的qb中的种子
            target_qb_torrent = [i for i in qb_torrents if f"{torrent.site}.{torrent.torrent_id}" in i.name]
            if not target_qb_torrent:
                # qb中已经删除了此种子，则删除记录
                logger.info(f"种子 {torrent.name} 在QB中已不存在，清理相关记录")
                BrushTorrent.delete().where(BrushTorrent.torrent == torrent).execute()
                continue
            target_qb_torrent = target_qb_torrent[0]
            
            latest_record = brush_torrent_records.pop()

            if latest_record.upspeed != 0 or latest_record.dlspeed != 0:
                # 跳过正在活动的种子
                continue
            
            end_time = latest_record.created_time
            # 统计出无活动的持续时间
            while brush_torrent_records:
                latest_record = brush_torrent_records.pop()
                if latest_record.upspeed != 0 or latest_record.dlspeed != 0:
                    break
            start_time = latest_record.created_time
            if self._config.brush.max_no_activate_time < 5:
                logger.warning(f"max_no_activate_time配置值小于5分钟，使用默认值5分钟")
                max_no_activate_time = 5
            else:
                max_no_activate_time = self._config.brush.max_no_activate_time
            inactive_duration = (end_time - start_time).total_seconds() / 60
            if inactive_duration > max_no_activate_time:
                logger.info(f"清理无活动种子: {torrent.name}, 无活动时长: {inactive_duration:.1f}分钟, 超过配置阈值: {max_no_activate_time}分钟")
                BrushTorrent.delete().where(BrushTorrent.torrent == torrent).execute()
                self._qb.delete_torrent(target_qb_torrent.hash)
                cleaned_count += 1
            
        self._delete_old_brush_records()

        logger.info(f"长时间未活动种子清理完成，本次共清理{cleaned_count}个无活动种子")

    def _prune_brush_records(self, qb_torrents: List[QBitorrentTorrent]):
        active_keys = {f"{torrent.site}.{torrent.torrent_id}" for torrent in qb_torrents}
        brush_torrents = BrushTorrent.select().group_by(BrushTorrent.torrent)
        for torrent in set(brush_torrent.torrent for brush_torrent in brush_torrents):
            if f"{torrent.site}.{torrent.torrent_id}" not in active_keys:
                BrushTorrent.delete().where(BrushTorrent.torrent == torrent).execute()
        self._delete_old_brush_records()

    def _delete_old_brush_records(self):
        logger.info(f"开始清理brushtorrent表7天前的历史记录...")
        old_records = BrushTorrent.delete().where(BrushTorrent.created_time < (datetime.now() - timedelta(days=7))).execute()
        logger.info(f"已清理{old_records}条7天前的历史记录")

    def torrent_thinned(self):
        """
        对下载中的种子，进行瘦身
        """
        if self._config.seedbox.enabled:
            logger.info("盒子模式已启用，不拆包")
            return
        logger.info(f"开始瘦身种子任务...")
        thinned_count = 0
        for torrent in self._qb.torrents:
            # 跳过已完成任务
            if torrent.completed:
                continue

            # 跳过非大包种子
            if torrent.size < self._config.brush.torrent_max_size:
                continue

            logger.info(f"正在处理大包种子: {torrent.name}, 大小: {torrent.size/1024/1024/1024:.2f}GB")
            files = self._qb.get_torrent_files(torrent.hash)
            all_file_ids = [file['index'] for file in files]

            current_size = sum([file['size']
                               for file in files if file['priority'] != 0])

            download_file_ids = []
            total_files = len(files)
            selected_files = 0
            for file in files:
                if file['priority'] != 0:
                    if current_size > self._config.brush.torrent_max_size:
                        # 超出了大小限制，将文件设置为不下载
                        file['priority'] = 0
                        current_size -= file['size']
                    else:
                        download_file_ids.append(file['index'])
                        selected_files += 1

            no_download_file_ids = list(
                set(all_file_ids) - set(download_file_ids))

            self._qb.set_no_download_files(torrent.hash, no_download_file_ids)
            logger.info(
                f"种子{torrent.name}瘦身完成 - 选择下载: {selected_files}/{total_files}个文件, 预计大小: {current_size/1024/1024:.2f}MB")
            thinned_count += 1

        logger.info(f"瘦身种子任务完成，本次共处理{thinned_count}个大包种子")
        # logger.info(torrent.size)


# 刷流逻辑
class BrushService():
    def __init__(self):
        self._config = PTBrushConfig()
        self._qb = QBittorrent(
            self._config.downloader.url,
            self._config.downloader.username,
            self._config.downloader.password,
            self._config.downloader.auth_type,
            self._config.downloader.api_key,
        )

    
    @property
    def last_cycle_max_dlspeed(self) -> int:
        """
        上一个周期内，qb的最大下载速度
        """
        start_time = datetime.now() - timedelta(seconds=self._config.brush.download_cycle)
        avg_dlspeed,  = QBStatus.select(peewee.fn.MAX(QBStatus.dlspeed)).where(
            QBStatus.created_time > start_time).scalar(as_tuple=True)
        # 如果还没有采集过qb的信息，那么应该等采集完再决定要不要刷流，因此这里返回最大值
        return avg_dlspeed if avg_dlspeed != None else 9999999999999

    @property
    def qb_free_space_size(self) -> int:
        """
        当前qb剩余空间
        """
        return self._qb.status.free_space_size

    @property
    def last_cycle_average_upspeed(self) -> int:
        """
        上一个周期内，qb的平均上传速度
        """
        start_time = datetime.now() - timedelta(seconds=self._config.brush.upload_cycle)
        avg_upspeed, = QBStatus.select(peewee.fn.AVG(QBStatus.upspeed)).where(
            QBStatus.created_time > start_time).scalar(as_tuple=True)
        # 如果还没有采集过qb的信息，那么应该等采集完再决定要不要刷流，因此这里返回最大值
        return avg_upspeed if avg_upspeed != None else 9999999999999

    @property
    def uncompleted_count(self) -> int:
        """
        当前qb中未完成的刷流任务数
        """
        return len([i for i in self._qb.torrents if i.completed == 0])

    def get_brush_torrent(self, count: int = 10) -> List[Torrent]:
        # 至少要留3个小时来下载
        now = datetime.now() + timedelta(hours=3)
        torrents_db = TorrentDB.select().where((TorrentDB.free_end_time > now) & (TorrentDB.brushed == False)).order_by(
            TorrentDB.score.desc()).limit(count)
        result = []
        for i in torrents_db:
            result.append(Torrent(
                id=i.torrent_id,
                leechers=i.leechers,
                name=i.name,
                seeders=i.seeders,
                created_time=i.created_time,
                free_end_time=i.free_end_time,
                size=i.size,
                site=i.site,
            ))

        return result

    def _get_site_config(self, site: str) -> Optional[SiteModel]:
        for i in self._config.sites:
            if i.name == site:
                return i
        return None

    def _set_brushed(self, torrent: Torrent):
        torrent_db = TorrentDB.get_or_none(
            TorrentDB.site == torrent.site, TorrentDB.torrent_id == torrent.id)
        torrent_db.brushed = True
        torrent_db.save()

    def _prepare_torrent(self, torrent: Torrent) -> Optional[tuple]:
        site_config = self._get_site_config(torrent.site)
        if not site_config:
            logger.error(f"获取站点{torrent.site}配置失败，跳过种子{torrent.name}")
            return None
        torrent_fetch = TorrentFetch(
            torrent.site, site_config.cookie, site_config.headers)
        torrent_link = torrent_fetch.parse_torrent_link(torrent.id)
        if not torrent_link:
            logger.error(f"获取种子下载链接失败，跳过种子{torrent.name}")
            return None
        torrent_content = torrent_fetch.download_torrent_content(torrent_link)
        if not torrent_content:
            logger.error(f"下载种子内容失败，跳过种子{torrent.name}")
            return None
        torrent_rename = f'{torrent.name}__meta.{torrent.site}.{torrent.id}.endTime.{torrent.free_end_time.strftime("%Y-%m-%d-%H:%M:%S")}'
        return torrent_content, torrent_rename

    def add_brush_torrent(self, torrents: List[Torrent]):

        for torrent in torrents:
            site_config = self._get_site_config(torrent.site)
            if not site_config:
                logger.error(f"获取站点{torrent.site}配置失败，跳过种子{torrent.name}")
                continue
            
            logger.info(f"正在处理种子: {torrent.name} (站点:{torrent.site}, ID:{torrent.id})")
            torrent_fetch = TorrentFetch(
                torrent.site, site_config.cookie, site_config.headers)
            torrent_link = torrent_fetch.parse_torrent_link(torrent.id)
            if not torrent_link:
                logger.error(f"获取种子下载链接失败，跳过种子{torrent.name}")
                continue
            torrent_rename = f'{torrent.name}__meta.{torrent.site}.{torrent.id}.endTime.{torrent.free_end_time.strftime("%Y-%m-%d-%H:%M:%S")}'
            torrent_content = torrent_fetch.download_torrent_content(torrent_link)
            if not torrent_content:
                logger.error(f"下载种子内容失败，跳过种子{torrent.name}")
                continue
            
            res = self._qb.download_torrent_url(torrent_content, torrent_rename)
            if res:
                logger.info(f"成功添加种子到QB: {torrent.name} (大小:{torrent.size/1024/1024:.2f}MB)")
                self._set_brushed(torrent)
            else:
                logger.error(f"添加种子到QB失败: {torrent.name}")

            # return res

    def brush(self)->int:
        """
        刷流入口,返回添加种子的个数
        """
        if self._config.seedbox.enabled:
            return self.brush_seedbox()

        logger.info(f"刷流任务开始...")
        # 检查当前qb下载器的剩余空间
        if self.qb_free_space_size < self._config.brush.min_disk_space:
            logger.info(f"qb剩余空间不足，停止刷流，当前剩余空间为:{self.qb_free_space_size/1024/1024/1024:.2f}GB")
            return 0

        # 检查过去一段时间内，qb的下载速度是否超过配置
        if self.last_cycle_max_dlspeed > self._config.brush.expect_download_speed:
            logger.info(f"qb下载速度超过配置，停止刷流, 过去一段时间内，qb的最大下载速度为:{self.last_cycle_max_dlspeed/1024/1024:.2f}MB/s")
            return 0

        # 检查过去一段时间内，qb的上传速度是否超过配置
        if self.last_cycle_average_upspeed > self._config.brush.expect_upload_speed:
            logger.info(f"qb上传速度已达到期望值，停止刷流, 过去一段时间内，qb的平均上传速度为:{self.last_cycle_average_upspeed/1024/1024:.2f}MB/s")
            return 0

        # 检查当前刷流任务个数, 同时计算出还需要添加的刷流任务数
        uncompleted_count = self.uncompleted_count
        if uncompleted_count >= self._config.brush.max_downloading_torrents:
            logger.info(f"qb中刷流任务数已达到配置上限({self._config.brush.max_downloading_torrents})，停止刷流")
            return 0
        need_add_count = self._config.brush.max_downloading_torrents - uncompleted_count
        logger.info(f"qb中刷流任务数:{uncompleted_count}, 还需要添加的种子数:{need_add_count}")

        # 从种子库中取出评分较高的种子添加至QB中进行刷流
        torrents = self.get_brush_torrent(need_add_count)
        logger.info(f"从种子库中获取到{len(torrents)}个待添加种子，开始添加到QB中...")
        self.add_brush_torrent(torrents)

        logger.info(f"刷流任务完成，本次成功添加{len(torrents)}个新种子")
        return len(torrents)

    def _park_reason(self, torrent: QBitorrentTorrent, now: datetime) -> Optional[str]:
        seedbox = self._config.seedbox
        if not torrent.completed and torrent.state in ("stoppedDL", "pausedDL"):
            return "已手动暂停"
        if is_slow_download(
            torrent.completed, torrent.progress, torrent.added_time, now,
            seedbox.slow_download_hours, seedbox.slow_download_min_progress,
        ):
            return (f"添加超过{seedbox.slow_download_hours:g}小时，"
                    f"进度不足{seedbox.slow_download_min_progress:.0%}")
        if self._is_stalled(torrent, now):
            return f"已{seedbox.download_stall_hours:g}小时没有下载速度"
        return None

    def _is_parked(self, torrent: QBitorrentTorrent, now: datetime) -> bool:
        return self._park_reason(torrent, now) is not None

    def _is_stalled(self, torrent: QBitorrentTorrent, now: datetime) -> bool:
        if torrent.completed or torrent.dlspeed > 0:
            return False
        stall_window = timedelta(hours=self._config.seedbox.download_stall_hours)
        if not torrent.added_time or now - torrent.added_time < stall_window:
            return False
        torrent_db = TorrentDB.get_or_none(
            TorrentDB.site == torrent.site, TorrentDB.torrent_id == torrent.torrent_id)
        if not torrent_db:
            return False
        window_start = now - stall_window
        covered = BrushTorrent.select().where(
            (BrushTorrent.torrent == torrent_db)
            & (BrushTorrent.created_time <= window_start + timedelta(minutes=15))
        ).exists()
        if not covered:
            return False
        recently_downloaded = BrushTorrent.select().where(
            (BrushTorrent.torrent == torrent_db)
            & (BrushTorrent.created_time > window_start)
            & (BrushTorrent.dlspeed > 0)
        ).exists()
        return not recently_downloaded

    def seedbox_overview(self) -> dict:
        now = datetime.now()
        rule = self._retention_rule()
        parsed = {torrent.hash: torrent for torrent in self._qb.torrents}
        items = []
        for raw in self._qb.raw_torrents():
            torrent = parsed.get(raw.get('hash'))
            item = {
                "hash": raw.get('hash'),
                "name": raw.get('name', '').split('__meta.')[0],
                "state": raw.get('state', ''),
                "progress": raw.get('progress') or 0,
                "size": raw.get('size') or 0,
                "uploaded": raw.get('uploaded') or 0,
                "downloaded": raw.get('downloaded') or 0,
                "ratio": raw.get('ratio') or 0,
                "upspeed": raw.get('upspeed') or 0,
                "dlspeed": raw.get('dlspeed') or 0,
                "seeders": raw.get('num_seeds') or 0,
                "seeders_total": raw.get('num_complete') or 0,
                "leechers": raw.get('num_leechs') or 0,
                "leechers_total": raw.get('num_incomplete') or 0,
                "added_time": datetime.fromtimestamp(raw['added_on']).strftime("%Y-%m-%d %H:%M") if raw.get('added_on') else "",
                "free_end_time": torrent.free_end_time.strftime("%Y-%m-%d %H:%M") if torrent else "",
                "site": torrent.site if torrent else "",
                "torrent_id": torrent.torrent_id if torrent else "",
                "stage": "unknown",
                "stage_text": "",
                "keep_text": "",
                "tier": None,
            }
            if torrent:
                park_reason = self._park_reason(torrent, now)
                if torrent.completed:
                    item["stage"], item["stage_text"] = "seeding", "做种中"
                elif park_reason:
                    item["stage"], item["stage_text"] = "parked", f"挂起：{park_reason}"
                else:
                    item["stage"], item["stage_text"] = "downloading", "下载中（占用下载名额）"
                state = self._seedbox_state(torrent, now)
                decision = eviction_decision(state, now, rule) if (torrent.completed or park_reason) else None
                if decision:
                    item["tier"] = decision.tier
                    item["keep_text"] = f"空间不足时可释放（第{decision.tier}级）：{decision.reason}"
                elif torrent.completed or park_reason:
                    item["keep_text"] = "保留做种" if torrent.completed else "保留，继续下载和做种"
                else:
                    item["keep_text"] = "下载中不会删除"
            items.append(item)
        items.sort(key=lambda item: item["added_time"], reverse=True)
        return {
            "torrents": items,
            "max_downloading": self._config.brush.max_downloading_torrents,
            "max_total": self._config.seedbox.max_total_torrents,
        }

    def _seedbox_state(self, torrent: QBitorrentTorrent, now: datetime) -> SeedboxTorrentState:
        return SeedboxTorrentState(
            hash=torrent.hash,
            name=torrent.name,
            disk_bytes=torrent.disk_bytes,
            downloaded=torrent.dl_total_size,
            uploaded=torrent.up_total_size,
            completed=torrent.completed,
            parked=self._is_parked(torrent, now),
            added_time=torrent.added_time or now,
            last_activity_time=torrent.last_activity_time,
        )

    def _retention_rule(self) -> RetentionRule:
        seedbox = self._config.seedbox
        return RetentionRule(
            target_ratio=seedbox.target_ratio,
            high_ratio=seedbox.high_ratio,
            base_ratio=seedbox.base_ratio,
            high_ratio_idle_hours=seedbox.high_ratio_idle_hours,
            base_ratio_idle_hours=seedbox.base_ratio_idle_hours,
            low_ratio_idle_hours=seedbox.low_ratio_idle_hours,
        )

    def get_seedbox_candidates(self, now: datetime, exclude_keys: set) -> List[Torrent]:
        seedbox = self._config.seedbox
        rows = TorrentDB.select().where(
            (TorrentDB.brushed == False)
            & (TorrentDB.free_end_time > now + timedelta(hours=seedbox.min_free_remaining_hours))
            & (TorrentDB.published_time >= now - timedelta(hours=seedbox.max_age_hours))
            & (TorrentDB.seeders >= seedbox.min_seeders)
            & (TorrentDB.leechers >= seedbox.min_leechers)
            & (TorrentDB.leechers >= TorrentDB.seeders * seedbox.min_leecher_seeder_ratio)
            & (TorrentDB.size > 0)
            & (TorrentDB.size <= self._config.brush.torrent_max_size)
        )
        torrents = {}
        for row in rows:
            if f"{row.site}.{row.torrent_id}" in exclude_keys:
                continue
            torrents[str(row.torrent_id)] = Torrent(
                id=row.torrent_id,
                leechers=row.leechers,
                name=row.name,
                seeders=row.seeders,
                created_time=row.published_time,
                free_end_time=row.free_end_time,
                size=row.size,
                site=row.site,
                times_completed=row.times_completed,
            )
        ranked = rank_candidates([
            SeedboxCandidate(
                torrent_id=key,
                size=torrent.size,
                seeders=torrent.seeders,
                leechers=torrent.leechers,
                published_time=torrent.created_time,
                free_end_time=torrent.free_end_time,
            )
            for key, torrent in torrents.items()
        ], now)
        return [torrents[candidate.torrent_id] for candidate in ranked]

    def _seedbox_context(self, now: datetime) -> dict:
        qb_torrents = self._qb.torrents
        states = [self._seedbox_state(torrent, now) for torrent in qb_torrents]
        return {
            "qb_torrents": qb_torrents,
            "states": states,
            "active_count": len([state for state in states if not state.completed and not state.parked]),
            "parked_count": len([state for state in states if state.parked]),
            "decisions": eviction_order(states, now, self._retention_rule()),
            "free_space": self.qb_free_space_size,
            "exclude_keys": {f"{torrent.site}.{torrent.torrent_id}" for torrent in qb_torrents},
        }

    def _seedbox_blockers(self, context: dict) -> List[str]:
        brush = self._config.brush
        blockers = []
        if context["active_count"] >= brush.max_downloading_torrents:
            blockers.append(f"正在下载的任务数已达到上限({brush.max_downloading_torrents})")
        max_dlspeed = self.last_cycle_max_dlspeed
        if max_dlspeed > brush.expect_download_speed:
            blockers.append(f"过去一段时间内最大下载速度{max_dlspeed/1024/1024:.2f}MB/s，超过配置")
        average_upspeed = self.last_cycle_average_upspeed
        if average_upspeed > brush.expect_upload_speed:
            blockers.append(f"过去一段时间内平均上传速度{average_upspeed/1024/1024:.2f}MB/s，已达到期望值")
        return blockers

    def _plan_seedbox_candidate(self, candidate: Torrent, context: dict):
        required_space = max(candidate.size + self._config.brush.min_disk_space - context["free_space"], 0)
        required_count = max(len(context["states"]) + 1 - self._config.seedbox.max_total_torrents, 0)
        if required_space <= 0 and required_count <= 0:
            return []
        return plan_evictions(context["decisions"], required_space, required_count)

    def _add_seedbox_candidate(self, candidate: Torrent, evictions: list, now: datetime, source: str) -> Optional[str]:
        prepared = self._prepare_torrent(candidate)
        if not prepared:
            return "获取种子文件失败"
        torrent_content, torrent_rename = prepared

        for decision in evictions:
            logger.info(
                f"为新种腾出空间，删除种子:{decision.torrent.name}，原因:{decision.reason}，"
                f"占用:{decision.torrent.disk_bytes/1024/1024/1024:.2f}GB")
            self._qb.delete_torrent(decision.torrent.hash)

        added = self._qb.download_torrent_url(
            torrent_content, torrent_rename, upload_limit=self._config.seedbox.per_torrent_upload_limit)
        if not added:
            logger.error(f"添加种子到QB失败: {candidate.name}")
            return "添加种子到下载器失败"
        self._set_brushed(candidate)
        age_hours = (now - candidate.created_time).total_seconds() / 3600
        logger.info(
            f"{source}成功添加FREE新种: {candidate.name}，发布{age_hours:.1f}小时，"
            f"做种:{candidate.seeders}，下载:{candidate.leechers}，大小:{candidate.size/1024/1024/1024:.2f}GB")
        return None

    def brush_seedbox(self) -> int:
        logger.info("盒子模式刷流任务开始...")
        now = datetime.now()
        context = self._seedbox_context(now)
        logger.info(
            f"当前刷流任务:{len(context['states'])}个，正在下载:{context['active_count']}个，"
            f"慢速或停滞挂起:{context['parked_count']}个")

        blockers = self._seedbox_blockers(context)
        if blockers:
            logger.info(f"{blockers[0]}，本轮不添加")
            return 0

        candidates = self.get_seedbox_candidates(now, context["exclude_keys"])
        if not candidates:
            logger.info("没有符合条件的FREE新种，本轮不添加")
            return 0

        for candidate in candidates:
            evictions = self._plan_seedbox_candidate(candidate, context)
            if evictions is None:
                continue
            error = self._add_seedbox_candidate(candidate, evictions, now, "自动")
            if error == "获取种子文件失败":
                continue
            return 0 if error else 1

        logger.info("有候选FREE新种，但当前磁盘空间或任务数不足，且现有种子都未达到可释放条件，继续挂种")
        return 0

    def seedbox_preview(self, limit: int = 20) -> dict:
        now = datetime.now()
        context = self._seedbox_context(now)
        candidates = self.get_seedbox_candidates(now, context["exclude_keys"])
        items = []
        recommended = None
        for rank, candidate in enumerate(candidates[:limit], start=1):
            evictions = self._plan_seedbox_candidate(candidate, context)
            addable = evictions is not None
            if addable and recommended is None:
                recommended = f"{candidate.site}.{candidate.id}"
            items.append({
                "key": f"{candidate.site}.{candidate.id}",
                "site": candidate.site,
                "torrent_id": candidate.id,
                "rank": rank,
                "name": candidate.name,
                "size": candidate.size,
                "seeders": candidate.seeders,
                "leechers": candidate.leechers,
                "age_hours": round((now - candidate.created_time).total_seconds() / 3600, 1),
                "published_time": candidate.created_time.strftime("%Y-%m-%d %H:%M"),
                "free_end_time": candidate.free_end_time.strftime("%Y-%m-%d %H:%M"),
                "addable": addable,
                "note": "" if addable else "空间或任务数不足，且现有种子都不满足释放条件",
                "evictions": [
                    {
                        "name": decision.torrent.name.split("__meta.")[0],
                        "reason": decision.reason,
                        "tier": decision.tier,
                        "size": decision.torrent.disk_bytes,
                    }
                    for decision in (evictions or [])
                ],
            })
        seedbox = self._config.seedbox
        return {
            "checked_at": now.strftime("%Y-%m-%d %H:%M:%S"),
            "blockers": self._seedbox_blockers(context),
            "active_count": context["active_count"],
            "total_count": len(context["states"]),
            "free_space": context["free_space"],
            "candidate_count": len(candidates),
            "recommended": recommended,
            "rules": {
                "max_age_hours": seedbox.max_age_hours,
                "min_seeders": seedbox.min_seeders,
                "min_leechers": seedbox.min_leechers,
                "min_leecher_seeder_ratio": seedbox.min_leecher_seeder_ratio,
                "min_free_remaining_hours": seedbox.min_free_remaining_hours,
                "torrent_max_size": self._config.brush.torrent_max_size,
            },
            "candidates": items,
        }

    def seedbox_manual_add(self, site: str, torrent_id: str) -> dict:
        now = datetime.now()
        context = self._seedbox_context(now)
        candidates = self.get_seedbox_candidates(now, context["exclude_keys"])
        candidate = next(
            (item for item in candidates if item.site == site and str(item.id) == str(torrent_id)), None)
        if not candidate:
            return {"ok": False, "error": "该种子已不符合条件（可能已添加、FREE 将结束或做种人数变化），请重新检查"}
        evictions = self._plan_seedbox_candidate(candidate, context)
        if evictions is None:
            return {"ok": False, "error": "空间或任务数不足，且现有种子都不满足释放条件"}
        error = self._add_seedbox_candidate(candidate, evictions, now, "手动")
        if error:
            return {"ok": False, "error": error}
        return {
            "ok": True,
            "name": candidate.name,
            "evicted": [decision.torrent.name.split("__meta.")[0] for decision in evictions],
        }


# 单独的 VACUUM 任务：原本每分钟在 clean_long_time_no_activate 里执行，
# 改为每 7 天调度一次，避免对 SSD 造成高频整库重写。
def vacuum_database():
    logger.info("开始对数据库进行 VACUUM 瘦身（每 7 天一次）...")
    database.execute_sql('VACUUM;')
    logger.info("VACUUM 完成")
