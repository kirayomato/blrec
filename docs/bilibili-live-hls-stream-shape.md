# B 站直播 HLS 流形态实测

`RecordingLagMonitor` 的 HLS 源头枯竭判定依赖「相邻分片完成的间隔」，因此需要知道真实 HLS
流的 EXTINF、分片大小和下载耗时分布。本文记录一次真实直播间采样结果。

## 结论

- 该房间 HLS（`http_hls` / `fmp4` / `avc`）的 playlist 窗口为 6–10 段，EXTINF 以 **1.00s**
  为主，约 20% 为 **0.16s** 的碎片段；1s 分片约 230–320 KB（约 2.0 Mbps）。
- 健康网络下单个分片下载耗时 p99 0.43s、max 0.51s，相邻分片完成间隔 p99 0.94s、max 0.94s
  （受 1s 段节奏限制）。
- 与 `RecordingLagMonitor` 的停滞确认阈值（连续低字节段 ≥8s，且完成间隔需跨过 8s 后的
  下一个 5s tick，即约 **8–13s**）相比有 8–10 倍余量。要触发误判，需要：
  - 吞吐掉到约 **25–40 KB/s（约 200–320 kbps）**，即流码率的 10–15% 以下；
  - 或单段进入重试/校验循环，把一次完成间隔拉长到 8s 以上。

## 测试条件

- 房间 `1986461465`，开播中；Web 接口 `/xlive/web-room/v2/index/getRoomPlayInfo`，
  参数 `protocol=0,1&format=0,1,2&codec=0,1&qn=10000&platform=web&ptype=8`，
  服务端降级为 `current_qn=250`。
- 取 `protocol_name=http_hls`、`format_name=fmp4`、`codec_name=avc` 的第一个 host。
- 用 `requests.Session`（`timeout=5`）模拟 `SegmentFetcher`：轮询 index.m3u8，按 sequence
  串行下载新分片；从首次播放列表的最后一段开始跟播，不补历史。
- 持续 60 秒；单次采样、单个 CDN 节点、健康网络。

首次抓到的 index.m3u8：

```
#EXTM3U
#EXT-X-VERSION:7
#EXT-X-START:TIME-OFFSET=0
#EXT-X-MEDIA-SEQUENCE:130940360
#EXT-X-TARGETDURATION:1
#EXT-X-MAP:URI="h1798160705.m4s"
#EXT-BILI-AUX:44280b|K|4cd09|9b1a5e9a
#EXTINF:1.00,4cd09|9b1a5e9a
130940360.m4s
#EXT-BILI-AUX:442bb1|N|37b8d|c3c45d1d
#EXTINF:1.00,37b8d|c3c45d1d
130940361.m4s
#EXT-BILI-AUX:442f99|N|39090|78fc9635
#EXTINF:1.00,39090|78fc9635
130940362.m4s
#EXT-BILI-AUX:443381|N|3917e|d9537ae4
#EXTINF:1.00,3917e|d9537ae4
130940363.m4s
#EXT-BILI-AUX:443769|N|9614|2061dd1d
#EXTINF:0.16,9614|2061dd1d
130940364.m4s
#EXT-BILI-AUX:443852|K|4e3e5|b7d1432b
#EXTINF:1.00,4e3e5|b7d1432b
130940365.m4s
```

`#EXTINF` 逗号后的 `4cd09|9b1a5e9a` 是分片大小（十六进制）和 CRC32，即
`SegmentFetcher` 用来校验 `len(data)` 与 crc 的 `seg.title` 前两段。

## 实测数据（60 秒，73 个分片）

| 项目 | 结果 |
|---|---|
| playlist 段数 | 6–10 |
| EXTINF | `{1.0: 58, 0.16: 15}` |
| 下载失败/异常 | 0 |
| 声明大小 == 实际大小 | 73/73 |
| 分片大小（字节） | min 34,086 / p50 233,966 / p90 315,970 / p99 334,242 / max 387,665 |
| 每媒体秒字节数 | 均值 253,488 B/s ≈ 2.03 Mbps |
| 单段下载耗时（s） | min 0.056 / p50 0.228 / p90 0.298 / p99 0.429 / max 0.510 |
| 相邻完成间隔（s） | min 0.0 / p50 0.705 / p90 0.941 / p99 0.943 / max 0.944 |
| playlist 轮询耗时（s） | p50 0.034 / p95 0.037 / max 0.291 |

单段下载耗时序列（s）：

```
0.242 0.056 0.293 0.214 0.214 0.216 0.058 0.284 0.214 0.198 0.213 0.056 0.510
0.208 0.224 0.216 0.060 0.289 0.219 0.231 0.219 0.056 0.321 0.215 0.217 0.273
0.058 0.288 0.209 0.216 0.217 0.056 0.358 0.218 0.227 0.220 0.058 0.279 0.296
0.229 0.231 0.061 0.310 0.234 0.236 0.241 0.057 0.306 0.247 0.237 0.239 0.059
0.298 0.231 0.266 0.231 0.061 0.303 0.250 0.230 0.228 0.058 0.289 0.232 0.429
0.239 0.058 0.290 0.224 0.220 0.237 0.061 0.298
```

相邻完成间隔序列（s）：

```
0.237 0.000 0.706 0.937 0.706 0.703 0.234 0.470 0.939 0.703 0.941 0.238 0.236
0.942 0.706 0.704 0.234 0.704 0.705 0.942 0.000 0.705 0.706 0.705 0.938 0.704
0.236 0.471 0.940 0.711 0.712 0.236 0.707 0.706 0.708 0.705 0.237 0.705 0.705
0.704 0.705 0.235 0.706 0.706 0.703 0.944 0.239 0.471 0.707 0.706 0.941 0.000
0.704 0.707 0.943 0.000 0.706 0.708 0.707 0.943 0.706 0.236 0.470 0.941 0.472
0.709 0.235 0.705 0.728 0.942 0.711 0.000
```

## 复现脚本

保存为 `observe_hls.py`：

```python
import os
import statistics
import time
from urllib.parse import urljoin

import requests

ROOM = int(os.environ.get('PROBE_ROOM', '1986461465'))
DURATION = float(os.environ.get('PROBE_DURATION', '60'))
H = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120 Safari/537.36',
    'Referer': f'https://live.bilibili.com/{ROOM}',
    'Origin': 'https://live.bilibili.com',
}


def pick_hls_url():
    data = requests.get(
        'https://api.live.bilibili.com/xlive/web-room/v2/index/getRoomPlayInfo',
        params={
            'room_id': ROOM, 'protocol': '0,1', 'format': '0,1,2', 'codec': '0,1',
            'qn': 10000, 'platform': 'web', 'ptype': 8,
        },
        headers=H, timeout=15,
    ).json()
    for stream in data['data']['playurl_info']['playurl']['stream']:
        if stream['protocol_name'] != 'http_hls':
            continue
        for fmt in stream['format']:
            if fmt['format_name'] != 'fmp4':
                continue
            for codec in fmt['codec']:
                if codec['codec_name'] != 'avc':
                    continue
                info = codec['url_info'][0]
                return info['host'] + codec['base_url'] + info['extra']
    raise SystemExit('no http_hls/fmp4/avc url')


def parse_playlist(text):
    segments, duration, media_seq = [], None, None
    entries = []
    for line in (l.strip() for l in text.splitlines() if l.strip()):
        if line.startswith('#EXT-X-MEDIA-SEQUENCE:'):
            media_seq = int(line.split(':', 1)[1])
        elif line.startswith('#EXTINF:'):
            d, _, title = line.split(':', 1)[1].partition(',')
            duration, entries = float(d), (float(d), title)
        elif line.startswith('#'):
            continue
        else:
            entries = entries or (None, '')
            segments.append({'uri': line, 'dur': entries[0], 'title': entries[1]})
            entries = []
    if media_seq is not None:
        for i, seg in enumerate(segments):
            seg['seq'] = media_seq + i
    return segments


def pct(values, q):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round((len(ordered) - 1) * q))]


def main():
    url = pick_hls_url()
    base = url.rsplit('/', 1)[0] + '/'
    sess = requests.Session()
    seen, queue, results = set(), [], []
    start = time.perf_counter()
    last_done = None
    while time.perf_counter() - start < DURATION:
        try:
            resp = sess.get(url, headers=H, timeout=5)
            playlist = parse_playlist(resp.text)
        except Exception as exc:
            print('playlist error:', repr(exc))
            time.sleep(0.5)
            continue
        for seg in playlist:
            if seg['seq'] not in seen:
                seen.add(seg['seq'])
                queue.append(seg)
        if last_done is None and queue:
            # 从最新一段开始跟播，不补历史
            keep = queue[-1]['seq']
            queue = [queue[-1]]
            seen.update(s['seq'] for s in playlist if s['seq'] != keep)
        while queue and time.perf_counter() - start < DURATION:
            seg = queue.pop(0)
            t0 = time.perf_counter()
            gap = None if last_done is None else t0 - last_done
            try:
                data = sess.get(urljoin(base, seg['uri']), headers=H, timeout=5).content
            except Exception as exc:
                print('segment error:', seg['seq'], repr(exc))
                time.sleep(0.2)
                continue
            t1 = time.perf_counter()
            last_done = t1
            results.append({
                'seq': seg['seq'], 'dur': seg['dur'],
                'declared': int(seg['title'].split('|')[0], 16) if seg['title'] else None,
                'actual': len(data), 'dl': t1 - t0, 'gap': gap,
            })
        time.sleep(0.2)

    dls = [r['dl'] for r in results]
    gaps = [r['gap'] for r in results if r['gap'] is not None]
    sizes = [r['actual'] for r in results]
    durs = [r['dur'] for r in results]
    print('segments', len(results), 'errors', sum(1 for r in results if r['actual'] is None))
    print('EXTINF', {d: durs.count(d) for d in sorted(set(durs))})
    print('size min/p50/p90/p99/max',
          min(sizes), pct(sizes, 0.5), pct(sizes, 0.9), pct(sizes, 0.99), max(sizes))
    print('dl p50/p90/p99/max',
          pct(dls, 0.5), pct(dls, 0.9), pct(dls, 0.99), max(dls))
    print('gap p50/p90/p99/max',
          pct(gaps, 0.5), pct(gaps, 0.9), pct(gaps, 0.99), max(gaps))
    print('declared mismatch',
          sum(1 for r in results if r['declared'] and r['declared'] != r['actual']))


if __name__ == '__main__':
    main()
```

## 对落后监控判定的含义

- `RecordingLagMonitor` 确认 HLS 源头停滞需要 `low_wall >= stall_duration`（默认 8s）。每次
  `_update()`（5s tick 或分片完成）追加样本，回溯连续低字节区间；分片完成时字节和媒体同时跳变，
  回溯链在此断开。因此确认点落在分片完成后 ≥8s 的第一个 5s tick，**相邻分片完成间隔需约 8–13s**
  （取决于完成时刻在 tick 网格上的相位）。
- 该房间 1s 段、健康网络完成间隔 ≤0.94s，距触发线 8–10 倍。分片大小 p50 234KB，要让单段耗时拖到
  8–13s，吞吐需降至约 18–29 KB/s；p90 316KB 对应 24–40 KB/s。
- 更现实的触发路径是 `SegmentFetcher` 的重试：单段 `timeout=5` 读超时、`for _ in range(3)` 完整性
  重下、`_fetch_segment` 的 tenacity 重试（退避最长 10s、总时长上限 60s），任一组合都可能把一次完成
  间隔拉到 8s 以上。期间没有新样本、字节与媒体都不动，与真实源头停滞在观测量上完全同构。
- 不建议用调大 `stall_duration` 规避：真实源头停滞时长没有下限，调到 10s 量级会把 10–60s 的真实
  断流豁免掉，误报会回来。区分两类事件的唯一可用信号是「分片是否在途」，现已接入为
  `SegmentFetcher.fetching` → `RecordingLagMonitor(fetching_provider=...)`。

## 局限

- 单房间、60 秒、单 CDN 节点、健康网络；未观测弱网/限速下的完成间隔分布。
- 请求未登录，`qn` 被降到 250；登录后的高画质流分片更大，触发误判所需的吞吐阈值也按比例更高。
- 采样脚本的轮询间隔约 0.2s，与 `PlaylistFetcher` 实际刷新节奏不同；对完成间隔的结论只受
  1s 段节奏约束，不受轮询快慢影响。
- 只测了 `http_hls`/`fmp4`/`avc`；`ts` 格式与 `hevc` 未测。
