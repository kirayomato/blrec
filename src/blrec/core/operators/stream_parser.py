from __future__ import annotations

import io
from typing import TYPE_CHECKING, Optional

from loguru import logger
from reactivex import Observable
from reactivex import operators as ops

from blrec.flv import operators as flv_ops
from blrec.flv.exceptions import FlvDataError
from blrec.flv.operators.typing import FLVStream
from blrec.utils import operators as utils_ops

from ..stream_param_holder import StreamParamHolder

if TYPE_CHECKING:
    from .stream_url_resolver import StreamURLResolver

__all__ = ('StreamParser',)


class StreamParser:
    def __init__(
        self,
        stream_param_holder: StreamParamHolder,
        *,
        stream_url_resolver: Optional[StreamURLResolver] = None,
        ignore_eof: bool = False,
        ignore_value_error: bool = False,
    ) -> None:
        self._stream_param_holder = stream_param_holder
        self._stream_url_resolver = stream_url_resolver
        self._ignore_eof = ignore_eof
        self._ignore_value_error = ignore_value_error

    def __call__(self, source: Observable[io.RawIOBase]) -> FLVStream:
        return source.pipe(  # type: ignore
            flv_ops.parse(
                ignore_eof=self._ignore_eof,
                ignore_value_error=self._ignore_value_error,
                backup_timestamp=True,
            ),
            ops.do_action(on_error=self._before_retry),
            utils_ops.retry(should_retry=self._should_retry),
        )

    def _should_retry(self, exc: Exception) -> bool:
        if isinstance(exc, (EOFError, FlvDataError)):
            return True
        else:
            return False

    def _before_retry(self, exc: Exception) -> None:
        try:
            raise exc
        except EOFError:
            logger.debug(repr(exc))
            self._rotate_routes()
        except FlvDataError:
            logger.warning(f'Failed to parse stream: {repr(exc)}')
            if 'Unsupported video codec: 12' in exc.args[0]:
                self._stream_param_holder.codec_unavailable = True
            else:
                self._rotate_routes()
        except Exception:
            pass

    def _rotate_routes(self) -> None:
        # 流被提前关闭或数据损坏，多半是线路问题；换一条线路再重试
        if self._stream_url_resolver is not None:
            self._stream_url_resolver.rotate_routes()
