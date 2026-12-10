import asyncio
import json
import os
from random import random
import struct
import time
import zlib
from contextlib import suppress
from enum import Enum, IntEnum
from typing import Any, Dict, Final, List, Optional, Tuple, Union, cast

import aiohttp
import brotli
from aiohttp import ClientSession
from loguru import logger
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
    stop_after_delay,
    RetryCallState,
)

from blrec.logging.context import async_task_with_logger_context
from .helpers import get_nav

from ..event.event_emitter import EventEmitter, EventListener
from ..exception import exception_callback, submit_exception
from .exceptions import CookieExpiredException
from ..utils.mixins import AsyncStoppableMixin
from ..utils.string import extract_buvid_from_cookie, extract_uid_from_cookie
from .api import AppApi, WebApi, generate_buvid3
from .exceptions import DanmakuClientAuthError, ApiRequestError
from .typing import ApiPlatform, Danmaku
from datetime import datetime

__all__ = 'DanmakuClient', 'DanmakuListener', 'Danmaku', 'DanmakuCommand'


class DanmakuListener(EventListener):
    async def on_client_connected(self) -> None: ...

    async def on_client_disconnected(self) -> None: ...

    async def on_client_reconnected(self) -> None: ...

    async def on_danmaku_received(self, danmu: Danmaku) -> None: ...

    async def on_error_occurred(self, error: Exception) -> None: ...


class _DanmakuConnectLimiter:
    """
    全局弹幕重连限流器。

    所有任务的弹幕客户端共享同一把锁和上一次重连时间，
    确保任意两次弹幕重连之间至少间隔 ``min_interval`` 秒，
    避免多个房间同时重连触发 B 站风控/限流。
    """

    _instance: Optional['_DanmakuConnectLimiter'] = None
    _lock: Optional[asyncio.Lock] = None
    _interval = float(os.environ.get('BLREC_DANMAKU_CONNECT_INTERVAL', '1.0'))

    _last_connect_at: float = 0.0

    @classmethod
    def get(cls) -> '_DanmakuConnectLimiter':
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def __init__(self) -> None:
        if self._lock is None:
            self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        """等待直到满足全局最小重连间隔后返回。"""
        assert self._lock is not None
        async with self._lock:
            now = time.monotonic()
            wait = self._interval + random() - (now - self._last_connect_at)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_connect_at = time.monotonic()


class DanmakuClient(EventEmitter[DanmakuListener], AsyncStoppableMixin):
    _HEARTBEAT_INTERVAL: Final[int] = 30

    def __init__(
        self,
        session: ClientSession,
        appapi: AppApi,
        webapi: WebApi,
        room_id: int,
        *,
        max_retries: int = 60,
        headers: Optional[Dict[str, str]] = None,
    ) -> None:
        super().__init__()
        self._logger_context = {'room_id': room_id}
        self._logger = logger.bind(**self._logger_context)

        self.session = session
        self.appapi = appapi
        self.webapi = webapi
        self._uid = 0
        self._buvid = ''
        self._room_id = room_id
        self._danmu_info_initialized = False
        self.headers = headers or {}

        self._api_platform: ApiPlatform = 'web'
        self._danmu_info: Dict[str, Any] = COMMON_DANMU_INFO
        self._host_index: int = 0
        self._retry_delay: int = 0
        self._MAX_RETRIES: Final[int] = max_retries
        self._client_number = 0

        self._connected = False
        self._anonymous_mode = False
        self._protover: int = WS.BODY_PROTOCOL_VERSION_BROTLI
        if ver := os.environ.get('BLREC_DANMAKU_PROTOCOL_VERSION'):
            if ver in (
                str(WS.BODY_PROTOCOL_VERSION_NORMAL),
                str(WS.BODY_PROTOCOL_VERSION_DEFLATE),
                str(WS.BODY_PROTOCOL_VERSION_BROTLI),
            ):
                self._protover = int(ver)
            else:
                self._logger.warning(
                    f'Invalid value of BLREC_DANMAKU_PROTOCOL_VERSION: {ver}'
                )
        self._logger.debug(f'protover: {self._protover}')

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def anonymous_mode(self) -> bool:
        return self._anonymous_mode

    @property
    def headers(self) -> Dict[str, str]:
        return self._headers

    @headers.setter
    def headers(self, value: Dict[str, str]) -> None:
        old_cookie = (
            self._headers.get('Cookie', '') if hasattr(self, '_headers') else ''
        )
        self._headers = {**value, 'Connection': 'Upgrade'}
        cookie = self._headers.get('Cookie', '')
        self._uid = extract_uid_from_cookie(cookie) or 0
        self._buvid = extract_buvid_from_cookie(cookie) or generate_buvid3()
        if self._uid != 0:
            self._anonymous_mode = False
        # 同步更新API对象的headers
        self.webapi.headers = self._headers
        self.appapi.headers = self._headers
        self._logger.debug(f'Using Cookie: {str(self.headers["Cookie"])[:50]}...')
        # Cookie 变更：将弹幕信息标记为过期。
        # 下一次 _connect（含 task_manager 切换 cookie 后触发的重启/重连）会
        # 在连接建立前按新 cookie 同步刷新 danmu_info，避免使用旧 token/host 连上。
        if self._danmu_info_initialized and cookie and cookie != old_cookie:
            self._danmu_info_initialized = False

    async def _set_anonymous_cookie(self) -> None:
        """设置匿名模式Cookie并触发完整的headers更新"""
        self._anonymous_mode = True
        self._uid = 0
        self._buvid = generate_buvid3()
        new_headers = {**self.headers, 'Cookie': f"buvid3={self._buvid}"}
        self.headers = new_headers

    async def _do_start(self) -> None:
        await self._connect()
        await self._create_message_loop()
        self._logger.debug('Started danmaku client')

    async def _do_stop(self) -> None:
        await self._terminate_message_loop()
        await self._disconnect()
        self._logger.debug('Stopped danmaku client')

    @async_task_with_logger_context
    async def restart(self) -> None:
        self._logger.debug('Restarting danmaku client...')
        await self.stop()
        await self.start()
        self._logger.debug('Restarted danmaku client')

    async def check_cookieV2(self):
        if self._anonymous_mode:
            return False
        return await self.webapi.test_cookie()

    async def check_cookie(self):
        if self._anonymous_mode:
            return False
        try:
            json_res = await get_nav(self.headers['Cookie'])
            assert json_res['code'] != WS.AUTH_TOKEN_ERROR, (
                json_res['code'],
                json_res['message'],
            )
        except Exception as exc:
            self._logger.error(f"Cookie Expired: {repr(exc)}")
            submit_exception(CookieExpiredException(f"Cookie Expired: {repr(exc)}"))
            return False
        else:
            return True

    async def reconnect(self) -> None:
        if self.stopped:
            return

        self._logger.debug('Reconnecting...')
        await self._disconnect()
        await asyncio.sleep(1)
        await self._connect()
        await self._emit('client_reconnected')

    @retry(
        wait=wait_exponential_jitter(initial=0.5, max=60, jitter=2),
        retry=retry_if_exception_type(
            (asyncio.TimeoutError, aiohttp.ClientError, ConnectionError)
        ),
    )
    async def _connect(self) -> None:
        limiter = _DanmakuConnectLimiter.get()
        await limiter.acquire()
        # 仅在初始化（首次连接）时更新弹幕信息，重连时不再每次刷新，
        # cookie 变化与连接失败路径各自负责触发更新
        if not self._danmu_info_initialized:
            await self._update_danmu_info()
            self._danmu_info_initialized = True
        self._logger.debug('Connecting to server...')
        try:
            await self._connect_websocket()
            await self._send_auth()
            reply = await self._recieve_auth_reply()
            await self._handle_auth_reply(reply)
        except Exception as exc:
            self._logger.warning(f'Failed to connect to server: {repr(exc)}')
            if (
                hasattr(exc, 'args')
                and len(exc.args) > 0
                and hasattr(exc.args[0], 'type')
            ):
                ws_msg_type = exc.args[0].type
                if ws_msg_type == aiohttp.WSMsgType.CLOSED:
                    if self._anonymous_mode:
                        self._logger.warning(
                            'Reset anonymous cookie due to connection failure'
                        )
                        await self._set_anonymous_cookie()
                    elif not await self.check_cookieV2():
                        submit_exception(
                            CookieExpiredException(f"Cookie Expired: {repr(exc)}")
                        )
                        self._logger.warning('Switched to anonymous mode')
                        await self._set_anonymous_cookie()
                    else:
                        await asyncio.sleep(10)

            self._host_index += 1
            host_list = self._danmu_info.get('host_list', [])
            if not host_list:
                self._logger.warning('host_list is empty, updating danmu info')
                await self._update_danmu_info()
                self._host_index = 0
            elif self._host_index >= len(host_list):
                self._host_index = 0
                # self._rotate_api_platform()  # XXX: use web api only
                await self._update_danmu_info()
            raise
        else:
            self._logger.debug('Connected to server')
            self._connected = True
            await self._emit('client_connected')

    async def _connect_websocket(self) -> None:
        # 检查 host_list 是否为空，如果为空则尝试更新
        max_update_attempts = 3
        for attempt in range(max_update_attempts):
            host_list = self._danmu_info.get('host_list', [])
            if host_list:
                break
            self._logger.warning(
                f'host_list is empty, attempt {attempt + 1}/{max_update_attempts} to update'
            )
            await self._update_danmu_info()
        else:
            raise ConnectionError(
                'Failed to get valid host_list after multiple attempts'
            )

        # 确保 _host_index 在有效范围内
        if self._host_index >= len(host_list):
            self._host_index = 0

        url = 'wss://{}:{}/sub'.format(
            host_list[self._host_index]['host'], host_list[self._host_index]['wss_port']
        )
        self._logger.debug(f'Connecting WebSocket... {url}')
        try:
            self._ws = await self.session.ws_connect(
                url, timeout=aiohttp.ClientWSTimeout(ws_close=1), headers=self.headers
            )
        except Exception as exc:
            self._logger.debug(f'Failed to connect WebSocket: {repr(exc)}')
            raise
        else:
            self._logger.debug('Connected WebSocket')

    async def _send_auth(self) -> None:
        auth_msg = json.dumps(
            {
                "uid": self._uid,
                'roomid': self._room_id,  # must not be the short id!
                'protover': self._protover,
                "buvid": self._buvid,
                'platform': 'web',
                'type': 2,
                'key': self._danmu_info['token'],
            }
        )
        data = Frame.encode(WS.OP_USER_AUTHENTICATION, auth_msg)
        self._logger.debug(
            f'Sending user authentication: uid={self._uid} roomid={self._room_id} buvid={self._buvid[:15]}...'
        )
        try:
            await self._ws.send_bytes(data)
        except Exception as exc:
            self._logger.debug(f'Failed to sent user authentication: {repr(exc)}')
            raise
        else:
            self._logger.debug('Sent user authentication')

    async def _recieve_auth_reply(self) -> aiohttp.WSMessage:
        self._logger.debug('Receiving user authentication reply...')
        try:
            msg = await self._ws.receive(timeout=5)
            if msg.type != aiohttp.WSMsgType.BINARY:
                raise aiohttp.ClientError(msg)
        except Exception as exc:
            self._logger.debug(
                f'Failed to receive user authentication reply: {repr(exc)}'
            )
            raise
        else:
            self._logger.debug('Recieved user authentication reply')
            return msg

    async def _handle_auth_reply(self, reply: aiohttp.WSMessage) -> None:
        op, msg = Frame.decode(reply.data)
        assert op == WS.OP_CONNECT_SUCCESS
        msg = cast(str, msg)
        code = cast(int, json.loads(msg)['code'])

        if code == WS.AUTH_OK:
            self._logger.debug('Auth OK')
            self._create_heartbeat_task()
        elif code == WS.AUTH_TOKEN_ERROR:
            raise DanmakuClientAuthError(f'Token expired: {code}')
        else:
            raise DanmakuClientAuthError(f'Unexpected code: {code}')

    def _rotate_api_platform(self) -> None:
        if self._api_platform == 'android':
            self._api_platform = 'web'
        else:
            self._api_platform = 'android'

    async def _update_danmu_info(self) -> None:
        self._logger.debug(f'Updating danmu info via {self._api_platform} api...')
        api: Union[WebApi, AppApi]
        if self._api_platform == 'web':
            api = self.webapi
        else:
            api = self.appapi
        try:
            self._danmu_info = await api.get_danmu_info(self._room_id)
        except Exception as exc:
            self._logger.warning(f'Failed to update danmu info: {repr(exc)}')
            self._danmu_info = COMMON_DANMU_INFO
            if isinstance(exc, ApiRequestError):
                if exc.code == -352:
                    submit_exception(
                        CookieExpiredException(
                            f"触发风控：{repr(exc)}({exc.code}): {repr(exc)}"
                        )
                    )
                    await asyncio.sleep(300)
                    await self.webapi._update_wbi_key()
        else:
            self._logger.debug('Danmu info updated')

    async def _disconnect(self) -> None:
        self._connected = False
        await self._cancel_heartbeat_task()
        await self._close_websocket()
        self._logger.debug('Disconnected from server')
        await self._emit('client_disconnected')

    async def _close_websocket(self) -> None:
        with suppress(Exception):
            await self._ws.close()

    def _create_heartbeat_task(self) -> None:
        self._heartbeat_task = asyncio.create_task(self._send_heartbeat())
        self._heartbeat_task.add_done_callback(exception_callback)

    async def _cancel_heartbeat_task(self) -> None:
        self._heartbeat_task.cancel()
        with suppress(asyncio.CancelledError):
            await self._heartbeat_task

    @async_task_with_logger_context
    async def _send_heartbeat(self) -> None:
        data = Frame.encode(WS.OP_HEARTBEAT, '')
        while True:
            try:
                await self._ws.send_bytes(data)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if self.stopped or not self._connected:
                    raise asyncio.CancelledError
                self._logger.warning(f'Failed to send heartbeat: {repr(exc)}')
                await self._emit('error_occurred', exc)
                task = asyncio.create_task(self.restart())
                task.add_done_callback(exception_callback)
                break
            await asyncio.sleep(self._HEARTBEAT_INTERVAL)

    async def _create_message_loop(self) -> None:
        self._message_loop_task = asyncio.create_task(
            self._message_loop(self._client_number)
        )
        self._message_loop_task.add_done_callback(exception_callback)
        self._logger.debug('Created message loop')

    async def _terminate_message_loop(self) -> None:
        self._client_number += 1
        self._message_loop_task.cancel()
        with suppress(asyncio.CancelledError):
            await self._message_loop_task
        self._logger.debug('Terminated message loop')

    @async_task_with_logger_context
    async def _message_loop(self, num) -> None:
        self._logger.debug(f'message loop:{num} start')
        while asyncio.current_task() == self._message_loop_task:
            for msg in await self._receive():
                await self._dispatch_message(msg)
        self._logger.debug(f'message loop:{num} exit')

    async def _dispatch_message(self, msg: Dict[str, Any]) -> None:
        await self._emit('danmaku_received', msg)

    async def _receive(self) -> List[Dict[str, Any]]:
        self._reset_retry()

        while True:
            if self.stopped or not self._connected:
                raise asyncio.CancelledError
            try:
                wsmsg = await self._ws.receive(timeout=self._HEARTBEAT_INTERVAL * 2)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                await self._handle_receive_error(e)
                if self.stopped or not self._connected:
                    # 连接已停止或断开，退出循环避免在坏 socket 上无限自旋刷屏
                    raise asyncio.CancelledError
            else:
                if wsmsg.type == aiohttp.WSMsgType.BINARY:
                    if result := await self._handle_data(wsmsg.data):
                        return result
                elif wsmsg.type == aiohttp.WSMsgType.ERROR:
                    await self._handle_receive_error(cast(Exception, wsmsg.data))
                elif wsmsg.type == aiohttp.WSMsgType.CLOSED:
                    msg = 'WebSocket Closed'
                    exc = aiohttp.WebSocketError(self._ws.close_code or 1006, msg)
                    if self._connected:
                        await self._handle_receive_error(exc)
                    else:
                        raise asyncio.CancelledError
                else:
                    await self._handle_receive_error(ValueError(wsmsg))

    async def _handle_data(self, data: bytes) -> Optional[List[Dict[str, Any]]]:
        loop = asyncio.get_running_loop()

        try:
            op, msg = await loop.run_in_executor(None, Frame.decode, data)
            if op == WS.OP_MESSAGE:
                msg = cast(List[str], msg)
                return [json.loads(m) for m in msg]
            elif op == WS.OP_HEARTBEAT_REPLY:
                pass
        except Exception as e:
            self._logger.warning(
                f'Failed to handle data: {repr(e)}, data: {repr(data)}'
            )

        return None

    async def _handle_receive_error(self, exc: Exception) -> None:
        # 停止过程中（stop/restart 并发）socket 已损坏，不再重连也不再刷屏
        if self.stopped:
            raise asyncio.CancelledError
        self._logger.warning(f'Failed to receive message: {repr(exc)}')
        await self._emit('error_occurred', exc)
        if isinstance(exc, asyncio.TimeoutError):
            return
        await self._retry()

    def _reset_retry(self) -> None:
        self._retry_count = 0
        self._retry_delay = 0

    async def _retry(self) -> None:
        if self.stopped:
            return
        if self._retry_count < self._MAX_RETRIES:
            if self._retry_delay > 0:
                self._logger.debug(
                    'Retry after {} second{}'.format(
                        self._retry_delay, 's' if self._retry_delay > 1 else ''
                    )
                )
                await asyncio.sleep(self._retry_delay)
            self._retry_count += 1
            self._retry_delay += 1
            await self.reconnect()
        else:
            raise aiohttp.WebSocketError(1006, 'Over the maximum of retries')


class Frame:
    HEADER_FORMAT = '>IHHII'

    @staticmethod
    def encode(op: int, msg: str) -> bytes:
        body = msg.encode()
        header_length = WS.PACKAGE_HEADER_TOTAL_LENGTH
        packet_length = header_length + len(body)
        ver = WS.HEADER_DEFAULT_VERSION
        seq = WS.HEADER_DEFAULT_SEQUENCE

        header = struct.pack(
            Frame.HEADER_FORMAT,
            packet_length,
            header_length,
            ver,  # protocal version
            op,  # operation
            seq,  # sequence id
        )

        return header + body

    @staticmethod
    def decode(data: bytes) -> Tuple[int, Union[int, str, List[str]]]:
        plen, hlen, ver, op, _ = struct.unpack_from(Frame.HEADER_FORMAT, data, 0)
        body = data[hlen:]

        if op == WS.OP_MESSAGE:
            if ver == WS.BODY_PROTOCOL_VERSION_BROTLI:
                data = brotli.decompress(body)
            elif ver == WS.BODY_PROTOCOL_VERSION_DEFLATE:
                data = zlib.decompress(body)
            elif ver == WS.BODY_PROTOCOL_VERSION_NORMAL:
                pass
            else:
                raise NotImplementedError(f'Unsupported protocol version: {ver}')

            msg_list = []
            offset = 0
            while offset < len(data):
                plen, hlen, ver, op, _ = struct.unpack_from(
                    Frame.HEADER_FORMAT, data, offset
                )
                body = data[hlen + offset : plen + offset]
                msg = body.decode('utf8')
                msg_list.append(msg)
                offset += plen

            return op, msg_list
        elif op == WS.OP_HEARTBEAT_REPLY:
            online_count = cast(int, struct.unpack('>I', body)[0])
            return op, online_count
        elif op == WS.OP_CONNECT_SUCCESS:
            auth_result = body.decode()
            return op, auth_result
        else:
            raise ValueError(f'Unexpected Operation: {op}')


class WS(IntEnum):
    OP_HEARTBEAT = 2
    OP_HEARTBEAT_REPLY = 3
    OP_MESSAGE = 5
    OP_USER_AUTHENTICATION = 7
    OP_CONNECT_SUCCESS = 8
    PACKAGE_HEADER_TOTAL_LENGTH = 16
    PACKAGE_OFFSET = 0
    HEADER_OFFSET = 4
    VERSION_OFFSET = 6
    OPERATION_OFFSET = 8
    SEQUENCE_OFFSET = 12
    BODY_PROTOCOL_VERSION_NORMAL = 0
    BODY_PROTOCOL_VERSION_DEFLATE = 2
    BODY_PROTOCOL_VERSION_BROTLI = 3
    HEADER_DEFAULT_VERSION = 1
    HEADER_DEFAULT_OPERATION = 1
    HEADER_DEFAULT_SEQUENCE = 1
    AUTH_OK = 0
    AUTH_TOKEN_ERROR = -101


class DanmakuCommand(Enum):
    ACTIVITY_MATCH_GIFT = 'ACTIVITY_MATCH_GIFT'
    ANCHOR_LOT_AWARD = 'ANCHOR_LOT_AWARD'
    ANCHOR_LOT_CHECKSTATUS = 'ANCHOR_LOT_CHECKSTATUS'
    ANCHOR_LOT_END = 'ANCHOR_LOT_END'
    ANCHOR_LOT_START = 'ANCHOR_LOT_START'
    ANIMATION = 'ANIMATION'
    BOX_ACTIVITY_START = 'BOX_ACTIVITY_START'
    CHANGE_ROOM_INFO = 'CHANGE_ROOM_INFO'
    CHASE_FRAME_SWITCH = 'CHASE_FRAME_SWITCH'
    COMBO_SEND = 'COMBO_SEND'
    CUT_OFF = 'CUT_OFF'
    DANMU_GIFT_LOTTERY_AWARD = 'DANMU_GIFT_LOTTERY_AWARD'
    DANMU_GIFT_LOTTERY_END = 'DANMU_GIFT_LOTTERY_END'
    DANMU_GIFT_LOTTERY_START = 'DANMU_GIFT_LOTTERY_START'
    DANMU_MSG = 'DANMU_MSG'
    ENTRY_EFFECT = 'ENTRY_EFFECT'
    GUARD_ACHIEVEMENT_ROOM = 'GUARD_ACHIEVEMENT_ROOM'
    GUARD_LOTTERY_START = 'GUARD_LOTTERY_START'
    HOUR_RANK_AWARDS = 'HOUR_RANK_AWARDS'
    LITTLE_TIPS = 'LITTLE_TIPS'
    LIVE = 'LIVE'
    LOL_ACTIVITY = 'LOL_ACTIVITY'
    LUCK_GIFT_AWARD_USER = 'LUCK_GIFT_AWARD_USER'
    MATCH_TEAM_GIFT_RANK = 'MATCH_TEAM_GIFT_RANK'
    MESSAGEBOX_USER_GAIN_MEDAL = 'MESSAGEBOX_USER_GAIN_MEDAL'
    NOTICE_MSG = 'NOTICE_MSG'
    COMMON_NOTICE_DANMAKU = 'COMMON_NOTICE_DANMAKU'
    PK_AGAIN = 'PK_AGAIN'
    PK_BATTLE_CRIT = 'PK_BATTLE_CRIT'
    PK_BATTLE_END = 'PK_BATTLE_END'
    PK_BATTLE_GIFT = 'PK_BATTLE_GIFT'
    PK_BATTLE_PRE = 'PK_BATTLE_PRE'
    PK_BATTLE_PRO_TYPE = 'PK_BATTLE_PRO_TYPE'
    PK_BATTLE_PROCESS = 'PK_BATTLE_PROCESS'
    PK_BATTLE_RANK_CHANGE = 'PK_BATTLE_RANK_CHANGE'
    PK_BATTLE_SETTLE_USER = 'PK_BATTLE_SETTLE_USER'
    PK_BATTLE_SPECIAL_GIFT = 'PK_BATTLE_SPECIAL_GIFT'
    PK_BATTLE_START = 'PK_BATTLE_START'
    PK_BATTLE_VOTES_ADD = 'PK_BATTLE_VOTES_ADD'
    PK_END = 'PK_END'
    PK_LOTTERY_START = 'PK_LOTTERY_START'
    PK_MATCH = 'PK_MATCH'
    PK_MIC_END = 'PK_MIC_END'
    PK_PRE = 'PK_PRE'
    PK_PROCESS = 'PK_PROCESS'
    PK_SETTLE = 'PK_SETTLE'
    PK_START = 'PK_START'
    PREPARING = 'PREPARING'
    RAFFLE_END = 'RAFFLE_END'
    RAFFLE_START = 'RAFFLE_START'
    ROOM_BLOCK_INTO = 'ROOM_BLOCK_INTO'
    ROOM_BLOCK_MSG = 'ROOM_BLOCK_MSG'
    ROOM_BOX_USER = 'ROOM_BOX_USER'
    ROOM_CHANGE = 'ROOM_CHANGE'
    ROOM_KICKOUT = 'ROOM_KICKOUT'
    ROOM_LIMIT = 'ROOM_LIMIT'
    ROOM_LOCK = 'ROOM_LOCK'
    ROOM_RANK = 'ROOM_RANK'
    ROOM_REAL_TIME_MESSAGE_UPDATE = 'ROOM_REAL_TIME_MESSAGE_UPDATE'
    ROOM_REFRESH = 'ROOM_REFRESH'
    ROOM_SILENT_OFF = 'ROOM_SILENT_OFF'
    ROOM_SILENT_ON = 'ROOM_SILENT_ON'
    ROOM_SKIN_MSG = 'ROOM_SKIN_MSG'
    SCORE_CARD = 'SCORE_CARD'
    SEND_GIFT = 'SEND_GIFT'
    SEND_GIFT_V2 = 'SEND_GIFT_V2'
    SEND_TOP = 'SEND_TOP'
    SPECIAL_GIFT = 'SPECIAL_GIFT'
    SUPER_CHAT_ENTRANCE = 'SUPER_CHAT_ENTRANCE'
    SUPER_CHAT_MESSAGE = 'SUPER_CHAT_MESSAGE'
    SUPER_CHAT_MESSAGE_DELETE = 'SUPER_CHAT_MESSAGE_DELETE'
    TV_END = 'TV_END'
    TV_START = 'TV_START'
    USER_TOAST_MSG = 'USER_TOAST_MSG'
    VOICE_JOIN_STATUS = 'VOICE_JOIN_STATUS'
    WARNING = 'WARNING'
    WATCH_LPL_EXPIRED = 'WATCH_LPL_EXPIRED'
    WEEK_STAR_CLOCK = 'WEEK_STAR_CLOCK'
    WELCOME = 'WELCOME'
    WELCOME_GUARD = 'WELCOME_GUARD'
    WIN_ACTIVITY = 'WIN_ACTIVITY'
    WIN_ACTIVITY_USER = 'WIN_ACTIVITY_USER'
    WISH_BOTTLE = 'WISH_BOTTLE'
    GUARD_BUY = 'GUARD_BUY'
    # ...


COMMON_DANMU_INFO: Final[Dict[str, Any]] = {
    "token": "",
    "host_list": [
        {
            "host": "broadcastlv.chat.bilibili.com",
            "port": 2243,
            "wss_port": 443,
            "ws_port": 2244,
        }
    ],
}
