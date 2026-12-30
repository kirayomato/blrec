import asyncio
import os
import time
from collections import deque
from contextlib import suppress
from pathlib import PurePath
from typing import Dict, Iterator, List, Optional, Tuple

from blrec.bili.danmaku_client import DanmakuClient
from blrec.bili.api import BASE_HEADERS
from blrec.bili.live import Live
from blrec.bili.live_monitor import LiveMonitor
from blrec.bili.models import RoomInfo, UserInfo
from blrec.bili.typing import QualityNumber, StreamFormat
from blrec.core import Recorder
from blrec.core.cover_downloader import CoverSaveStrategy
from blrec.core.typing import MetaData
from blrec.event.event_submitters import (
    LiveEventSubmitter,
    PostprocessorEventSubmitter,
    RecorderEventSubmitter,
)
from blrec.flv.metadata_injection import InjectingProgress
from blrec.flv.operators import StreamProfile
from blrec.postprocess import DeleteStrategy, Postprocessor, PostprocessorStatus
from blrec.postprocess.helpers import probe_video_duration
from blrec.postprocess.remux import RemuxingProgress
from blrec.setting.typing import RecordingMode
from blrec.utils.string import parse_recording_time
from blrec.bili.live_monitor import LiveEventListener
from loguru import logger

from .models import (
    DanmakuFileDetail,
    DanmukuFileStatus,
    RunningStatus,
    TaskStatus,
    TaskStatusHistory,
    VideoFileDetail,
    VideoFileStatus,
)

__all__ = ('RecordTask',)


class RecordTask(LiveEventListener):
    def __init__(
        self,
        room_id: int,
        *,
        out_dir: str = '',
        path_template: str = '',
        cookie: str = '',
        user_agent: str = '',
        remux_to_mp4: bool = False,
        inject_extra_metadata: bool = False,
        delete_source: DeleteStrategy = DeleteStrategy.AUTO,
        auto_record_radio=True,
    ) -> None:
        super().__init__()

        self._live = Live(room_id, user_agent, cookie)

        self._room_id = room_id
        self._out_dir = out_dir
        self._path_template = path_template
        self._cookie = cookie
        self._user_agent = user_agent
        self._remux_to_mp4 = remux_to_mp4
        self._inject_extra_metadata = inject_extra_metadata
        self._delete_source = delete_source

        self._ready = False
        self._monitor_enabled: bool = False
        self._recorder_enabled: bool = False
        self._temp_start: bool = 0
        self._logger_context = {'room_id': self._live.room_id}
        self._logger = logger.bind(**self._logger_context)
        self._auto_record_radio = auto_record_radio
        self._real_headers: Dict[str, str] = self._build_real_headers()

        # 状态历史采样：每 10 秒记录一次，保留本场录制全量（下一场开始录制时清空），供前端曲线回放
        self._history_interval = 10.0
        self._history: deque = deque()
        self._history_recording = False
        self._history_thread: Optional[asyncio.Task] = None
        self._history_stop_event = asyncio.Event()

        # 文件详情里的时长/条数只在文件不再写入后探测一次，避免每秒轮询重复读取
        self._video_info_cache: Dict[
            str, Tuple[Optional[float], Optional[float], Optional[float]]
        ] = {}
        self._danmu_count_cache: Dict[str, Optional[int]] = {}

    def _build_real_headers(self) -> Dict[str, str]:
        return {
            **BASE_HEADERS,
            'Referer': f'https://live.bilibili.com/{self._room_id}',
            'User-Agent': self._user_agent,
            'Cookie': self._cookie,
        }

    @property
    def ready(self) -> bool:
        return self._ready

    @property
    def room_info(self) -> RoomInfo:
        return self._live.room_info

    @property
    def user_info(self) -> UserInfo:
        return self._live.user_info

    @property
    def running_status(self) -> RunningStatus:
        if not self._monitor_enabled and not self._recorder_enabled:
            return RunningStatus.STOPPED
        elif self._recorder.recording:
            return RunningStatus.RECORDING
        elif self._postprocessor.status == PostprocessorStatus.REMUXING:
            return RunningStatus.REMUXING
        elif self._postprocessor.status == PostprocessorStatus.INJECTING:
            return RunningStatus.INJECTING
        else:
            return RunningStatus.WAITING

    @property
    def monitor_enabled(self) -> bool:
        return self._monitor_enabled

    @property
    def recorder_enabled(self) -> bool:
        return self._recorder_enabled

    @property
    def status(self) -> TaskStatus:
        return TaskStatus(
            monitor_enabled=self.monitor_enabled,
            recorder_enabled=self.recorder_enabled,
            running_status=self.running_status,
            stream_url=self._recorder.stream_url,
            stream_host=self._recorder.stream_host,
            dl_total=self._recorder.dl_total,
            dl_rate=self._recorder.dl_rate,
            rec_elapsed=self._recorder.rec_elapsed,
            rec_total=self._recorder.rec_total,
            rec_rate=self._recorder.rec_rate,
            danmu_total=self._recorder.danmu_total,
            danmu_rate=self._recorder.danmu_rate,
            real_stream_format=self._recorder.real_stream_format,
            real_quality_number=self._recorder.real_quality_number,
            rec_lag=self._recorder.rec_lag,
            media_rate=self._recorder.media_rate,
            recording_path=self.recording_path,
            postprocessor_status=self._postprocessor.status,
            postprocessing_path=self._postprocessor.postprocessing_path,
            postprocessing_progress=(self._postprocessor.postprocessing_progress),
            lag_restart_times=self._recorder.lag_restart_times,
            room_warning=self._live.room_warning,
        )

    @property
    def history(self) -> List[TaskStatusHistory]:
        """本场录制的状态历史采样点，按时间升序"""
        return list(self._history)

    async def _start_history_sampling(self) -> None:
        if self._history_thread is not None:
            return
        self._history_stop_event.clear()
        self._history_thread = asyncio.create_task(self._history_sampling_loop())

    async def _stop_history_sampling(self) -> None:
        if self._history_thread is None:
            return
        self._history_stop_event.set()
        task, self._history_thread = self._history_thread, None
        with suppress(asyncio.CancelledError):
            await task

    async def _history_sampling_loop(self) -> None:
        while not self._history_stop_event.is_set():
            try:
                await asyncio.wait_for(
                    self._history_stop_event.wait(), timeout=self._history_interval
                )
                break  # stop event set
            except asyncio.TimeoutError:
                pass
            try:
                self._record_history_sample()
            except Exception as e:
                self._logger.warning(f'Failed to record history sample: {repr(e)}')

    def _record_history_sample(self) -> None:
        recorder = self._recorder
        if not recorder.recording:
            self._history_recording = False
            return
        if not self._history_recording:
            # 录制由停到开视作新一场，清掉上一场历史；下播后保留本场数据
            self._history.clear()
            self._history_recording = True
        self._history.append(
            TaskStatusHistory(
                timestamp=time.time(),
                rec_rate=recorder.rec_rate,
                rec_lag=recorder.rec_lag,
                dl_rate=recorder.dl_rate,
                media_rate=recorder.media_rate,
            )
        )

    def _probe_video_info(
        self, path: str
    ) -> Tuple[Optional[float], Optional[float], Optional[float]]:
        cached = self._video_info_cache.get(path)
        if cached is not None:
            return cached

        times = self._recorder.file_times.get(os.path.splitext(path)[0])
        if times is not None and times[1] is not None:
            start, end = times
            info = (start, end, probe_video_duration(path))
            self._video_info_cache[path] = info
            return info

        duration = probe_video_duration(path)
        start = parse_recording_time(PurePath(path).stem)
        if start is None:
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                mtime = None
            if mtime is not None:
                start = mtime - duration if duration else mtime
        end = start + duration if start is not None and duration is not None else None

        info = (start, end, duration)
        self._video_info_cache[path] = info
        return info

    def _count_danmu(self, path: str) -> Optional[int]:
        if path in self._danmu_count_cache:
            return self._danmu_count_cache[path]

        count = 0
        try:
            with open(path, 'rb') as file:
                for line in file:
                    if b'<d ' in line:
                        count += 1
        except OSError as e:
            self._logger.warning(f'Failed to count danmu in {path!r}: {e!r}')
            result: Optional[int] = None
        else:
            result = count

        self._danmu_count_cache[path] = result
        return result

    @property
    def video_file_details(self) -> Iterator[VideoFileDetail]:
        recording_paths = set(self._recorder.get_recording_files())
        completed_paths = set(self._postprocessor.get_completed_files())

        for path in self._recorder.get_video_files():
            try:
                size = os.path.getsize(path)
                exists = True
            except FileNotFoundError:
                mp4_path = str(PurePath(path).with_suffix('.mp4'))
                try:
                    size = os.path.getsize(mp4_path)
                    exists = True
                    path = mp4_path
                except FileNotFoundError:
                    size = 0
                    exists = False

            if not exists:
                status = VideoFileStatus.MISSING
            elif path in completed_paths:
                status = VideoFileStatus.COMPLETED
            elif path in recording_paths:
                status = VideoFileStatus.RECORDING
            elif path == self._postprocessor.postprocessing_path:
                progress = self._postprocessor.postprocessing_progress
                if isinstance(progress, RemuxingProgress):
                    status = VideoFileStatus.REMUXING
                elif isinstance(progress, InjectingProgress):
                    status = VideoFileStatus.INJECTING
                else:
                    if self._postprocessor.remux_to_mp4:
                        status = VideoFileStatus.REMUXING
                    else:
                        status = VideoFileStatus.INJECTING
            else:
                # disabling recorder by force or stoping task by force
                status = VideoFileStatus.UNKNOWN

            info: Tuple[Optional[float], Optional[float], Optional[float]]
            if not exists or path in recording_paths:
                info = (None, None, None)
            else:
                info = self._probe_video_info(path)
            start, end, duration = info

            yield VideoFileDetail(
                path=path,
                size=size,
                status=status,
                start_time=start,
                end_time=end,
                duration=duration,
            )

    @property
    def danmaku_file_details(self) -> Iterator[DanmakuFileDetail]:
        recording_paths = set(self._recorder.get_recording_files())
        completed_paths = set(self._postprocessor.get_completed_files())

        for path in self._recorder.get_danmaku_files():
            try:
                size = os.path.getsize(path)
                exists = True
            except FileNotFoundError:
                _path = str(PurePath(path).parent.with_suffix('.xml'))
                try:
                    size = os.path.getsize(_path)
                    exists = True
                    path = _path
                except FileNotFoundError:
                    size = 0
                    exists = False

            if not exists:
                status = DanmukuFileStatus.MISSING
            elif path in completed_paths:
                status = DanmukuFileStatus.COMPLETED
            elif path in recording_paths:
                status = DanmukuFileStatus.RECORDING
            else:
                # disabling recorder by force or stoping task by force
                status = DanmukuFileStatus.UNKNOWN

            count = None
            if exists and path not in recording_paths:
                count = self._count_danmu(path)

            yield DanmakuFileDetail(
                path=path, size=size, status=status, danmu_count=count
            )

    @property
    def base_api_urls(self) -> List[str]:
        return self._live.base_api_urls

    @base_api_urls.setter
    def base_api_urls(self, value: List[str]) -> None:
        self._live.base_api_urls = value

    @property
    def base_live_api_urls(self) -> List[str]:
        return self._live.base_live_api_urls

    @base_live_api_urls.setter
    def base_live_api_urls(self, value: List[str]) -> None:
        self._live.base_live_api_urls = value

    @property
    def base_play_info_api_urls(self) -> List[str]:
        return self._live.base_play_info_api_urls

    @base_play_info_api_urls.setter
    def base_play_info_api_urls(self, value: List[str]) -> None:
        self._live.base_play_info_api_urls = value

    @property
    def user_agent(self) -> str:
        return self._live.user_agent

    @user_agent.setter
    def user_agent(self, value: str) -> None:
        self._user_agent = value
        self._live.user_agent = value
        self._real_headers = self._build_real_headers()
        if hasattr(self, '_danmaku_client'):
            self._danmaku_client._headers['User-Agent'] = value

    @property
    def cookie(self) -> str:
        return self._live.cookie

    @cookie.setter
    def cookie(self, value: str) -> None:
        self._cookie = value
        self._real_headers = self._build_real_headers()
        self._live.cookie = value
        if hasattr(self, '_danmaku_client') and self._recorder_enabled:
            self._danmaku_client.headers = self._real_headers

    @property
    def danmu_uname(self) -> bool:
        return self._recorder.danmu_uname

    @danmu_uname.setter
    def danmu_uname(self, value: bool) -> None:
        self._recorder.danmu_uname = value

    @property
    def record_gift_send(self) -> bool:
        return self._recorder.record_gift_send

    @record_gift_send.setter
    def record_gift_send(self, value: bool) -> None:
        self._recorder.record_gift_send = value

    @property
    def record_free_gifts(self) -> bool:
        return self._recorder.record_free_gifts

    @record_free_gifts.setter
    def record_free_gifts(self, value: bool) -> None:
        self._recorder.record_free_gifts = value

    @property
    def record_guard_buy(self) -> bool:
        return self._recorder.record_guard_buy

    @record_guard_buy.setter
    def record_guard_buy(self, value: bool) -> None:
        self._recorder.record_guard_buy = value

    @property
    def record_super_chat(self) -> bool:
        return self._recorder.record_super_chat

    @record_super_chat.setter
    def record_super_chat(self, value: bool) -> None:
        self._recorder.record_super_chat = value

    @property
    def save_cover(self) -> bool:
        return self._recorder.save_cover

    @save_cover.setter
    def save_cover(self, value: bool) -> None:
        self._recorder.save_cover = value

    @property
    def cover_save_strategy(self) -> CoverSaveStrategy:
        return self._recorder.cover_save_strategy

    @cover_save_strategy.setter
    def cover_save_strategy(self, value: CoverSaveStrategy) -> None:
        self._recorder.cover_save_strategy = value

    @property
    def save_raw_danmaku(self) -> bool:
        return self._recorder.save_raw_danmaku

    @save_raw_danmaku.setter
    def save_raw_danmaku(self, value: bool) -> None:
        self._recorder.save_raw_danmaku = value

    @property
    def stream_format(self) -> StreamFormat:
        return self._recorder.stream_format

    @stream_format.setter
    def stream_format(self, value: StreamFormat) -> None:
        self._recorder.stream_format = value

    @property
    def recording_mode(self) -> RecordingMode:
        return self._recorder.recording_mode

    @recording_mode.setter
    def recording_mode(self, value: RecordingMode) -> None:
        self._recorder.recording_mode = value

    @property
    def quality_number(self) -> QualityNumber:
        return self._recorder.quality_number

    @quality_number.setter
    def quality_number(self, value: QualityNumber) -> None:
        self._recorder.quality_number = value

    @property
    def fmp4_stream_timeout(self) -> int:
        return self._recorder.fmp4_stream_timeout

    @fmp4_stream_timeout.setter
    def fmp4_stream_timeout(self, value: int) -> None:
        self._recorder.fmp4_stream_timeout = value

    @property
    def real_stream_format(self) -> Optional[StreamFormat]:
        return self._recorder.real_stream_format

    @property
    def real_quality_number(self) -> Optional[QualityNumber]:
        return self._recorder.real_quality_number

    @property
    def buffer_size(self) -> int:
        return self._recorder.buffer_size

    @buffer_size.setter
    def buffer_size(self, value: int) -> None:
        self._recorder.buffer_size = value

    @property
    def read_timeout(self) -> int:
        return self._recorder.read_timeout

    @read_timeout.setter
    def read_timeout(self, value: int) -> None:
        self._recorder.read_timeout = value

    @property
    def disconnection_timeout(self) -> int:
        return self._recorder.disconnection_timeout

    @disconnection_timeout.setter
    def disconnection_timeout(self, value: int) -> None:
        self._recorder.disconnection_timeout = value

    @property
    def out_dir(self) -> str:
        return self._recorder.out_dir

    @out_dir.setter
    def out_dir(self, value: str) -> None:
        self._recorder.out_dir = value

    @property
    def path_template(self) -> str:
        return self._recorder.path_template

    @path_template.setter
    def path_template(self, value: str) -> None:
        self._recorder.path_template = value

    @property
    def filesize_limit(self) -> int:
        return self._recorder.filesize_limit

    @filesize_limit.setter
    def filesize_limit(self, value: int) -> None:
        self._recorder.filesize_limit = value

    @property
    def duration_limit(self) -> int:
        return self._recorder.duration_limit

    @duration_limit.setter
    def duration_limit(self, value: int) -> None:
        self._recorder.duration_limit = value

    @property
    def recording_path(self) -> Optional[str]:
        return self._recorder.recording_path

    @property
    def metadata(self) -> Optional[MetaData]:
        return self._recorder.metadata

    @property
    def stream_profile(self) -> StreamProfile:
        return self._recorder.stream_profile

    @property
    def remux_to_mp4(self) -> bool:
        return self._postprocessor.remux_to_mp4

    @remux_to_mp4.setter
    def remux_to_mp4(self, value: bool) -> None:
        self._postprocessor.remux_to_mp4 = value

    @property
    def inject_extra_metadata(self) -> bool:
        return self._postprocessor.inject_extra_metadata

    @inject_extra_metadata.setter
    def inject_extra_metadata(self, value: bool) -> None:
        self._postprocessor.inject_extra_metadata = value

    @property
    def delete_source(self) -> DeleteStrategy:
        return self._postprocessor.delete_source

    @delete_source.setter
    def delete_source(self, value: DeleteStrategy) -> None:
        self._postprocessor.delete_source = value

    @property
    def auto_record_radio(self) -> bool:
        return self._auto_record_radio

    def can_cut_stream(self) -> bool:
        return self._recorder.can_cut_stream()

    def cut_stream(self) -> bool:
        return self._recorder.cut_stream()

    async def restart_recorder(self) -> bool:
        if not self._recorder_enabled:
            return False
        await self._recorder.restart()
        return True

    async def setup(self) -> None:
        await self._live.init()
        await self._setup()
        self._ready = True
        await self._start_history_sampling()

    async def destroy(self) -> None:
        await self._stop_history_sampling()
        await self._destroy()
        await self._live.deinit()
        self._ready = False

    async def enable_monitor(self) -> None:
        if self._monitor_enabled:
            return
        self._monitor_enabled = True

        if not self._recorder_enabled:
            await self._danmaku_client._set_anonymous_cookie()
        await self._danmaku_client.start()
        self._live_monitor.enable()
        self._live_monitor.add_listener(self)
        if self._live.is_living():
            await self.on_live_began(self._live)

    async def disable_monitor(self) -> None:
        if not self._monitor_enabled:
            return
        self._monitor_enabled = False

        self._live_monitor.remove_listener(self)
        self._live_monitor.disable()
        await self._danmaku_client.stop()

    async def enable_recorder(self) -> None:
        if self._recorder_enabled:
            return
        self._recorder_enabled = True

        # 如果弹幕客户端处于匿名模式，恢复用户真实 Cookie
        if self._danmaku_client.anonymous_mode:
            self._danmaku_client.headers = self._real_headers
            if not self._live.is_living():
                await self._danmaku_client.reconnect()

        await self._postprocessor.start()
        await self._recorder.start()

    async def disable_recorder(self, force: bool = False) -> None:
        self._temp_start = 0
        if not self._recorder_enabled:
            return
        self._recorder_enabled = False

        if force:
            await self._postprocessor.stop()
            await self._recorder.stop()
        else:
            await self._recorder.stop()
            await self._postprocessor.stop()

        # 关闭录制但监听仍然开启时，切回匿名模式
        if self._monitor_enabled and not self._danmaku_client.anonymous_mode:
            await self._danmaku_client._set_anonymous_cookie()
            await self._danmaku_client.reconnect()

    async def update_info(self, raise_exception: bool = False) -> bool:
        return await self._live.update_info(raise_exception=raise_exception)

    async def restart_danmaku_client(self) -> None:
        await self._danmaku_client.restart()

    async def _setup(self) -> None:
        self._setup_danmaku_client()
        self._setup_live_monitor()
        self._setup_live_event_submitter()
        self._setup_recorder()
        self._setup_recorder_event_submitter()
        self._setup_postprocessor()
        self._setup_postprocessor_event_submitter()

    def _setup_danmaku_client(self) -> None:
        self._danmaku_client = DanmakuClient(
            self._live.session,
            self._live.appapi,
            self._live.webapi,
            self._live.room_id,
            headers=self._live.headers,
        )

    def _setup_live_monitor(self) -> None:
        self._live_monitor = LiveMonitor(self._danmaku_client, self._live)

    async def on_live_stream_available(self, live):
        if self._recorder_enabled or self._recorder.danmaku_only:
            return
        try:
            _record, area, (w, h) = await live._should_auto_record()
        except asyncio.CancelledError:
            self._logger.warning('Auto record check cancelled')
            return
        if _record and self._auto_record_radio:
            self._logger.info(
                f'Detected Live Area: {area}, Resolution: {w}x{h}, Start temporarily recording'
            )
            await self.enable_recorder()
            self._temp_start = 1

    async def on_live_stream_reset(self, live: Live):
        await self.on_live_began(live)

    async def on_live_ended(self, live: Live):
        if self._temp_start:
            self._logger.info('End temporarily recording')
            await self.disable_recorder()
            self._temp_start = 0

    async def on_live_status_delay(self) -> None:
        is_record = self._recorder_enabled
        await self.disable_recorder()
        await self.disable_monitor()
        await asyncio.sleep(1)
        await self.enable_monitor()
        if is_record:
            await self.enable_recorder()

    def _setup_live_event_submitter(self) -> None:
        self._live_event_submitter = LiveEventSubmitter(self._live_monitor)

    def _setup_recorder(self) -> None:
        self._recorder = Recorder(
            self._live,
            self._danmaku_client,
            self._live_monitor,
            self._out_dir,
            self._path_template,
        )

    def _setup_recorder_event_submitter(self) -> None:
        self._recorder_event_submitter = RecorderEventSubmitter(self._recorder)

    def _setup_postprocessor(self) -> None:
        self._postprocessor = Postprocessor(
            self._live,
            self._recorder,
            remux_to_mp4=self._remux_to_mp4,
            inject_extra_metadata=self._inject_extra_metadata,
            delete_source=self._delete_source,
        )

    def _setup_postprocessor_event_submitter(self) -> None:
        self._postprocessor_event_submitter = PostprocessorEventSubmitter(
            self._postprocessor
        )

    async def _destroy(self) -> None:
        self._destroy_postprocessor_event_submitter()
        self._destroy_postprocessor()
        self._destroy_recorder_event_submitter()
        self._destroy_recorder()
        self._destroy_live_event_submitter()
        self._destroy_live_monitor()
        self._destroy_danmaku_client()

    def _destroy_danmaku_client(self) -> None:
        with suppress(AttributeError):
            del self._danmaku_client

    def _destroy_live_monitor(self) -> None:
        with suppress(AttributeError):
            del self._live_monitor

    def _destroy_live_event_submitter(self) -> None:
        with suppress(AttributeError):
            del self._live_event_submitter

    def _destroy_recorder(self) -> None:
        with suppress(AttributeError):
            del self._recorder

    def _destroy_recorder_event_submitter(self) -> None:
        with suppress(AttributeError):
            del self._recorder_event_submitter

    def _destroy_postprocessor(self) -> None:
        with suppress(AttributeError):
            del self._postprocessor

    def _destroy_postprocessor_event_submitter(self) -> None:
        with suppress(AttributeError):
            del self._postprocessor_event_submitter
