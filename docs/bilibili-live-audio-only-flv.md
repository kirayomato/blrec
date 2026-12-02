# 下载 B 站直播的纯音频 FLV

B 站的 App 端播放地址接口支持 `only_audio=1`，可以让服务端只下发音频 tag，带宽降到音频码率量级。
本文记录参数、签名、可运行脚本和实测结果。

## 结论

- 纯音频流**仍然是 FLV 容器**，只是文件里没有 VideoTag，FLV header 的 `type_flag = 4`（仅音频）。
- 接口返回的 stream/format/codec 结构与普通请求完全一致，`base_url` 也相同（`..._2500.flv`），
  **只能靠请求参数区分，不能靠 URL**。
- 实测同一房间同一时刻：纯音频 290 kbps，音视频 1350 kbps，省约 78%（该画质是未登录下的 qn=250，原画差距更大）。

## 前提

- 必须走 **App 接口** `/xlive/app-room/v2/index/getRoomPlayInfo`，并带 App 签名。
  Web 接口 `/xlive/web-room/v2/index/getRoomPlayInfo` 没有 `only_audio` 参数，传了也不生效。
- 必须 `platform=android`、`mobi_app=android`。

## 请求参数

| 参数 | 值 | 说明 |
|---|---|---|
| `room_id` | 房间号 | 真实房间号，不是短号 |
| `qn` | `10000` / `400` / `250` / `150` / `80` | 未登录会被服务端降到 `250` |
| `protocol` | `0,1` | 0=http_stream(FLV)，1=http_hls |
| `format` | `0,1,2` | 0=flv，1=ts，2=fmp4 |
| `codec` | `0,1` | 0=avc，1=hevc |
| `only_audio` | `1` | 只下发音频 |
| `only_video` | `0` | 与 `only_audio` 互斥，同时为 1 的行为未验证 |
| `platform` | `android` | 固定，不能是 `web` |
| `http` | `1` | 返回 http 协议的地址 |
| `ts` | 当前秒级时间戳 | 参与签名 |
| `sign` | MD5 | 见下 |

签名算法：

```
params 加入 appkey -> 按 key 字典序排序 -> urlencode(doseq=True)
sign = md5(query + appsec).hexdigest()
最终查询串 = 原 query + "&sign=" + sign
```

App 端固定的 appkey / appsec（社区整理，公开）：

```
appkey = 1d8b6e7d45233436
appsec = 560c52ccd288fed045859ed18bffd973
```

## 可运行脚本

纯标准库取地址，下载用 `curl`（见「坑」一节：直连 urllib 容易被 CDN 断开）。

```python
import gzip
import hashlib
import json
import subprocess
import sys
import time
import urllib.parse
import urllib.request

APPKEY = '1d8b6e7d45233436'
APPSEC = '560c52ccd288fed045859ed18bffd973'
UA = (
    'Mozilla/5.0 BiliDroid/6.64.0 (bbcallen@gmail.com) os/android '
    'mobi_app/android build/6640400 channel/bili innerVer/6640400 '
    'osVer/6.0.1 network/2'
)


def build_playinfo_url(room_id, qn=10000, only_audio=True):
    params = {
        'actionKey': 'appkey',
        'appkey': APPKEY,
        'build': '6640400',
        'channel': 'bili',
        'codec': '0,1',
        'device': 'android',
        'device_name': 'Unknown',
        'disable_rcmd': '0',
        'dolby': '1',
        'format': '0,1,2',
        'free_type': '0',
        'http': '1',
        'mask': '0',
        'mobi_app': 'android',
        'need_hdr': '0',
        'no_playurl': '0',
        'only_audio': '1' if only_audio else '0',
        'only_video': '0',
        'platform': 'android',
        'play_type': '0',
        'protocol': '0,1',
        'qn': qn,
        'room_id': room_id,
        'ts': int(time.time()),
    }
    params = dict(sorted(params.items()))  # appkey 在字典序里排第二位，正好
    query = urllib.parse.urlencode(params, doseq=True)
    params['sign'] = hashlib.md5((query + APPSEC).encode()).hexdigest()
    return (
        'https://api.live.bilibili.com/xlive/app-room/v2/index/getRoomPlayInfo?'
        + urllib.parse.urlencode(params)
    )


def fetch_playinfo(url):
    req = urllib.request.Request(url, headers={'User-Agent': UA})
    with urllib.request.urlopen(req, timeout=15) as resp:
        raw = resp.read()
        if resp.headers.get('Content-Encoding') == 'gzip':
            raw = gzip.decompress(raw)  # 不主动要 gzip 也可能收到 gzip
    return json.loads(raw.decode('utf-8'))


def pick_flv_urls(data):
    """返回所有可用 CDN 上的 flv 地址，第一个失败时换下一个。"""
    urls = []
    playurl = data['data']['playurl_info']['playurl']
    for stream in playurl['stream']:
        if stream['protocol_name'] != 'http_stream':
            continue
        for fmt in stream['format']:
            if fmt['format_name'] != 'flv':
                continue
            for codec in fmt['codec']:
                if codec['codec_name'] != 'avc':
                    continue
                for item in codec['url_info']:
                    urls.append(item['host'] + codec['base_url'] + item['extra'])
    if not urls:
        raise RuntimeError('no flv url in response')
    return urls


def download(url, path, seconds=15):
    """直播流是无限长的，用 -m 限时；返回下载字节数，非 FLV 内容返回 0。"""
    cmd = [
        'curl', '-s', '-m', str(seconds), '-o', path,
        '-w', '%{size_download}',
        '-H', 'User-Agent: ' + UA,
        '-H', 'Referer: https://live.bilibili.com/',
        url,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=seconds + 20)
    size = int(result.stdout.strip() or 0)
    if size > 0:
        with open(path, 'rb') as f:
            # CDN 拒绝时返回的是 HTML 错误页，不是 FLV 头
            if f.read(3) != b'FLV':
                return 0
    return size


if __name__ == '__main__':
    room_id = int(sys.argv[1]) if len(sys.argv) > 1 else 545068
    out = sys.argv[2] if len(sys.argv) > 2 else 'audio.flv'

    data = fetch_playinfo(build_playinfo_url(room_id))
    if data.get('code') != 0:
        raise SystemExit(f"api error: {data.get('code')} {data.get('message')}")
    if not data['data'].get('playurl_info'):
        raise SystemExit('房间未开播或不下发播放地址')

    # CDN 节点会拒绝连接，逐个换 host 重试
    for attempt in range(3):
        for url in pick_flv_urls(data):
            print('flv url:', url[:120], '...')
            got = download(url, out)
            if got > 0:
                print('downloaded bytes:', got)
                raise SystemExit(0)
        time.sleep(2)
    raise SystemExit('all cdn hosts failed')
```

用法（保存为 `download_audio.py`）：

```bash
python download_audio.py 545068 audio.flv
```

## 验证拿到的是纯音频

```bash
ffprobe -v error -show_entries stream=codec_type,codec_name,sample_rate,channels \
        -of csv=p=0 audio.flv
# 期望输出类似：aac,audio,48000,2   —— 没有 video 行
```

更直接的判据是 FLV header 和 tag 构成：

```python
from blrec.flv.io import FlvReader

with open('audio.flv', 'rb') as f:
    reader = FlvReader(f)
    header = reader.read_header()
    tags = reader.read_tags()
    audio = video = 0
    for tag in tags:
        if type(tag).__name__ == 'AudioTag':
            audio += 1
        elif type(tag).__name__ == 'VideoTag':
            video += 1

print(header.type_flag)          # 4 = 仅音频，5 = 音视频
print(header.has_video())        # False
print(audio, video)              # video 恒为 0
```

## 实测数据

同一房间（545068）、同一时刻、各拉 15 秒，用首尾音频 tag 的时间戳换算码率：

| 项目 | `only_audio=1` | `only_audio=0` |
|---|---|---|
| FLV header `type_flag` | 4 | 5 |
| tag 构成 | audio=979, video=0, script=1 | audio=974, video=624, script=1 |
| 覆盖媒体时长 | 20.86 s | 20.75 s |
| 下载字节 | 755,229 | 3,501,650 |
| 实际码率 | **290 kbps** | **1350 kbps** |

音频参数：AAC 48 kHz 双声道。

注意「覆盖时长 > 实际拉流时长」—— CDN 有缓冲，短时间内会追赶式下发，所以码率要用
`字节数 × 8 ÷ 首尾音频时间戳差` 计算，不能用「字节数 ÷ 拉流墙钟时间」，否则会偏高。

## 坑

1. **CDN 会直接断连或回 403**。`urllib` / `requests` 直连 `*.bilivideo.com` 常报
   `RemoteDisconnected`、`ConnectionResetError(10054)`，同一条 URL 换 `curl` 就正常。
   同一出口短时间反复拉流后，CDN 会改回 `403 Forbidden` 的 HTML 页（`openresty`），
   此时要冷却一段时间或换出口。**下载后必须校验前 3 字节是 `FLV`**，
   否则会把 150 字节的错误页当成成功结果。
2. **响应可能是 gzip**，即使没在 `Accept-Encoding` 里声明。必须判断 `Content-Encoding` 再解压。
3. **URL 带 `expires`**，大约几十分钟后失效。断流重连必须重新请求播放地址，不能复用。
4. **流是无限长的**，任何下载都要限时或限量，否则永远不结束。
5. **未登录会被降级**：请求 `qn=10000` 实际返回 `current_qn=250`，`accept_qn` 也按降级后的列表给出。
   音频码率是否随 qn 变化未验证（本次两次请求都被降到 250，无法对比）。
6. **`base_url` 不变**。纯音频和普通流的地址都是 `..._2500.flv`，只能看请求参数，
   或者下载后看 header / tag 构成。
7. **HLS 没有独立音轨**。ts 和 fmp4 的 m3u8 里没有 `#EXT-X-MEDIA:TYPE=AUDIO`，
   无法靠挑音轨实现纯音频，只能走 `only_audio`。

## 在 blrec 里使用的注意点

- `AppApi.get_room_play_infos()` 已经带 `only_audio` / `only_video` 形参，但整个代码库没有调用方，
  目前只是能力在、没接线。
- **不能只把参数传下去**：`flv/operators/sort.py` 以视频关键帧划分 GOP，纯音频流没有关键帧，
  tag 会全部滞留在 `gop_tags` 里。用真实样本喂 3000 个 tag，只输出 1 个 header，其余全部积压 ——
  录像文件是空的，内存持续增长。
- 同类依赖视频的环节还有：`flv/operators/limit.py`（按关键帧算分段）、`JoinPointExtractor`（找切分点）、
  `Analyser` 的 keyframes metadata（为空时后处理会警告）、`stream_param_holder.rotate_api_platform()`
  会切到 web 平台（切过去就退回带视频的流）。
- `SpaceReclaimer` 的竖屏判定是 `height > width`，纯音频分辨率 0x0 会被当成横屏。
