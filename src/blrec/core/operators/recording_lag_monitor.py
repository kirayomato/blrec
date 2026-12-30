from __future__ import annotations

import threading
import time
from collections import deque
from typing import Callable, Optional

from loguru import logger
from reactivex import Observable, Subject, abc
from reactivex.disposable import CompositeDisposable, Disposable, SerialDisposable

from blrec.flv.common import is_script_tag
from blrec.flv.models import FlvHeader
from blrec.flv.operators.typing import FLVStream, FLVStreamItem
from blrec.utils.mixins import AsyncCooperationMixin

__all__ = ('RecordingLagMonitor', 'RecordingLaggingError')

_NOTIFY_RATE_RATIO = 0.95
_LOG_MIN_LAG = 5.0


def _format_duration(seconds: float) -> str:
    seconds = int(seconds)
    return f'{seconds // 3600:0>2}:{seconds // 60 % 60:0>2}:{seconds % 60:0>2}'


def _format_rate(rate: Optional[float]) -> str:
    return f'{rate * 8 / 1000 / 1000:.2f} Mbps' if rate is not None else 'N/A'


def _format_rate_ratio(rate: Optional[float], media_rate: Optional[float]) -> str:
    if rate is None or media_rate is None or media_rate <= 0:
        return 'N/A'
    return f'{rate / media_rate:.1%} of media'


class RecordingLaggingError(Exception):
    """Recording falls behind the live stream while the connection stays alive."""

    def __init__(
        self,
        room_id: int,
        lag: float,
        media_duration: float,
        elapsed: float,
        restart=False,
        rate: Optional[float] = None,
        media_rate: Optional[float] = None,
        user_name: Optional[str] = None,
    ) -> None:
        who = f'room {room_id}, {user_name}' if user_name else f'room {room_id}'
        msg = (
            f'Recording lagging ({who}): '
            f'behind {_format_duration(lag)} | '
            f'media {_format_duration(media_duration)} / '
            f'wall {_format_duration(elapsed)} | '
            f'dl {_format_rate(rate)} vs media {_format_rate(media_rate)} '
            f'({_format_rate_ratio(rate, media_rate)})'
        )
        if restart:
            msg += " Restart Recorder"
        super().__init__(msg)
        self.room_id = room_id
        self.lag = lag
        self.media_duration = media_duration
        self.elapsed = elapsed
        self.restart = restart
        self.rate = rate
        self.media_rate = media_rate
        self.user_name = user_name


class RecordingLagMonitor(AsyncCooperationMixin):
    """记录落后直播的时长。

    FLV：管道中按 tag 时间戳增量计算，见 __call__。
    HLS：分片落盘后累计时长，再由定时线程采样，见 attach/start。

    落后超过 lag_threshold 且未处于枯竭挂起时走异常通道通知（间隔
    repeat_interval，且落后量需比上次通知时增长），窗口平均下载速率高于
    0.95 倍 media rate（media_rate 未知为 0 时不豁免）时不通知。进度日志
    同样仅在落后量比上次输出时增长才打印。未处于枯竭挂起时，lag 达到阈值
    且窗口平均下载速率连续 rate_gap_duration 秒低于 0.8 倍 media rate，
    或 lag 达到两倍阈值且窗口下载未跟上媒体码率时，通过 lagging 通知
    录制器断流重拉，均受 repeat_interval 节流。
    源头供流枯竭期间挂起 lag 计时：HLS 按连续低字节段（字节速率低于
    stall_low_byte_rate 且媒体推进 / 墙钟低于 stall_media_ratio）由 _tick
    采样判定并追溯扣除确认前的枯竭段墙钟，候选期即抑制通知与重拉，恢复时
    补扣最后一次采样到恢复间未被媒体推进覆盖的墙钟；分片在途
    （fetching_provider）期间不判定停滞也不进候选抑制，慢分片下载时
    字节和媒体同样不推进，但那是链路在传数据而非源头枯竭；
    FLV 不用定时器，只在 tag 到达时更新：RecordingMonitor 的中断/恢复事件
    直接暂停中断期间的 lag 计时；其余相邻更新间隔达 gap_min_duration 的空档
    按期间下载字节兜底判定，几乎无字节增量视作源头断流，扣除空档中未被媒体
    推进覆盖的墙钟并在冷却期内抑制通知与重拉；仍在收字节则照常计 lag。
    """

    def __init__(
        self,
        room_id: int,
        rate_provider: Optional[Callable[[], float]] = None,
        *,
        user_name_provider: Optional[Callable[[], str]] = None,
        bytes_provider: Optional[Callable[[], int]] = None,
        fetching_provider: Optional[Callable[[], bool]] = None,
        lag_threshold: float = 60.0,
        interval: float = 60.0,
        repeat_interval: float = 600.0,
        restart_growth_window: float = 60.0,
        restart_growth: float = 20.0,
        tick_interval: float = 5.0,
        rate_gap_ratio: float = 0.8,
        rate_gap_duration: float = 60.0,
        media_rate_window: float = 60.0,
        media_rate_min_span: float = 10.0,
        rate_sample_interval: float = 1.0,
        stall_duration: float = 8.0,
        stall_suppress_duration: float = 2.0,
        stall_media_ratio: float = 0.5,
        stall_low_byte_rate: float = 10240.0,
        gap_min_duration: float = 10.0,
    ) -> None:
        super().__init__()
        self._room_id = room_id
        self._rate_provider = rate_provider
        self._user_name_provider = user_name_provider
        self._bytes_provider = bytes_provider
        self._fetching_provider = fetching_provider
        self._media_rate_window = media_rate_window
        self._media_rate_min_span = media_rate_min_span
        self._rate_sample_interval = rate_sample_interval
        self._stall_duration = stall_duration
        self._stall_suppress_duration = stall_suppress_duration
        self._stall_media_ratio = stall_media_ratio
        self._stall_low_byte_rate = stall_low_byte_rate
        self._gap_min_duration = gap_min_duration
        self._lag_threshold = lag_threshold
        self._interval = interval
        self._repeat_interval = repeat_interval
        self._restart_growth_window = restart_growth_window
        self._restart_growth = restart_growth
        self._tick_interval = tick_interval
        self._rate_gap_ratio = rate_gap_ratio
        self._rate_gap_duration = rate_gap_duration
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._ticker: Optional[threading.Thread] = None
        self._duration_provider: Optional[Callable[[], float]] = None
        self._duration_subscription: Optional[abc.DisposableBase] = None
        self._file_closed_subscription: Optional[abc.DisposableBase] = None
        self._lagging: Subject[float] = Subject()
        self._start_wall: Optional[float] = None
        self._media_base: float = 0.0
        self._media_offset: float = 0.0
        self._duration_base: float = 0.0
        self._last_file_duration: float = 0.0
        self._last_ts: Optional[float] = None
        self._last_log_wall: Optional[float] = None
        self._last_notify_wall: Optional[float] = None
        self._last_log_lag: float = 0.0
        self._last_notify_lag: float = 0.0
        self._last_restart_wall: Optional[float] = None
        self._restart_sample_wall: Optional[float] = None
        self._restart_sample_lag: float = 0.0
        self._rate_gap_since: Optional[float] = None
        self._lag: float = 0.0
        self._media_rate: float = 0.0
        self._window_dl_rate: Optional[float] = None
        self._rate_samples: deque[tuple[float, int, float]] = deque()
        self._last_sample_wall: Optional[float] = None
        self._stall_samples: deque[tuple[float, int, float]] = deque()
        self._last_update_wall: Optional[float] = None
        self._wall_credited_until: float = 0.0
        self._stalled_wall: float = 0.0
        self._stalled: bool = False
        self._last_media: Optional[float] = None
        self._last_gap_wall: Optional[float] = None
        self._last_update_bytes: Optional[int] = None
        self._interrupted_wall: Optional[float] = None
        self._pending_stalled_wall: float = 0.0

    @property
    def lag(self) -> float:
        return self._lag

    @property
    def media_rate(self) -> float:
        return self._media_rate

    @property
    def lagging(self) -> Observable[float]:
        return self._lagging

    def reset(self) -> None:
        with self._lock:
            self._start_wall = None
            self._media_base = 0.0
            self._media_offset = 0.0
            self._duration_base = 0.0
            self._last_file_duration = 0.0
            self._rate_samples.clear()
            self._last_sample_wall = None
            self._stall_samples.clear()
            self._last_update_wall = None
            self._wall_credited_until = 0.0
            self._stalled_wall = 0.0
            self._stalled = False
            self._last_media = None
            self._last_gap_wall = None
            self._last_update_bytes = None
            self._interrupted_wall = None
            self._pending_stalled_wall = 0.0
            self._last_ts = None
            self._last_log_wall = None
            self._last_notify_wall = None
            self._last_log_lag = 0.0
            self._last_notify_lag = 0.0
            self._restart_sample_wall = None
            self._rate_gap_since = None
            self._lag = 0.0
            self._media_rate = 0.0
            self._window_dl_rate = None

    def on_recording_interrupted(self) -> None:
        with self._lock:
            if self._interrupted_wall is not None:
                return
            # 从最后一次 tag 起算，覆盖错误上报前的静默段
            self._interrupted_wall = (
                self._last_update_wall
                if self._last_update_wall is not None
                else time.monotonic()
            )

    def on_recording_recovered(self) -> None:
        with self._lock:
            if self._interrupted_wall is not None:
                self._pending_stalled_wall += time.monotonic() - self._interrupted_wall
                self._interrupted_wall = None

    def start(self) -> None:
        with self._lock:
            if self._ticker is not None:
                return
            stop_event = threading.Event()
            self._stop_event = stop_event
            self._ticker = threading.Thread(
                target=self._tick,
                args=(stop_event,),
                name=f'RecordingLagMonitor::{self._room_id}',
                daemon=True,
            )
            self._ticker.start()

    def stop(self) -> None:
        with self._lock:
            ticker = self._ticker
            stop_event = self._stop_event
            self._ticker = None
        if ticker is None:
            return
        stop_event.set()
        ticker.join(1.0)

    def attach(
        self,
        duration_updated: Observable[float],
        duration_provider: Callable[[], float],
        file_closed: Optional[Observable[str]] = None,
    ) -> None:
        self._duration_provider = duration_provider
        self._duration_subscription = duration_updated.subscribe(
            self._on_duration_updated
        )
        if file_closed is not None:
            self._file_closed_subscription = file_closed.subscribe(self._on_file_closed)

    def __call__(self, source: FLVStream) -> FLVStream:
        return self._monitor(source)

    def _tick(self, stop_event: threading.Event) -> None:
        while not stop_event.wait(self._tick_interval):
            if self._media_duration() > 0:
                self._update()

    def _media_duration(self) -> float:
        with self._lock:
            return self._duration_base + self._last_file_duration

    def _on_duration_updated(self, duration: float) -> None:
        with self._lock:
            self._last_file_duration = duration
        self._update()

    def _on_file_closed(self, path: str) -> None:
        # PlaylistDumper 发出 file_closed 时自身时长尚未清零，直接累加实际末值
        with self._lock:
            if self._duration_provider is not None:
                self._duration_base += self._duration_provider()
            self._last_file_duration = 0.0

    def _notify(
        self,
        lag: float,
        media: float,
        elapsed: float,
        restarting: bool = False,
        cause: Optional[str] = None,
        rate: Optional[float] = None,
        media_rate: Optional[float] = None,
    ) -> None:
        exc = RecordingLaggingError(
            self._room_id,
            lag,
            media,
            elapsed,
            restart=restarting,
            rate=rate,
            media_rate=media_rate,
            user_name=self._user_name(),
        )
        msg = str(exc)
        if restarting:
            msg += " Restart Recorder"
        if cause:
            msg += f' ({cause})'
        logger.warning(msg)
        # 非阻塞提交；失败由 AsyncCooperationMixin 的 done callback 记日志
        self._submit_exception(exc)

    def _log_progress(
        self,
        lag: float,
        media: float,
        elapsed: float,
        rate: Optional[float],
        media_rate: Optional[float],
        cause: Optional[str],
    ) -> None:
        if abs(lag) < _LOG_MIN_LAG:
            return
        rate_string = _format_rate(rate)
        media_rate_string = _format_rate(media_rate)
        loglevel = logger.debug
        if abs(lag) > 10:
            loglevel = logger.info
        if abs(lag) > 30:
            loglevel = logger.warning
        if abs(lag) > 60:
            loglevel = logger.error

        loglevel(
            f'Recording progress: {rate_string}, '
            f'media rate {media_rate_string}, '
            f'recorded {_format_duration(media)}, '
            f'elapsed {_format_duration(elapsed)}, '
            f'behind {_format_duration(lag)}' + (f', {cause}' if cause else '')
        )

    def _user_name(self) -> Optional[str]:
        if self._user_name_provider is None:
            return None
        return self._user_name_provider() or None

    def _update_media_rate(self, now: float, bytes_total: int, media: float) -> None:
        """按滑动窗口重算媒体码率（字节 / 媒体时间）。

        采样按 rate_sample_interval 节流：FLV 每个 tag 都会触发 _update，
        逐次入队只会让样本数量膨胀而不会提高精度。每次更新都以窗口内
        最早的样本为基准重算，使码率随时间连续变化而非每窗跳变一次。
        窗口内推进的媒体时间不足 media_rate_min_span 时分母过小，比值
        没有意义，按未知（0）处理，避免码率尖峰把通知抑制掉。同时按同一
        窗口计算平均下载速率（字节 / 墙钟），避免 HLS 整分片脉冲入账导致
        瞬时下载速率频繁归 0。
        """
        if (
            self._last_sample_wall is None
            or now - self._last_sample_wall >= self._rate_sample_interval
        ):
            self._last_sample_wall = now
            self._rate_samples.append((now, bytes_total, media))
            cutoff = now - self._media_rate_window
            while len(self._rate_samples) > 1 and self._rate_samples[1][0] <= cutoff:
                self._rate_samples.popleft()

        window_wall_base, window_bytes_base, window_media_base = self._rate_samples[0]
        window_wall = now - window_wall_base
        window_bytes = bytes_total - window_bytes_base
        window_media = media - window_media_base
        if window_bytes < 0 or window_media < 0:
            # 统计被重置而本对象没有，重新开始积累，避免算出负码率
            self._rate_samples.clear()
            self._rate_samples.append((now, bytes_total, media))
            self._last_sample_wall = now
            self._media_rate = 0.0
            self._window_dl_rate = None
            return

        self._media_rate = (
            window_bytes / window_media
            if window_media >= self._media_rate_min_span
            else 0.0
        )
        self._window_dl_rate = (
            window_bytes / window_wall
            if (
                self._bytes_provider is not None
                and window_wall >= self._media_rate_min_span
            )
            else None
        )

    def _update_stall(
        self,
        now: float,
        bytes_total: int,
        media: float,
        low_threshold: float,
    ) -> tuple[bool, bool, float]:
        """HLS 源头停滞判定：连续低字节段持续满 stall_duration 且媒体推进慢。

        从最新样本向前回溯连续低字节区间（单区间字节增量非负且速率低于
        low_threshold），得到该段起点。返回 (确认停滞, 候选期抑制, 段起点墙钟)。
        """
        self._stall_samples.append((now, bytes_total, media))
        keep = max(self._stall_duration * 3, 30.0)
        while len(self._stall_samples) > 1 and self._stall_samples[0][0] < now - keep:
            self._stall_samples.popleft()

        samples = self._stall_samples
        low_since = now
        media_at_low = media
        in_low = False
        for i in range(len(samples) - 1, 0, -1):
            t, b, _ = samples[i]
            prev_t, prev_b, prev_m = samples[i - 1]
            span = t - prev_t
            if not (span > 0 and b >= prev_b and b - prev_b < low_threshold * span):
                break
            low_since = prev_t
            media_at_low = prev_m
            in_low = True

        low_wall = now - low_since if in_low else 0.0
        media_ratio = (media - media_at_low) / low_wall if low_wall > 0 else 1.0
        stalled = (
            low_wall >= self._stall_duration
            and media_ratio < self._stall_media_ratio
        )
        suppressing = (
            low_wall >= self._stall_suppress_duration
            and media_ratio < self._stall_media_ratio
        )
        return stalled, suppressing, low_since

    def _cause(self, lag: float) -> Optional[str]:
        return 'timeline behind' if lag >= self._lag_threshold else None

    def _update(self, media: Optional[float] = None) -> None:
        with self._lock:
            now = time.monotonic()
            if media is None:
                media = self._duration_base + self._last_file_duration
            prev_media = self._last_media if self._last_media is not None else media
            if media < prev_media:
                # 媒体时长回退时平移基准保持 lag 连续，不中断采样避免卡死
                self._media_base += media - prev_media
            media_delta = max(media - prev_media, 0.0)
            self._last_media = media

            bytes_total = (
                self._bytes_provider() if self._bytes_provider is not None else 0
            )
            if self._start_wall is None:
                self._start_wall = now
                self._media_base = media
                self._last_update_wall = now
                self._wall_credited_until = now

            last_wall = (
                self._last_update_wall if self._last_update_wall is not None else now
            )
            wall_delta = now - last_wall
            self._last_update_wall = now

            rate = self._rate_provider() if self._rate_provider is not None else None
            self._update_media_rate(now, bytes_total, media)
            media_rate = self._media_rate
            dl_rate = self._window_dl_rate if self._window_dl_rate is not None else rate

            suppressing = False
            gap_cooling = False
            if self._duration_provider is None:
                # FLV：无定时器；明确中断期间的墙钟直接豁免，其余空档按期间
                # 下载字节判定是慢链路还是源头断流。tag 经 GOP 排序后成批输出，
                # 输出间隔测不到真实链路速度。
                if self._pending_stalled_wall > 0:
                    self._stalled_wall += self._pending_stalled_wall
                    self._pending_stalled_wall = 0.0
                    self._last_gap_wall = now
                elif wall_delta >= self._gap_min_duration:
                    forgive_gap = True
                    if self._last_update_bytes is not None:
                        bytes_delta = bytes_total - self._last_update_bytes
                        if bytes_delta >= 0:
                            forgive_gap = (
                                bytes_delta < self._stall_low_byte_rate * wall_delta
                            )
                    if forgive_gap:
                        # 只扣空档中未被媒体推进覆盖的墙钟，避免时间戳跳变倒扣历史 lag
                        self._stalled_wall += max(wall_delta - media_delta, 0.0)
                        self._last_gap_wall = now
                gap_cooling = (
                    self._last_gap_wall is not None
                    and now - self._last_gap_wall < self._gap_min_duration
                )
                stalled = False
            else:
                # HLS：定时采样判定枯竭段，确认时追溯扣除候选期墙钟；
                # 分片在途时字节和媒体都不推进，不能据此判作源头停滞
                if self._fetching_provider is not None and self._fetching_provider():
                    stalled, suppressing, low_since = False, False, now
                    self._stall_samples.clear()
                else:
                    stalled, suppressing, low_since = self._update_stall(
                        now, bytes_total, media, self._stall_low_byte_rate
                    )
                if stalled:
                    if self._stalled:
                        self._stalled_wall += max(wall_delta - media_delta, 0.0)
                    else:
                        start = max(low_since, self._wall_credited_until)
                        self._stalled_wall += now - start
                    self._wall_credited_until = now
                elif self._stalled:
                    # 恢复供流：补扣最后一次采样到本次更新间未被媒体覆盖的墙钟
                    self._stalled_wall += max(wall_delta - media_delta, 0.0)
                    self._wall_credited_until = now
                if stalled != self._stalled:
                    self._stalled = stalled
                    logger.info(
                        f'Source stream {"stalled" if stalled else "resumed"}, '
                        f'{"pausing" if stalled else "resuming"} lag accounting '
                        f'(room {self._room_id})'
                    )

            self._last_update_bytes = bytes_total
            hold = self._stalled or suppressing or gap_cooling
            elapsed = now - self._start_wall - self._stalled_wall
            media_span = media - self._media_base
            self._lag = max(elapsed - media_span, 0.0)
            lag = self._lag

            rate_near_media = (
                dl_rate is not None
                and media_rate > 0
                and dl_rate > _NOTIFY_RATE_RATIO * media_rate
            )
            rate_gap = (
                not hold
                and dl_rate is not None
                and media_rate > 0
                and dl_rate < self._rate_gap_ratio * media_rate
            )
            if rate_gap:
                if self._rate_gap_since is None:
                    self._rate_gap_since = now
            else:
                self._rate_gap_since = None
            # 录制速度低于media rate阈值持续时间
            rate_gap_sustained = (
                self._rate_gap_since is not None
                and now - self._rate_gap_since >= self._rate_gap_duration
            )

            if lag < _LOG_MIN_LAG:
                self._last_log_lag = 0.0
            logging = (
                not hold
                and (
                    self._last_log_wall is None
                    or now - self._last_log_wall >= self._interval
                )
                and lag > self._last_log_lag
            )
            if logging:
                self._last_log_wall = now
                self._last_log_lag = lag

            notifying = False
            restarting = False
            restart_by_rate_gap = False
            if lag >= self._lag_threshold and not hold:
                if (
                    not rate_near_media
                    and (
                        self._last_notify_wall is None
                        or now - self._last_notify_wall >= self._repeat_interval
                    )
                    and lag > self._last_notify_lag
                ):
                    self._last_notify_wall = now
                    self._last_notify_lag = lag
                    notifying = True
            elif lag < self._lag_threshold / 2:
                self._last_notify_wall = None
                self._last_notify_lag = 0.0

            # 重启间隔不随 reset() 复位：重启后落后量归零，
            # 若同一条链路依然很慢，避免每次到阈值就切一次文件。
            restart_eligible = (
                not hold
                and (
                    self._last_restart_wall is None
                    or now - self._last_restart_wall >= self._repeat_interval
                )
            )
            if restart_eligible:
                # 正常触发：墙体速率持续低于媒体码率，且时间轴已落后
                if rate_gap_sustained and lag >= self._lag_threshold:
                    restarting = True
                    restart_by_rate_gap = True
                # 兜底：落后超过两倍阈值且窗口下载未跟上媒体码率，避免历史丢分片台阶误重拉
                elif lag >= self._lag_threshold * 2 and not rate_near_media:
                    restarting = True
                if restarting:
                    self._last_restart_wall = now
            # elif lag >= self._lag_threshold:
            #     if self._restart_sample_wall is None:
            #         self._restart_sample_wall = now
            #         self._restart_sample_lag = lag
            #     elif now - self._restart_sample_wall >= self._restart_growth_window:
            #         growth = lag - self._restart_sample_lag
            #         self._restart_sample_wall = now
            #         self._restart_sample_lag = lag
            #         if growth >= self._restart_growth and restart_eligible:
            #             self._last_restart_wall = now
            #             restarting = True
            # else:
            #     self._restart_sample_wall = None

        cause = self._cause(lag)
        if logging:
            self._log_progress(lag, media, elapsed, dl_rate, media_rate, cause)
        if notifying or restarting:
            self._notify(lag, media, elapsed, restarting, cause, dl_rate, media_rate)
        if restarting:
            reason = ' (rate below media rate)' if restart_by_rate_gap else ''
            logger.warning(
                f'Recording lagged behind by {lag:.0f}s, requesting restart{reason}'
            )
            # 重启请求起点：订阅方在录制器实现里，收到后切回事件循环执行
            self._lagging.on_next(lag)

    def _monitor(self, source: FLVStream) -> FLVStream:
        def subscribe(
            observer: abc.ObserverBase[FLVStreamItem],
            scheduler: Optional[abc.SchedulerBase] = None,
        ) -> abc.DisposableBase:
            subscription = SerialDisposable()

            def on_next(item: FLVStreamItem) -> None:
                if isinstance(item, FlvHeader):
                    # 各段的时间戳都从 0 开始，累加已完成的时长
                    with self._lock:
                        if self._last_ts is not None:
                            self._media_offset += self._last_ts
                        self._last_ts = None
                    observer.on_next(item)
                    return

                if is_script_tag(item):
                    observer.on_next(item)
                    return

                with self._lock:
                    ts = item.timestamp / 1000
                    # 段内时间戳只增不减，避免同连接重推/抖动导致媒体时长倒退
                    self._last_ts = (
                        ts if self._last_ts is None else max(self._last_ts, ts)
                    )
                    media = self._media_offset + self._last_ts
                self._update(media)
                observer.on_next(item)

            def on_completed() -> None:
                with self._lock:
                    self._lag = 0.0
                observer.on_completed()

            def dispose() -> None:
                with self._lock:
                    self._last_ts = None

            subscription.disposable = source.subscribe(
                on_next, observer.on_error, on_completed, scheduler=scheduler
            )

            return CompositeDisposable(subscription, Disposable(dispose))

        return Observable(subscribe)
