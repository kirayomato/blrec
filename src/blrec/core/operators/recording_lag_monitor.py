from __future__ import annotations

import threading
import time
from typing import Callable, Optional

from loguru import logger
from reactivex import Observable, Subject, abc
from reactivex.disposable import CompositeDisposable, Disposable, SerialDisposable

from blrec.flv.common import is_script_tag
from blrec.flv.models import FlvHeader
from blrec.flv.operators.typing import FLVStream, FLVStreamItem
from blrec.utils.mixins import AsyncCooperationMixin

__all__ = ('RecordingLagMonitor', 'RecordingLaggingError')


def _format_duration(seconds: float) -> str:
    seconds = int(seconds)
    return f'{seconds // 3600:0>2}:{seconds // 60 % 60:0>2}:{seconds % 60:0>2}'


class RecordingLaggingError(Exception):
    """Recording falls behind the live stream while the connection stays alive."""

    def __init__(
        self, room_id: int, lag: float, media_duration: float, elapsed: float
    ) -> None:
        super().__init__(
            f'Recording lagged behind the live stream by '
            f'{_format_duration(lag)} '
            f'(recorded {_format_duration(media_duration)} '
            f'in {_format_duration(elapsed)}, room {room_id})'
        )
        self.room_id = room_id
        self.lag = lag
        self.media_duration = media_duration
        self.elapsed = elapsed


class RecordingLagMonitor(AsyncCooperationMixin):
    """记录落后直播的时长。

    FLV：管道中按 tag 时间戳增量计算，见 __call__。
    HLS：分片落盘后累计时长，再由定时线程采样，见 attach/start。

    落后超过 lag_threshold 走异常通道通知；同时满足该阈值且在
    restart_growth_window 内继续增长 restart_growth 秒时，
    除补发一次通知外，还通过 lagging 通知录制器断流重拉
    （间隔 repeat_interval）。落后达到两倍阈值时跳过增长确认直接重拉。
    """

    def __init__(
        self,
        room_id: int,
        rate_provider: Optional[Callable[[], float]] = None,
        *,
        lag_threshold: float = 60.0,
        interval: float = 60.0,
        repeat_interval: float = 600.0,
        restart_growth_window: float = 60.0,
        restart_growth: float = 20.0,
        tick_interval: float = 5.0,
    ) -> None:
        super().__init__()
        self._room_id = room_id
        self._rate_provider = rate_provider
        self._lag_threshold = lag_threshold
        self._interval = interval
        self._repeat_interval = repeat_interval
        self._restart_growth_window = restart_growth_window
        self._restart_growth = restart_growth
        self._tick_interval = tick_interval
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
        self._last_ts: Optional[float] = None
        self._last_log_wall: Optional[float] = None
        self._last_notify_wall: Optional[float] = None
        self._last_restart_wall: Optional[float] = None
        self._restart_sample_wall: Optional[float] = None
        self._restart_sample_lag: float = 0.0
        self._lag: float = 0.0

    @property
    def lag(self) -> float:
        return self._lag

    @property
    def lagging(self) -> Observable[float]:
        return self._lagging

    def reset(self) -> None:
        with self._lock:
            self._start_wall = None
            self._media_base = 0.0
            self._media_offset = 0.0
            self._duration_base = 0.0
            self._last_ts = None
            self._last_log_wall = None
            self._last_notify_wall = None
            self._restart_sample_wall = None
            self._lag = 0.0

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
            self._ticker = None
        if ticker is None:
            return
        self._stop_event.set()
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
            media = self._media_duration()
            if media > 0:
                self._update(media)

    def _media_duration(self) -> float:
        with self._lock:
            base = self._duration_base
        if self._duration_provider is None:
            return base
        return base + self._duration_provider()

    def _on_duration_updated(self, duration: float) -> None:
        with self._lock:
            base = self._duration_base
        self._update(base + duration)

    def _on_file_closed(self, path: str) -> None:
        # 文件关闭时时长尚未归零，累加进已完成的部分
        if self._duration_provider is None:
            return
        with self._lock:
            self._duration_base += self._duration_provider()

    def _notify(
        self, lag: float, media: float, elapsed: float, restarting=False
    ) -> None:
        exc = RecordingLaggingError(self._room_id, lag, media, elapsed)
        msg = str(exc)
        if restarting:
            msg += "Restart Recorder"
        logger.warning(msg)
        # 非阻塞提交；失败由 AsyncCooperationMixin 的 done callback 记日志
        self._submit_exception(exc)

    def _log_progress(self, lag: float, media: float, elapsed: float) -> None:
        if abs(lag) < 1:
            return
        rate = self._rate_provider() if self._rate_provider is not None else None
        rate_string = (
            f'{rate * 8 / 1000 / 1000:.2f} Mbps' if rate is not None else 'N/A'
        )
        loglevel = logger.debug
        if abs(lag) > 5:
            loglevel = logger.info
        if abs(lag) > 10:
            loglevel = logger.warning
        if abs(lag) > 30:
            loglevel = logger.error

        loglevel(
            f'Recording progress: {rate_string}, '
            f'recorded {_format_duration(media)}, '
            f'elapsed {_format_duration(elapsed)}, '
            f'behind {_format_duration(lag)}'
        )

    def _update(self, media: float) -> None:
        now = time.monotonic()
        with self._lock:
            if self._start_wall is None:
                self._start_wall = now
                self._media_base = media
            elapsed = now - self._start_wall
            self._lag = max(elapsed - (media - self._media_base), 0.0)
            lag = self._lag

            logging = (
                self._last_log_wall is None
                or now - self._last_log_wall >= self._interval
            )
            if logging:
                self._last_log_wall = now

            notifying = False
            if lag >= self._lag_threshold:
                if self._last_notify_wall is None or (
                    now - self._last_notify_wall >= self._repeat_interval
                ):
                    self._last_notify_wall = now
                    notifying = True
            elif lag < self._lag_threshold / 2:
                self._last_notify_wall = None

            restarting = False
            # 重启间隔不随 reset() 复位：重启后落后量归零，
            # 若同一条链路依然很慢，避免每次到阈值就切一次文件。
            restart_eligible = self._last_restart_wall is None or (
                now - self._last_restart_wall >= self._repeat_interval
            )
            if lag >= self._lag_threshold * 2:
                # 达到两倍阈值：不做增长确认，直接请求重启
                self._restart_sample_wall = None
                if restart_eligible:
                    self._last_restart_wall = now
                    restarting = True
            elif lag >= self._lag_threshold:
                if self._restart_sample_wall is None:
                    self._restart_sample_wall = now
                    self._restart_sample_lag = lag
                elif now - self._restart_sample_wall >= self._restart_growth_window:
                    growth = lag - self._restart_sample_lag
                    self._restart_sample_wall = now
                    self._restart_sample_lag = lag
                    if growth >= self._restart_growth and restart_eligible:
                        self._last_restart_wall = now
                        restarting = True
            else:
                self._restart_sample_wall = None

        if logging:
            self._log_progress(lag, media, elapsed)
        if notifying or restarting:
            self._notify(lag, media, elapsed, restarting)
        if restarting:
            logger.warning(f'Recording lagged behind by {lag:.0f}s, requesting restart')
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
                    if self._last_ts is not None:
                        self._media_offset += self._last_ts
                    self._last_ts = None
                    observer.on_next(item)
                    return

                if is_script_tag(item):
                    observer.on_next(item)
                    return

                self._last_ts = item.timestamp / 1000
                self._update(self._media_offset + self._last_ts)
                observer.on_next(item)

            def on_completed() -> None:
                self._lag = 0.0
                observer.on_completed()

            def dispose() -> None:
                self._last_ts = None

            subscription.disposable = source.subscribe(
                on_next, observer.on_error, on_completed, scheduler=scheduler
            )

            return CompositeDisposable(subscription, Disposable(dispose))

        return Observable(subscribe)
