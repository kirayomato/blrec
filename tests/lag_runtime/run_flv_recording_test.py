"""Run real FLVStreamRecorderImpl against a local FLV fixture with stalled segments.

The server sends the fixture in media time and pauses 11s at media timestamps
9s / 20s / 31s. Generate the fixture first with make_flv_fixture.py.

Usage: python run_flv_recording_test.py
Outputs: tmp/lag_runtime/out_flv/, flv_run.log, flv_result.json
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import struct
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

sys.stdout.reconfigure(encoding='utf-8')
sys.stderr.reconfigure(encoding='utf-8')

import blrec.setting  # noqa: F401  avoid circular import
from loguru import logger

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
WORK = os.path.join(ROOT, 'tmp', 'lag_runtime')
FIXTURE = os.path.join(WORK, 'live_fixture.flv')
OUT_DIR = os.path.join(WORK, 'out_flv')
LOG_FILE = os.path.join(WORK, 'flv_run.log')
RESULT_FILE = os.path.join(WORK, 'flv_result.json')

STALLS_MS = [9000, 20000, 31000]
STALL_SEC = 11.0
LAG_THRESHOLD = 10.0

if not os.path.exists(FIXTURE):
    raise SystemExit(
        f'fixture not found: {FIXTURE}; run make_flv_fixture.py first'
    )


def parse_flv_tags(data: bytes):
    offset = struct.unpack('>I', data[5:9])[0]
    head = data[: offset + 4]
    tags = []
    pos = offset + 4
    while pos + 11 <= len(data):
        tag_type = data[pos]
        data_size = int.from_bytes(data[pos + 1 : pos + 4], 'big')
        ts = int.from_bytes(data[pos + 4 : pos + 7], 'big')
        ts_ext = data[pos + 7]
        ts |= ts_ext << 24
        end = pos + 11 + data_size + 4
        if end > len(data):
            break
        tags.append((ts, data[pos:end]))
        pos = end
    return head, tags


HEAD, TAGS = parse_flv_tags(open(FIXTURE, 'rb').read())

state = {
    'connections': 0,
    'stall_events': [],
    'err': None,
}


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
        state['connections'] += 1
        conn_no = state['connections']
        self.send_response(200)
        self.send_header('Content-Type', 'video/x-flv')
        self.send_header('Connection', 'close')
        self.end_headers()
        try:
            self.wfile.write(HEAD)
            self.wfile.flush()
            t0 = time.monotonic()
            credits = 0.0
            stall_idx = 0
            for ts_ms, chunk in TAGS:
                while stall_idx < len(STALLS_MS) and ts_ms >= STALLS_MS[stall_idx]:
                    state['stall_events'].append(
                        {
                            'conn': conn_no,
                            'media_ts_ms': ts_ms,
                            'wall': round(time.monotonic() - t0, 2),
                        }
                    )
                    time.sleep(STALL_SEC)
                    credits += STALL_SEC
                    stall_idx += 1
                target = t0 + ts_ms / 1000.0 + credits
                delay = target - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                self.wfile.write(chunk)
                self.wfile.flush()
            time.sleep(2.0)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            pass
        except Exception as e:  # noqa: BLE001
            state['err'] = repr(e)
        finally:
            self.close_connection = True


class FakeLive:
    def __init__(self, port: int) -> None:
        self.room_id = 12345678
        now = int(time.time())
        self.user_info = SimpleNamespace(name='TestStreamer', uid=10001)
        self.room_info = SimpleNamespace(
            room_id=self.room_id,
            title='LagMonitor runtime test',
            area_name='厅',
            parent_area_name='测试',
            live_start_time=now - 100,
            live_status=1,
        )
        self.headers = {'User-Agent': 'blrec-lag-test'}
        self._url = f'http://127.0.0.1:{port}/live.flv'

    async def get_live_stream_url(self, *args, **kwargs):
        return [self._url]

    async def get_timestamp(self):
        return int(time.time())

    async def check_connectivity(self):
        return True


class DummyMonitor:
    pass


async def main() -> None:
    from blrec.exception.exception_center import ExceptionCenter
    from blrec.core.flv_stream_recorder_impl import FLVStreamRecorderImpl

    if os.path.isdir(OUT_DIR):
        shutil.rmtree(OUT_DIR)
    if os.path.exists(LOG_FILE):
        os.remove(LOG_FILE)
    os.makedirs(OUT_DIR, exist_ok=True)
    logger.remove()
    logger.add(sys.stderr, level='INFO')
    logger.add(LOG_FILE, level='DEBUG', encoding='utf-8')

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    live = FakeLive(port)

    recorder = FLVStreamRecorderImpl(
        live=live,
        live_monitor=DummyMonitor(),
        out_dir=OUT_DIR,
        path_template='{roomid}/{uname}',
        read_timeout=60,
    )
    monitor = recorder._lag_monitor
    monitor._lag_threshold = LAG_THRESHOLD
    # 记录通知/重拉事件
    events = []
    exc_center = ExceptionCenter.get_instance()
    sub_exc = exc_center.exceptions.subscribe(
        lambda e: events.append(
            {
                't': round(time.monotonic(), 2),
                'type': type(e).__name__,
                'restart': getattr(e, 'restart', None),
                'msg': str(e),
            }
        )
    )
    sub_lag = monitor.lagging.subscribe(
        lambda lag: events.append(
            {'t': round(time.monotonic(), 2), 'event': 'lagging', 'lag': lag}
        )
    )
    samples = []
    started = time.monotonic()

    async def sampler():
        while True:
            samples.append(
                {
                    'wall': round(time.monotonic() - started, 2),
                    'lag': round(monitor.lag, 2),
                    'media_rate': round(monitor.media_rate, 1),
                    'stalled': getattr(monitor, '_stalled', None),
                    'stalled_wall': round(getattr(monitor, '_stalled_wall', 0), 2),
                    'credited': round(getattr(monitor, '_wall_credited_until', 0), 2),
                }
            )
            await asyncio.sleep(0.5)

    sampler_task = asyncio.create_task(sampler())
    t_start = time.monotonic()
    await recorder.start()
    expected_total = TAGS[-1][0] / 1000.0 + STALL_SEC * len(STALLS_MS)
    await asyncio.sleep(expected_total + 4.0)
    sampler_task.cancel()
    try:
        await sampler_task
    except asyncio.CancelledError:
        pass
    await recorder.stop()
    sub_exc.dispose()
    sub_lag.dispose()
    server.shutdown()

    lag_values = [s['lag'] for s in samples]
    files = []
    for root, dirs, names in os.walk(OUT_DIR):
        for n in names:
            p = os.path.join(root, n)
            files.append({'path': p, 'size': os.path.getsize(p)})
    result = {
        'duration_wall': round(time.monotonic() - t_start, 2),
        'expected_stream_wall': round(expected_total, 2),
        'stall_events': state['stall_events'],
        'connections': state['connections'],
        'server_error': state['err'],
        'lag_min': min(lag_values) if lag_values else None,
        'lag_max': max(lag_values) if lag_values else None,
        'lag_samples': [s for s in samples if s['wall'] % 5.0 < 0.55],
        'events': events,
        'lag_restart_times': list(recorder.lag_restart_times),
        'files': files,
        'lag_samples_all': samples,
    }
    with open(RESULT_FILE, 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(
        json.dumps(
            {k: v for k, v in result.items() if k != 'lag_samples_all'},
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == '__main__':
    asyncio.run(main())
