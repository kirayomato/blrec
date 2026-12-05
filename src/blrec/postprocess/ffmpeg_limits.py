"""ffmpeg 子进程的性能限制：CPU/IO 优先级与并发数。

转封装属于后台任务，与录制、播放、系统其它进程抢 CPU 与磁盘没有意义，
因此这里把限制值写死：进程优先级降到 nice 10，Linux 上顺带降 IO 优先级，
并限制同时运行的 ffmpeg 数量。Windows 上只限制线程数与并发数，不改进程优先级。
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
from types import TracebackType
from typing import Optional, Type

from loguru import logger

__all__ = (
    'FFMPEG_THREADS',
    'FFMPEG_MAX_CONCURRENCY',
    'ffmpeg_slot',
    'lower_process_priority',
)

# remux 走 -codec copy 不解码，-threads 对 CPU 占用几乎没有影响，
# 真正的限制来自进程优先级，这里只是把线程数显式钉住。
FFMPEG_THREADS = 1


def _available_cpu_count() -> int:
    # Linux 上 sched_getaffinity 能反映 cgroup/亲和性限制，容器里比 cpu_count 准。
    try:
        return len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        return os.cpu_count() or 1


# 同时运行的 ffmpeg 数量上限，取可用 CPU 核心数，超出的任务排队。
FFMPEG_MAX_CONCURRENCY = max(1, min(4, _available_cpu_count() - 1))

# POSIX 的 CPU 优先级（nice 值，越大越低）。
_POSIX_NICE = 10

# Linux 的 IO 优先级：best-effort 档位内的最低优先级。
_LINUX_IO_CLASS = 2
_LINUX_IO_NICE = 7


def lower_process_priority(pid: int) -> None:
    """降低指定进程的 CPU 与 IO 优先级，失败时只记 debug 日志，不影响转封装。"""
    if sys.platform == 'win32':
        return
    try:
        os.setpriority(os.PRIO_PROCESS, pid, _POSIX_NICE)
        if sys.platform.startswith('linux'):
            _set_linux_io_priority(pid)
    except Exception as e:
        logger.debug(f'Failed to lower priority of process {pid}: {repr(e)}')


def _set_linux_io_priority(pid: int) -> None:
    ionice = shutil.which('ionice')
    if ionice is None:
        return
    subprocess.run(
        [ionice, '-c', str(_LINUX_IO_CLASS), '-n', str(_LINUX_IO_NICE), '-p', str(pid)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=3,
        check=False,
    )


_semaphore: Optional[asyncio.Semaphore] = None
_semaphore_loop: Optional[asyncio.AbstractEventLoop] = None


def _get_semaphore() -> asyncio.Semaphore:
    # 按事件循环缓存，避免模块导入时创建的信号量绑定到别的 loop 上。
    global _semaphore, _semaphore_loop
    loop = asyncio.get_running_loop()
    if _semaphore is None or _semaphore_loop is not loop:
        _semaphore = asyncio.Semaphore(FFMPEG_MAX_CONCURRENCY)
        _semaphore_loop = loop
    return _semaphore


class _FFmpegSlot:
    """占用一个 ffmpeg 并发名额，没有空位时等待。"""

    def __init__(self) -> None:
        self._semaphore = _get_semaphore()

    async def __aenter__(self) -> None:
        if self._semaphore.locked():
            logger.info(
                f'Waiting for an available ffmpeg slot '
                f'(max concurrency: {FFMPEG_MAX_CONCURRENCY}) ...'
            )
        await self._semaphore.acquire()

    async def __aexit__(
        self,
        exc_type: Optional[Type[BaseException]],
        exc: Optional[BaseException],
        tb: Optional[TracebackType],
    ) -> None:
        self._semaphore.release()


def ffmpeg_slot() -> _FFmpegSlot:
    """返回一个 ffmpeg 并发名额的异步上下文管理器。"""
    return _FFmpegSlot()
