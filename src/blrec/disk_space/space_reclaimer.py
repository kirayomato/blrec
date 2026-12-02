import asyncio
import glob
import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePath
from typing import Dict, Iterable, List, Literal, Optional, Tuple

from loguru import logger
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_none

from ..path import (
    extra_metadata_path,
    ffmpeg_metadata_path,
    playlist_path,
    record_metadata_path,
)
from ..utils.mixins import SwitchableMixin
from .helpers import delete_file, get_video_resolution_and_duration, is_space_enough
from .space_monitor import DiskUsage, SpaceEventListener, SpaceMonitor

__all__ = 'SpaceReclaimer', 'space_reclaimers'

_instances: List['SpaceReclaimer'] = []

# 文件被保留的原因，None 表示可以删除
_KeepReason = Literal['sidecar', 'probe_failed', 'portrait']


def space_reclaimers() -> Iterable['SpaceReclaimer']:
    return tuple(_instances)


def _video_of_sidecar(path: str) -> Optional[str]:
    """附属文件对应的主录像，主录像还在时附属文件不该被单独删除。"""

    # 顺序要紧：.flv.meta.json 也以 .meta.json 结尾，必须先匹配前者
    for suffix, video_suffix in (
        ('.flv.meta.json', '.flv'),
        ('.flv.meta', '.flv'),
        ('.meta.json', '.m4s'),
        ('.m3u8', '.m4s'),
    ):
        if path.endswith(suffix):
            return path[: -len(suffix)] + video_suffix
    return None


def _sidecars_of_video(video_path: str) -> List[str]:
    """主录像的附属文件，删录像时一起删。"""

    suffix = PurePath(video_path).suffix
    if suffix == '.flv':
        return [ffmpeg_metadata_path(video_path), extra_metadata_path(video_path)]
    if suffix == '.m4s':
        return [playlist_path(video_path), record_metadata_path(video_path)]
    return []


@dataclass
class _RoomLimit:
    """单个房间的录像保存限额。"""

    max_keep_days: int
    max_keep_size: int  # bytes
    path_template: str


class SpaceReclaimer(SpaceEventListener, SwitchableMixin):
    _SUFFIX_SET = frozenset(
        ('.flv', '.mp4', '.ts', '.m4s', '.m3u8', '.json', '.meta', '.jpg', '.png')
    )
    _VIDEO_SUFFIX_SET = frozenset(('.flv', '.mp4', '.ts', '.m4s'))

    # 竖屏且码率低于该值的录像体积不大，删掉腾不出多少空间，跳过不删
    _VIDEO_BITRATE_THRESHOLD = 1500  # kbps

    def __init__(
        self,
        space_monitor: SpaceMonitor,
        path: str,
        *,
        rec_ttl: int = 60 * 60 * 24,
        recycle_records: bool = False,
    ) -> None:
        super().__init__()
        _instances.append(self)
        self._space_monitor = space_monitor
        self.path = path
        if value := os.environ.get('BLREC_REC_TTL'):
            try:
                rec_ttl = int(value)
            except Exception as exc:
                logger.warning(repr(exc))
        self.rec_ttl = rec_ttl
        self.recycle_records = recycle_records
        self._room_limits: Dict[int, _RoomLimit] = {}

    @property
    def min_ttl(self) -> int:
        """冷静期下限，体积清理也用它判断哪些文件算新写入。"""

        return min(60 * 60, self.rec_ttl)

    async def on_space_no_enough(
        self, path: str, threshold: int, disk_usage: DiskUsage
    ) -> None:
        await self.free_space(threshold)

    async def on_poll(self) -> None:
        deleted = False
        for room_id, limit in tuple(self._room_limits.items()):
            try:
                if await self._enforce_room_limit(room_id, limit):
                    deleted = True
            except Exception as exc:
                logger.warning(
                    f'Failed to enforce room limit of room {room_id}: {repr(exc)}'
                )
        if deleted:
            # 限额清理也可能把房间目录删空，收尾一并扫掉
            try:
                await self._remove_empty_dirs()
            except Exception as exc:
                logger.warning(f'Failed to remove empty directories: {repr(exc)}')

    def set_room_limit(
        self,
        room_id: int,
        *,
        max_keep_days: int = 0,
        max_keep_size: int = 0,
        path_template: str = '',
    ) -> None:
        """登记房间的保存限额，两项都为 0 时不做限额清理。"""

        if max_keep_days <= 0 and max_keep_size <= 0:
            self._room_limits.pop(room_id, None)
            return
        self._room_limits[room_id] = _RoomLimit(
            max_keep_days=max_keep_days,
            max_keep_size=max_keep_size,
            path_template=path_template,
        )

    def remove_room_limit(self, room_id: int) -> None:
        self._room_limits.pop(room_id, None)

    def clear_room_limits(self) -> None:
        self._room_limits.clear()

    def _do_enable(self) -> None:
        self._space_monitor.add_listener(self)
        logger.debug('Enabled space reclaimer')

    def _do_disable(self) -> None:
        self._space_monitor.remove_listener(self)
        logger.debug('Disabled space reclaimer')

    async def free_space(self, size: int) -> bool:
        if is_space_enough(self.path, size):
            return True
        if self.recycle_records and not os.environ.get('BLREC_DANMAKU_ONLY'):
            if await self._free_space_from_records(size):
                return True
        return False

    async def _free_space_from_records(self, size: int) -> bool:
        logger.info('Free space from records ...')
        ttl = self.rec_ttl
        # 冷静期最多压缩到 1 小时，避免删到太新的录像；
        # rec_ttl 本身配得更短时以它为准，否则一轮都进不去、记录清理会彻底失效。
        min_ttl = self.min_ttl
        # 缓存保留原因，兼作已探测标记；兜底放弃竖屏保留时无需重新探测
        keep_reasons: Dict[str, Optional[_KeepReason]] = {}
        try:
            while not is_space_enough(self.path, size):
                if ttl < min_ttl:
                    if await self._free_space_from_portrait(size, keep_reasons):
                        return True
                    logger.warning(f'Unable to free {size} bytes from records')
                    return False
                ts = datetime.now().timestamp() - ttl
                for path in await self._get_record_file_paths(ts):
                    if path in keep_reasons:
                        continue
                    # 探测要跑 ffprobe，代价高，所以逐个按需进行，够空间就停
                    reason = await self._keep_reason(path)
                    keep_reasons[path] = reason
                    if reason is not None:
                        continue
                    await self._delete_record(path)
                    if is_space_enough(self.path, size):
                        break
                ttl /= 2
            return True
        finally:
            # 录像删掉后房间目录会空掉，趁释放空间一并清掉
            await self._remove_empty_dirs()

    async def _free_space_from_portrait(
        self, size: int, keep_reasons: Dict[str, Optional[_KeepReason]]
    ) -> bool:
        """冷静期内腾不出空间时，放弃竖屏保留，删掉此前保留下来的竖屏录像。"""

        portrait_paths = [
            path for path, reason in keep_reasons.items() if reason == 'portrait'
        ]
        if not portrait_paths:
            return False

        logger.warning(f'Unable to free {size} bytes, deleting portrait records ...')
        for path in portrait_paths:
            await self._delete_record(path)
            if is_space_enough(self.path, size):
                return True
        return False

    async def _remove_empty_dirs(self) -> None:
        """清掉输出目录下残留的空目录，输出目录本身不动。"""

        root = os.path.normpath(self.path)

        def _remove() -> None:
            try:
                entries = [
                    entry.path
                    for entry in os.scandir(root)
                    if entry.is_dir(follow_symlinks=False)
                ]
            except OSError as e:
                logger.warning(f'Failed to scan {root!r}, due to: {repr(e)}')
                return
            for entry_path in entries:
                # 自底向上遍历，子目录清掉后父目录才可能变空
                for dirpath, _dirnames, _filenames in os.walk(
                    entry_path, topdown=False
                ):
                    try:
                        os.rmdir(dirpath)
                    except OSError:
                        # 非空或没权限，保留
                        continue
                    logger.debug(f'Removed empty directory {dirpath!r}')

        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, _remove)

    async def _keep_reason(self, path: str) -> Optional[_KeepReason]:
        """返回文件保留的原因，None 表示可以删除。"""

        video_path = _video_of_sidecar(path)
        if video_path is not None and os.path.isfile(video_path):
            return 'sidecar'

        if PurePath(path).suffix not in self._VIDEO_SUFFIX_SET:
            return None

        return await self._video_keep_reason(path)

    async def _video_keep_reason(self, path: str) -> Optional[_KeepReason]:
        """竖屏录像保留不删，探测不出结果时也保留。"""

        info = await get_video_resolution_and_duration(path)
        if info is None:
            logger.warning(f'Failed to probe {path!r}, keep it instead')
            return 'probe_failed'

        width, height, duration = info
        if duration <= 0:
            return 'probe_failed'

        try:
            bitrate = os.path.getsize(path) * 8 / duration / 1000
        except OSError as e:
            logger.warning(f'Failed to get size of {path!r}: {repr(e)}')
            return 'probe_failed'

        if height > width and bitrate < self._VIDEO_BITRATE_THRESHOLD:
            logger.info(f'Keep {path!r}, portrait {width}x{height}, {bitrate:.0f}kbps')
            return 'portrait'

        return None

    async def _delete_record(self, path: str) -> None:
        """删除录像，其附属文件跟随一起删除。"""

        # 附属文件可能已随主录像删掉，或已被同轮的其它条目处理过
        if not os.path.isfile(path):
            return

        await delete_file(path)
        for sidecar in _sidecars_of_video(path):
            if os.path.isfile(sidecar):
                await delete_file(sidecar, 'DEBUG')

    async def _enforce_room_limit(self, room_id: int, limit: _RoomLimit) -> bool:
        """按房间限额清理录像，先删超过天数的，再删到体积上限内。

        返回本房间是否有录像被删除。
        """

        pattern = self._room_file_pattern(room_id, limit.path_template)
        if pattern is None:
            return False

        keep_cache: Dict[str, Optional[_KeepReason]] = {}
        deleted = False

        async def keep_reason(path: str) -> Optional[_KeepReason]:
            if path not in keep_cache:
                keep_cache[path] = await self._keep_reason(path)
            return keep_cache[path]

        async def delete_for_size(path: str, *, portrait: bool = False) -> int:
            freed = self._file_size(path)
            for sidecar in _sidecars_of_video(path):
                if os.path.isfile(sidecar):
                    freed += self._file_size(sidecar)
            if portrait:
                logger.warning(
                    f'Delete portrait {path!r} exceeding keep size of room {room_id}'
                )
            else:
                logger.info(f'Delete {path!r} exceeding keep size of room {room_id}')
            await self._delete_record(path)
            return freed

        now = datetime.now().timestamp()

        if limit.max_keep_days > 0:
            cutoff = now - limit.max_keep_days * 24 * 60 * 60
            for path in await self._get_room_file_paths(pattern):
                try:
                    stat = os.stat(path)
                except OSError:
                    continue
                # 按 mtime 升序排列，mtime 还没过期后面的都不会过期
                if stat.st_mtime >= cutoff:
                    break
                if stat.st_atime >= cutoff:
                    continue
                if await keep_reason(path) is not None:
                    continue
                logger.info(f'Delete {path!r} exceeding keep days of room {room_id}')
                await self._delete_record(path)
                deleted = True

        if limit.max_keep_size > 0:
            paths = await self._get_room_file_paths(pattern)
            total_size = sum(map(self._file_size, paths))
            portrait_paths: List[str] = []
            for path in paths:
                if total_size <= limit.max_keep_size:
                    break
                try:
                    stat = os.stat(path)
                except OSError:
                    continue
                if now - stat.st_mtime < self.min_ttl:
                    continue
                reason = await keep_reason(path)
                if reason == 'portrait':
                    portrait_paths.append(path)
                    continue
                if reason is not None:
                    continue
                total_size -= await delete_for_size(path)
                deleted = True

            # 体积仍超限时放弃竖屏保留
            for path in portrait_paths:
                if total_size <= limit.max_keep_size:
                    break
                total_size -= await delete_for_size(path, portrait=True)
                deleted = True

        return deleted

    @staticmethod
    def _file_size(path: str) -> int:
        try:
            return os.path.getsize(path)
        except OSError:
            return 0

    def _room_file_pattern(self, room_id: int, path_template: str) -> Optional[str]:
        """把路径模板转成该房间文件的 glob 模式，除 roomid 外的占位符换成 *。"""

        # 模板不含 roomid 时无法区分房间，清理会误伤其它房间的文件
        if not path_template or '{roomid}' not in path_template:
            return None

        segments: List[str] = []
        for part in re.split(r'(\{[^{}]+\})', path_template):
            if part.startswith('{') and part.endswith('}'):
                key = part[1:-1]
                segments.append(str(room_id) if key == 'roomid' else '*')
            else:
                # 模板字面量里的 glob 元字符按字面匹配
                segments.append(glob.escape(part))
        pattern = os.path.join(self.path, ''.join(segments))
        return os.path.normpath(pattern) + '.*'

    @retry(
        retry=retry_if_exception_type(OSError),
        wait=wait_none(),
        stop=stop_after_attempt(3),
    )
    async def _get_room_file_paths(self, pattern: str) -> List[str]:
        return await self._get_file_paths(pattern)

    @retry(
        retry=retry_if_exception_type(OSError),
        wait=wait_none(),
        stop=stop_after_attempt(3),
    )
    async def _get_record_file_paths(self, ts: float) -> List[str]:
        glob_path = os.path.join(self.path, '**', '*.*')
        return await self._get_file_paths(glob_path, ts)

    async def _get_file_paths(
        self, glob_path: str, ts: Optional[float] = None
    ) -> List[str]:
        def _collect() -> List[str]:
            # 每个文件只 stat 一次，过滤和排序共用同一份结果
            entries: List[Tuple[str, float, float]] = []
            for raw_path in glob.iglob(glob_path, recursive=True):
                path = Path(raw_path)
                if path.suffix not in self._SUFFIX_SET:
                    continue
                try:
                    stat = path.stat()
                except OSError:
                    # 遍历期间文件被删除或重命名，跳过
                    continue
                if ts is not None and not (stat.st_mtime < ts and stat.st_atime < ts):
                    continue
                entries.append((str(path), stat.st_mtime, stat.st_atime))
            entries.sort(key=lambda entry: (entry[1], entry[2]))
            return [entry[0] for entry in entries]

        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, _collect)
