"""Run real FLVStreamRecorderImpl against a real live room through a local relay.

Relay modes:
  throttle - forward buffered upstream data at a fixed byte rate (45 KB/s)
  stall    - hold back forwarded data for 12-23s and 28-39s (source stall simulation)
  drop     - discard upstream data during the windows, resume at the next tag boundary
             (recovery skips the gap, source timestamps jump forward; first connection only)

Usage: LAG_TEST_ROOM=<room_id> python run_relay_live_test.py <throttle|stall|drop> [duration_seconds]
Room defaults to 1986461465 when LAG_TEST_ROOM is unset.
Outputs: tmp/lag_runtime/out_relay_<mode>/, relay_<mode>.log, relay_<mode>_result.json
Requires ffprobe in PATH or set FFPROBE to its path.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import struct
import subprocess
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from queue import Empty, SimpleQueue
from types import SimpleNamespace

sys.stdout.reconfigure(encoding='utf-8')
sys.stderr.reconfigure(encoding='utf-8')

import blrec.setting  # noqa: F401  avoid circular import
import requests
from loguru import logger

ROOM = int(os.environ.get('LAG_TEST_ROOM', '1986461465'))
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120 Safari/537.36'
PAGE_HEADERS = {
    'User-Agent': UA,
    'Referer': f'https://live.bilibili.com/{ROOM}',
    'Origin': 'https://live.bilibili.com',
}

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
WORK = os.path.join(ROOT, 'tmp', 'lag_runtime')

LAG_THRESHOLD = 10.0
RATE_GAP_DURATION = 10.0
REPEAT_INTERVAL = 30.0
READ_TIMEOUT = 60
LOG_INTERVAL = 5.0

STALL_PLAN = [(12.0, 23.0), (28.0, 39.0)]  # (pause_start, pause_end) relative to first forwarded byte
STALL_DURATION = 50.0
THROTTLE_BPS = 45000.0  # bytes/sec (~360 kbps), about 0.5x live stream (~60-90 KB/s)
THROTTLE_MAX_DURATION = 80.0
THROTTLE_GRACE_AFTER_RESTART = 6.0


def fetch_upstream_urls() -> list[str]:
    r = requests.get(
        'https://api.live.bilibili.com/xlive/web-room/v2/index/getRoomPlayInfo',
        params={
            'room_id': ROOM,
            'protocol': '0,1',
            'format': '0,1,2',
            'codec': '0,1',
            'qn': 10000,
            'platform': 'web',
            'ptype': 8,
        },
        headers=PAGE_HEADERS,
        timeout=15,
    )
    data = r.json()
    if data.get('code') != 0:
        raise RuntimeError(f'getRoomPlayInfo failed: {data.get("code")} {data.get("message")}')
    urls = []
    for s in data['data']['playurl_info']['playurl']['stream']:
        if s['protocol_name'] != 'http_stream':
            continue
        for f in s['format']:
            if f['format_name'] != 'flv':
                continue
            for c in f['codec']:
                if c['codec_name'] != 'avc':
                    continue
                for u in c['url_info']:
                    urls.append(u['host'] + c['base_url'] + u['extra'])
    if not urls:
        raise RuntimeError('no http_stream/flv/avc url')
    return urls


class RelayState:
    def __init__(self, mode: str) -> None:
        self.mode = mode
        self.lock = threading.Lock()
        self.connections = 0
        self.records: list[dict] = []

    def add_record(self, rec: dict) -> None:
        with self.lock:
            self.records.append(rec)


class FlvTagAligner:
    """Re-slice raw FLV bytes at complete-tag boundaries."""

    def __init__(self) -> None:
        self.buf = bytearray()
        self.pending_header = True

    def feed(self, data: bytes) -> tuple[bytes, int | None, int | None]:
        self.buf.extend(data)
        prefix = b''
        if self.pending_header:
            if len(self.buf) < 13:
                return b'', None, None
            prefix = bytes(self.buf[:13])
            del self.buf[:13]
            self.pending_header = False

        n = len(self.buf)
        end = 0
        first_ts: int | None = None
        last_ts: int | None = None
        while end + 11 <= n:
            size = int.from_bytes(self.buf[end + 1 : end + 4], 'big')
            total = 11 + size + 4
            if end + total > n:
                break
            ts = int.from_bytes(self.buf[end + 4 : end + 7], 'big') | (
                self.buf[end + 7] << 24
            )
            if first_ts is None:
                first_ts = ts
            last_ts = ts
            end += total

        if end == 0:
            return (prefix, None, None) if prefix else (b'', None, None)
        out = prefix + bytes(self.buf[:end])
        del self.buf[:end]
        return out, first_ts, last_ts


class Relay:
    def __init__(
        self,
        urls: list[str],
        mode: str,
        *,
        throttle_bps: float = THROTTLE_BPS,
        pauses: list[tuple[float, float]] | None = None,
    ) -> None:
        self.upstream_urls = urls
        self.mode = mode
        self.throttle_bps = throttle_bps
        self.pauses = pauses or []
        self.state = RelayState(mode)
        relay = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                if not self.path.startswith('/live.flv'):
                    self.send_response(404)
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                relay._serve(self)

        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.httpd.daemon_threads = True
        self.httpd.block_on_close = False
        self.port = self.httpd.server_address[1]
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()

    @property
    def url(self) -> str:
        return f'http://127.0.0.1:{self.port}/live.flv'

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    def _pick_upstream(self, rec: dict) -> str | None:
        """Probe upstream candidates, refetching the play URL list when hosts are dead."""
        errors: list[tuple[str, object]] = []
        urls = list(self.upstream_urls)
        for _ in range(6):
            for candidate in urls:
                host = candidate.split('/')[2]
                try:
                    resp = requests.get(candidate, headers=PAGE_HEADERS, stream=True, timeout=6)
                    try:
                        ok = resp.status_code == 200
                        first = next(resp.iter_content(512), b'') if ok else b''
                    finally:
                        resp.close()
                    if ok and first:
                        if errors:
                            rec['probe_errors'] = errors
                        return candidate
                    errors.append((host, resp.status_code))
                except Exception as e:  # noqa: BLE001
                    errors.append((host, repr(e)[:120]))
            time.sleep(0.5)
            try:
                urls = fetch_upstream_urls()
                self.upstream_urls = urls
            except Exception as e:  # noqa: BLE001
                errors.append(('api', repr(e)[:120]))
        rec['upstream_error'] = {'probe_failed': errors}
        return None

    def _serve(self, handler: BaseHTTPRequestHandler) -> None:
        with self.state.lock:
            self.state.connections += 1
            conn_no = self.state.connections
        rec = {
            'conn': conn_no,
            'start_wall': round(time.time(), 3),
            'upstream_url': None,
            'upstream_status': None,
            'upstream_error': None,
            'upstream_bytes': 0,
            'sent_bytes': 0,
            'discarded_bytes': 0,
            'downstream_error': None,
            'forward_gaps': [],
            'end_wall': None,
        }
        self.state.add_record(rec)
        q: SimpleQueue = SimpleQueue()
        stop_conn = threading.Event()
        reader_done = threading.Event()

        def reader(url: str) -> None:
            try:
                with requests.get(url, headers=PAGE_HEADERS, stream=True, timeout=10) as resp:
                    rec['upstream_status'] = resp.status_code
                    resp.raise_for_status()
                    for chunk in resp.iter_content(8192):
                        if stop_conn.is_set():
                            break
                        if not chunk:
                            continue
                        rec['upstream_bytes'] += len(chunk)
                        q.put(chunk)
            except Exception as e:  # noqa: BLE001
                rec['upstream_error'] = repr(e)
            finally:
                reader_done.set()

        url = self._pick_upstream(rec)
        if url is None:
            rec['end_wall'] = round(time.time(), 3)
            try:
                handler.send_response(502)
                handler.send_header('Content-Length', '0')
                handler.end_headers()
            except OSError:
                pass
            return
        rec['upstream_url'] = url.split('/')[2]

        reader_thread = threading.Thread(target=reader, args=(url,), daemon=True)
        reader_thread.start()

        sent = 0
        try:
            handler.send_response(200)
            handler.send_header('Content-Type', 'video/x-flv')
            handler.send_header('Connection', 'close')
            handler.end_headers()
            handler.close_connection = True

            t0 = None
            pause_idx = 0
            paused_start = None
            chunks: deque[bytes] = deque()
            chunk_ts: deque[tuple[int | None, int | None]] = deque()
            aligner = FlvTagAligner() if self.mode == 'drop' else None
            last_write_wall = None
            last_sent_ts: int | None = None
            ts_before: int | None = None
            pending_gap: dict | None = None
            discarded_in_pause = 0
            while True:
                now = time.monotonic()
                try:
                    while True:
                        chunk = q.get_nowait()
                        if aligner is not None:
                            block, first_ts, last_ts = aligner.feed(chunk)
                            if block:
                                chunks.append(block)
                                chunk_ts.append((first_ts, last_ts))
                        else:
                            chunks.append(chunk)
                except Empty:
                    pass
                if not chunks:
                    if reader_done.is_set() and q.empty():
                        break
                    time.sleep(0.005)
                    continue

                if t0 is None:
                    t0 = now

                allow = 1 << 30
                if self.mode == 'stall':
                    if pause_idx < len(self.pauses):
                        ps, pe = self.pauses[pause_idx]
                        rel = now - t0
                        if ps <= rel < pe:
                            if paused_start is None:
                                paused_start = (
                                    last_write_wall if last_write_wall is not None else now
                                )
                            time.sleep(0.01)
                            continue
                        if rel >= pe:
                            pause_idx += 1
                            if paused_start is not None:
                                rec['forward_gaps'].append(
                                    {
                                        'gap_start': round(max(paused_start - t0, 0.0), 2),
                                        'gap_end': round(now - t0, 2),
                                        'gap_sec': round(now - paused_start, 2),
                                    }
                                )
                                paused_start = None
                elif self.mode == 'drop':
                    if conn_no == 1 and pause_idx < len(self.pauses):
                        ps, pe = self.pauses[pause_idx]
                        rel = now - t0
                        if ps <= rel < pe:
                            if paused_start is None:
                                paused_start = (
                                    last_write_wall if last_write_wall is not None else now
                                )
                                ts_before = last_sent_ts
                            if chunks:
                                n_discard = sum(len(c) for c in chunks)
                                rec['discarded_bytes'] += n_discard
                                discarded_in_pause += n_discard
                                chunks.clear()
                                chunk_ts.clear()
                            time.sleep(0.01)
                            continue
                        if rel >= pe:
                            pause_idx += 1
                            if paused_start is not None:
                                gap = {
                                    'gap_start': round(max(paused_start - t0, 0.0), 2),
                                    'gap_end': round(now - t0, 2),
                                    'gap_sec': round(now - paused_start, 2),
                                    'discarded_bytes': discarded_in_pause,
                                    'ts_before': ts_before,
                                    'ts_after': None,
                                    'ts_jump_ms': None,
                                }
                                rec['forward_gaps'].append(gap)
                                pending_gap = gap
                                paused_start = None
                                discarded_in_pause = 0
                elif self.mode == 'throttle':
                    # +8192 初始信用，避免首个 chunk 必须等满 0.27s
                    allowed = int((now - t0) * self.throttle_bps) + 8192 - sent
                    if allowed <= 0:
                        time.sleep(0.005)
                        continue
                    allow = allowed

                while allow > 0 and chunks:
                    c = chunks[0]
                    ts_meta = None
                    if len(c) <= allow:
                        data = c
                        chunks.popleft()
                        if aligner is not None:
                            ts_meta = chunk_ts.popleft()
                    else:
                        data = c[:allow]
                        chunks[0] = c[allow:]
                    handler.wfile.write(data)
                    handler.wfile.flush()
                    n = len(data)
                    sent += n
                    allow -= n
                    last_write_wall = time.monotonic()
                    if ts_meta is not None:
                        first_ts, last_ts = ts_meta
                        if first_ts is not None:
                            if pending_gap is not None:
                                pending_gap['ts_after'] = first_ts
                                if last_sent_ts is not None:
                                    pending_gap['ts_jump_ms'] = first_ts - last_sent_ts
                                pending_gap = None
                            if last_ts is not None:
                                last_sent_ts = last_ts
                if allow <= 0:
                    time.sleep(0.005)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, OSError) as e:
            rec['downstream_error'] = type(e).__name__
        finally:
            stop_conn.set()
            rec['sent_bytes'] = sent
            rec['end_wall'] = round(time.time(), 3)
            # 记录最后一个 pause 是否实际造成断流窗口
            reader_thread.join(0.5)


class FakeLive:
    def __init__(self, room_id: int, url: str) -> None:
        self.room_id = room_id
        now = int(time.time())
        self.user_info = SimpleNamespace(name='TestStreamer', uid=10001)
        self.room_info = SimpleNamespace(
            room_id=room_id,
            title='Relay lag test',
            area_name='厅',
            parent_area_name='测试',
            live_start_time=now - 3600,
            live_status=1,
        )
        self.headers = {'User-Agent': UA}
        self._url = url

    async def get_live_stream_url(self, *args, **kwargs):
        return [self._url]

    async def get_timestamp(self):
        return int(time.time())

    async def check_connectivity(self):
        return True


class DummyMonitor:
    pass


def ffprobe_duration(path: str) -> float | None:
    exe = os.environ.get('FFPROBE') or shutil.which('ffprobe')
    if exe is None:
        return None
    try:
        p = subprocess.run(
            [exe, '-v', 'error', '-show_entries', 'format=duration', '-of', 'default=nw=1:nk=1', path],
            capture_output=True,
            text=True,
            timeout=20,
        )
        out = p.stdout.strip()
        return round(float(out), 3) if out else None
    except Exception:  # noqa: BLE001
        return None


async def run(mode: str, duration_arg: float | None) -> None:
    from blrec.exception.exception_center import ExceptionCenter
    from blrec.core.flv_stream_recorder_impl import FLVStreamRecorderImpl

    mode = mode.lower()
    assert mode in ('throttle', 'stall', 'drop'), mode

    out_dir = os.path.join(WORK, f'out_relay_{mode}')
    log_file = os.path.join(WORK, f'relay_{mode}.log')
    result_file = os.path.join(WORK, f'relay_{mode}_result.json')
    if os.path.isdir(out_dir):
        shutil.rmtree(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    if os.path.exists(log_file):
        os.remove(log_file)

    urls = fetch_upstream_urls()
    print('upstream hosts:', [u.split('/')[2] for u in urls], flush=True)
    relay = Relay(
        urls,
        mode,
        pauses=STALL_PLAN if mode in ('stall', 'drop') else None,
    )
    live = FakeLive(ROOM, relay.url)

    logger.remove()
    logger.add(sys.stderr, level='INFO')
    logger.add(log_file, level='DEBUG', encoding='utf-8')

    recorder = FLVStreamRecorderImpl(
        live=live,
        live_monitor=DummyMonitor(),
        out_dir=out_dir,
        path_template='{roomid}/{uname}',
        read_timeout=READ_TIMEOUT,
    )
    monitor = recorder._lag_monitor
    monitor._lag_threshold = LAG_THRESHOLD
    monitor._repeat_interval = REPEAT_INTERVAL
    monitor._interval = LOG_INTERVAL
    if mode == 'throttle':
        monitor._rate_gap_duration = RATE_GAP_DURATION

    t_start = time.monotonic()
    t_start_epoch = time.time()
    events: list[dict] = []
    exc_center = ExceptionCenter.get_instance()

    def on_exc(e: BaseException) -> None:
        events.append(
            {
                'wall': round(time.monotonic() - t_start, 2),
                'type': type(e).__name__,
                'restart': getattr(e, 'restart', None),
                'lag': getattr(e, 'lag', None),
                'rate': getattr(e, 'rate', None),
                'media_rate': getattr(e, 'media_rate', None),
                'msg': str(e),
            }
        )

    sub_exc = exc_center.exceptions.subscribe(on_exc)
    sub_lag = monitor.lagging.subscribe(
        lambda lag: events.append(
            {'wall': round(time.monotonic() - t_start, 2), 'event': 'lagging', 'lag': round(lag, 2)}
        )
    )

    samples: list[dict] = []

    def snapshot() -> dict:
        return {
            'wall': round(time.monotonic() - t_start, 2),
            'lag': round(monitor.lag, 2),
            'media_rate': round(monitor.media_rate, 1),
            'stalled_wall': round(monitor._stalled_wall, 2),
            'credited_until': round(monitor._wall_credited_until, 2),
            'stalled': monitor._stalled,
            'window_dl_rate': monitor._window_dl_rate,
            'restarts': len(recorder.lag_restart_times),
            'relay_conns': relay.state.connections,
            'dl_count': recorder._dl_statistics.count,
        }

    async def sampler() -> None:
        while True:
            samples.append(snapshot())
            await asyncio.sleep(0.5)

    sampler_task = asyncio.create_task(sampler())

    await recorder.start()
    if mode == 'throttle':
        max_dur = duration_arg if duration_arg else THROTTLE_MAX_DURATION
        restarted_at = None
        while time.monotonic() - t_start < max_dur:
            await asyncio.sleep(0.25)
            if restarted_at is None and len(recorder.lag_restart_times) > 0:
                restarted_at = time.monotonic()
            if restarted_at is not None and time.monotonic() - restarted_at >= THROTTLE_GRACE_AFTER_RESTART:
                break
            with relay.state.lock:
                if relay.state.connections > 0 and all(
                    r.get('end_wall') is not None and r.get('upstream_error') for r in relay.state.records
                ):
                    break
    else:
        sleep_for = duration_arg if duration_arg else STALL_DURATION
        while time.monotonic() - t_start < sleep_for:
            await asyncio.sleep(0.25)

    await recorder.stop()
    sampler_task.cancel()
    try:
        await sampler_task
    except asyncio.CancelledError:
        pass
    sub_exc.dispose()
    sub_lag.dispose()
    relay.close()

    files = []
    for root, dirs, names in os.walk(out_dir):
        for n in names:
            if n.lower().endswith('.flv'):
                p = os.path.join(root, n)
                files.append(
                    {
                        'path': p,
                        'size': os.path.getsize(p),
                        'duration': ffprobe_duration(p),
                    }
                )

    lags = [s['lag'] for s in samples]
    with relay.state.lock:
        records = [dict(r) for r in relay.state.records]
    restart_epochs = list(recorder.lag_restart_times)
    result = {
        'mode': mode,
        'room': ROOM,
        'params': {
            'lag_threshold': LAG_THRESHOLD,
            'rate_gap_duration': RATE_GAP_DURATION if mode == 'throttle' else None,
            'repeat_interval': REPEAT_INTERVAL,
            'throttle_bps': THROTTLE_BPS if mode == 'throttle' else None,
            'stall_pauses': STALL_PLAN if mode in ('stall', 'drop') else None,
        },
        'duration_wall': round(time.monotonic() - t_start, 2),
        'lag_min': min(lags) if lags else None,
        'lag_max': max(lags) if lags else None,
        'lag_last': lags[-1] if lags else None,
        'relay': {
            'connections': relay.state.connections,
            'records': records,
        },
        'events': events,
        'restart_times': [round(t - t_start_epoch, 2) for t in restart_epochs],
        'restart_count': len(restart_epochs),
        'final': snapshot(),
        'files': files,
        'samples': samples,
    }
    with open(result_file, 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    summary = {k: v for k, v in result.items() if k != 'samples'}
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    mode_arg = sys.argv[1] if len(sys.argv) > 1 else 'throttle'
    dur_arg = float(sys.argv[2]) if len(sys.argv) > 2 else None
    asyncio.run(run(mode_arg, dur_arg))
