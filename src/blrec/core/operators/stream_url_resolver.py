from __future__ import annotations

from typing import Final, List, Optional
from urllib.parse import urlparse

import requests
from loguru import logger
from reactivex import Observable, abc
from reactivex import operators as ops

from blrec.bili.exceptions import (
    LiveRoomEncrypted,
    LiveRoomHidden,
    LiveRoomLocked,
    NoStreamAvailable,
    NoStreamCodecAvailable,
    NoStreamFormatAvailable,
    NoStreamQualityAvailable,
)
from blrec.bili.live import Live
from blrec.bili.live_monitor import LiveMonitor
from blrec.utils import operators as utils_ops
from blrec.utils.mixins import AsyncCooperationMixin

from ..stream_param_holder import StreamParamHolder, StreamParams

__all__ = ('StreamURLResolver',)


class StreamURLResolver(AsyncCooperationMixin):
    _MAX_ATTEMPTS_FOR_NO_STREAM: Final[int] = 10

    def __init__(
        self,
        live: Live,
        session: requests.Session,
        live_monitor: LiveMonitor,
        stream_param_holder: StreamParamHolder,
    ) -> None:
        super().__init__()
        self._live = live
        self._session = session
        self._live_monitor = live_monitor
        self._stream_param_holder = stream_param_holder
        self._stream_url: str = ''
        self._stream_host: str = ''
        self._stream_params: Optional[StreamParams] = None
        self._attempts_for_no_stream: int = 0
        self._stream_urls: List[str] = []
        self._url_index: int = 0
        # 跨 reset() 保留：下次选路从这条之后开始，实现环形轮换
        self._last_host: str = ''

    @property
    def stream_url(self) -> str:
        return self._stream_url

    @property
    def stream_host(self) -> str:
        return self._stream_host

    def reset(self) -> None:
        """清空当前线路，但保留 `_last_host`，下次选路接着往后轮换。"""
        self._stream_url = ''
        self._stream_host = ''
        self._stream_params = None
        self._attempts_for_no_stream = 0
        self._stream_urls = []
        self._url_index = 0

    def rotate_routes(self) -> None:
        """切到下一条线路（环形轮换）。

        没有备用候选时清空 `_stream_params`，让下次重新拉取地址。
        """
        index = self._next_index(self._url_index)
        if index is None:
            logger.info(
                'No alternative stream url, '
                'will request a new one on the next attempt'
            )
            self._stream_params = None
            return

        self._url_index = index
        url = self._stream_urls[index]
        logger.info(
            f'Rotating stream url to {index + 1}/{len(self._stream_urls)}: {url}'
        )
        self._stream_url = url
        self._stream_host = urlparse(url).hostname or ''
        self._last_host = self._stream_host

    def __call__(self, source: Observable[StreamParams]) -> Observable[str]:
        self.reset()
        return self._solve(source).pipe(
            ops.do_action(on_error=self._before_retry),
            utils_ops.retry(delay=1, should_retry=self._should_retry),
        )

    def _solve(self, source: Observable[StreamParams]) -> Observable[str]:
        def subscribe(
            observer: abc.ObserverBase[str],
            scheduler: Optional[abc.SchedulerBase] = None,
        ) -> abc.DisposableBase:
            def on_next(params: StreamParams) -> None:
                if self._can_resue_url(params):
                    observer.on_next(self._stream_url)
                    return

                try:
                    if params.codec_unavailable:
                        self._stream_param_holder.codec_unavailable = False
                        raise NoStreamQualityAvailable
                    logger.info(
                        f'Getting the live stream url... '
                        f'qn: {params.quality_number}, '
                        f'format: {params.stream_format}, '
                        f'api platform: {params.api_platform}'
                    )
                    self._stream_urls = self._call_coroutine(
                        self._live.get_live_stream_url(
                            params.quality_number,
                            api_platform=params.api_platform,
                            stream_format=params.stream_format,
                        )
                    )
                    self._url_index = self._pick_index(self._stream_urls)
                    url = self._stream_urls[self._url_index]
                    logger.debug(
                        f"Got {len(self._stream_urls)} available stream urls：{self._stream_urls}"
                    )
                except Exception as e:
                    logger.warning(f'Failed to get live stream url: {repr(e)}')
                    observer.on_error(e)
                    return

                logger.info(f"Got live stream url: '{url}'")
                self._stream_url = url
                self._stream_host = urlparse(url).hostname or ''
                self._last_host = self._stream_host
                self._stream_params = params
                self._attempts_for_no_stream = 0
                observer.on_next(url)

            return source.subscribe(
                on_next, observer.on_error, observer.on_completed, scheduler=scheduler
            )

        return Observable(subscribe)

    def _can_resue_url(self, params: StreamParams) -> bool:
        if params == self._stream_params and self._stream_url:
            try:
                response = self._session.get(
                    self._stream_url, stream=True, headers=self._live.headers, timeout=3
                )
                response.raise_for_status()
            except Exception:
                return False
            else:
                return True
        else:
            return False

    def _pick_index(self, urls: List[str]) -> int:
        """从上次用过的线路之后开始选，实现环形轮换。"""
        if not self._last_host:
            return 0

        hosts = [urlparse(url).hostname or '' for url in urls]
        if self._last_host not in hosts:
            # 换了节点，没有参照，从第一条开始
            return 0
        return (hosts.index(self._last_host) + 1) % len(urls)

    def _next_index(self, current: int) -> Optional[int]:
        count = len(self._stream_urls)
        if count <= 1:
            return None
        return (current + 1) % count

    def _should_retry(self, exc: Exception) -> bool:
        return isinstance(
            exc,
            (
                NoStreamAvailable,
                NoStreamCodecAvailable,
                NoStreamFormatAvailable,
                NoStreamQualityAvailable,
            ),
        )

    def _before_retry(self, exc: Exception) -> None:
        self._url_index += 1
        if self._url_index < len(self._stream_urls):
            url = self._stream_urls[self._url_index]
            logger.info(
                f'Trying stream url {self._url_index + 1}/{len(self._stream_urls)}: {url}'
            )
            self._stream_url = url
            self._stream_host = urlparse(url).hostname or ''
            self._last_host = self._stream_host
            return

        self._url_index = 0
        try:
            raise exc
        except (NoStreamAvailable, NoStreamCodecAvailable, NoStreamFormatAvailable):
            self._attempts_for_no_stream += 1
            if self._attempts_for_no_stream > self._MAX_ATTEMPTS_FOR_NO_STREAM:
                qn = self._stream_param_holder.real_quality_number
                print(exc)
                logger.warning(
                    f'Due to {type(exc).__name__}：{exc},'
                    + f'The specified stream quality ({qn}) is not available, '
                    + f'will using the stream quality ({self._stream_param_holder.fall_back_quality(qn)}) instead.'
                )
                self._run_coroutine(self._live_monitor.check_live_status())
                self._attempts_for_no_stream = 0
        except NoStreamQualityAvailable:
            qn = self._stream_param_holder.real_quality_number
            logger.warning(
                f'The specified stream quality ({qn}) is not available, '
                + f'will using the stream quality ({self._stream_param_holder.fall_back_quality(qn)}) instead.'
            )
        except (LiveRoomHidden, LiveRoomLocked, LiveRoomEncrypted):
            pass
        except Exception:
            pass
