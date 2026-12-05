# 录制落后直播监控 — 交接说明

> 状态：落后监控部分已提交（`380987c`）；直播流选路策略（第 12 节）为后续追加，**尚未提交**。
> 两者都**未在实际环境中跑过**（本地无 venv 与运行依赖，仅做 `py_compile` 与纯逻辑模拟）。

---

## 1. 问题背景

### 1.1 现象

一份 2026-12-01 的运行日志（`blrec_2026-10-22_20-57-57_928124.2026-12-01_00-10-24_216516.log`）中，多个分段出现「文件时长远小于实际录制墙钟」：

| 房间 | 分段起始 | 墙钟 | 媒体时长 | 收益率 |
|---|---|---|---|---|
| 27628019 | 12-01 17:31 | 148.6m | 76.0m | **51.1%** |
| 1727071052 | 12-01 20:57 | 75.0m | 11.9m | **15.9%** |
| 23075997 | 12-01 16:06 | 91.8m | 80.1m | 87.2% |
| 1713546334 | 12-01 20:04 | 169.1m | 169.2m | 100.1% |
| 23075997 | 12-01 22:32 | 86.0m | 86.0m | 100.0% |

### 1.2 根因结论：单连接入向吞吐不足，不是磁盘

排除磁盘的依据：

- 每次 remux 5GB 文件约 3 分钟完成（`speed=74.1x`），折算读写 15–28 MB/s；单路 8.3 Mbps 录制只需 ~1 MB/s。
- 最严重的那段（27628019，148 分钟）期间全场只有它一路在录，无 remux、无清理任务，磁盘几乎空闲，仍然只收到 51%。
- 全日志 0 条写盘失败、空间不足、IO 异常记录。

指向网络侧的证据：

- 24 次 `ReadTimeoutError`（`read timeout=3`），全部指向 `d1--ov-gotcha07.bilivideo.com`。
- 三次异常文件的切段点正好是三次 `Cancel concat due to video sequence header changed`（重连后 CDN 返回 `_bluray.flv` 二压流，SPS 变化）。
- 握手正常（`Requesting live stream` → `Response received` 普遍 0.13–0.5s），但吞吐只有 1.1–4.3 Mbps。
- **同一时刻同一节点，不同房间待遇不同**：20:04–22:53 的 1713546334 稳定 4.11 Mbps / 100%，20:57–22:12 的 1727071052 只有 0.95 Mbps / 16%。说明是本机总带宽之外的因素 —— 单流限速（CDN 对海外 `ov-` 节点）或 TCP 单流窗口/BDP 受限（跨境 RTT 200ms 时，3.5 Mbps 只需 88KB 窗口即可解释）。
- 与码率强相关：4.1 Mbps 的流 100% 正常，8.1 Mbps 的 87%，6.9 Mbps 的 51%，6.0 Mbps 的 16%。

### 1.3 为什么原有代码发现不了

这是本次改造的真正动机 —— 用户反馈「画面缺失的地方并没有 log 掉线」：

1. **TCP 只降速不丢字节**，连接保持、时间戳连续、无空洞，因此没有任何错误可记录。27628019 那 148 分钟里只有 1 条 WARNING（就是最后被踢掉的那次）。
2. **时间戳检测器判不出来**：`flv/operators/fix.py::is_ts_incontinuous` 的容差只有 1ms，只对「跳变」报警；匀速落后不产生跳变。
3. **FLV 路径没有「应该录多久」的概念**：`read_tag → write_tag` 同步落盘，文件时长恒等于收到的媒体时长。`Analyser.duration` 只喂给 `RecordingMonitor` 判断中断/恢复，从不与墙钟比较；唯一能上报丢失的 `on_duration_lost` 只有 HLS 侧订阅（`segments_lost` 只给片数不给秒），FLV 从未调用。所以 `Total duration lost` 在全日志中是 0 条。

丢失的 72 分钟发生在 19:59:36 那次超时重连：FLV 不可 seek，CDN 只给当前直播点 + GOP 缓存（日志里稳定 2141–2143 个 tag），断点到重连之间未读到的内容永久作废。

---

## 2. 本次交付的能力

| 能力 | 触发 | 去向 |
|---|---|---|
| 进度日志 | 每 60s（FLV 每个 tag 都算，日志按 60s 节流） | 日志文件，`DEBUG` 级 |
| 落后通知 | 落后 ≥ 60s，同一轮最多每 10 分钟一次 | `ExceptionCenter` → 邮件 / Telegram / Bark 等已启用 notifier |
| 自动重启 | 落后 ≥ 60s，两次重启间隔 ≥ 10 分钟 | `StreamRecorderImpl.restart()` 断流重拉 |
| 线路轮换 | 每次重启 / 每次连接错误 | `StreamURLResolver.rotate_routes()` 切下一条 URL，见第 12 节 |
| 网页可视化 | 实时 | 列表状态栏 + 详情面板，10s 黄 / 30s 红 |

日志形态：

```
DEBUG | 27628019 - Recording progress: 3.53 Mbps, recorded 01:16:01, elapsed 02:28:37, behind 01:12:36
WARNING | 27628019 - Recording lagged behind the live stream by 01:12:36 (recorded 01:16:01 in 02:28:37, room 27628019)
WARNING | 27628019 - Recording lagged behind by 4320s, requesting restart
```

> 文件日志 sink 恒为 `DEBUG`（`logging/configure_logging.py:82`，`BLREC_TRACE` 时升为 `TRACE`），控制台级别由设置项决定（默认 `DEBUG`）。所以 `Recording progress` 一定会落盘，但控制台可能看不到。

---

## 3. 代码结构

### 3.1 新增：`src/blrec/core/operators/recording_lag_monitor.py`

一个类干三件事：算落后、发日志/通知、发重启信号。为了同时支持两种流格式，内部拆成「统一核心 + 两种喂数据方式」。

```
                         ┌──────────────────────────────┐
  FLV: tag.timestamp ───▶│                              │
                         │  _update(media)              │──▶ 每 60s: logger.debug 进度
  HLS: EXTINF 累计   ───▶│  lag = elapsed - (media-base) │──▶ ≥60s: submit_exception
       + 5s 定时采样      │                              │──▶ ≥60s 且 60s 内增 ≥10s:
                         └──────────────────────────────┘        lagging.on_next()（节流 600s）
```

重启触发时会再补发一条异常通知，与 `lagging` 同一 tick 发出；若该 tick 本就该通知，则只发一条。落后达到两倍阈值（默认 120s）时跳过增长确认直接请求重启，但仍受 600s 节流。

关键成员：

| 成员 | 作用 |
|---|---|
| `lag` | 当前落后秒数（滚动值） |
| `lagging: Observable[float]` | 达到重启阈值且延迟仍在增长时发出信号 |
| `reset()` | 复位起点、偏移、日志/通知节流与增长采样；**不复位 `_last_restart_wall`** |
| `__call__(source)` | FLV 管道运算符 |
| `attach(duration_updated, duration_provider, file_closed)` | HLS 数据绑定 |
| `start()` / `stop()` | HLS 的 5 秒定时采样线程 |

**基线机制**：第一次拿到 media 时记录 `_start_wall` 与 `_media_base`，落后量 = `elapsed - (media - base)`。这样 HLS 从 live edge 起录天然带的那十几秒不会被算成「落后」，FLV 重连后新段的时间戳归零也不会。

### 3.2 FLV 模式

挂载位置：`flv_stream_recorder_impl.py::_run()` 的管道里，`_analyser` 之后、`_dumper` 之前 —— 看到的是即将写盘的时间戳。

```python
self._prober, self._injector, self._analyser,
self._lag_monitor,          # ← 新增
self._dumper, self._rec_statistics, self._progress_bar,
```

- 每个 tag 调一次 `_update(offset + ts/1000)`，天然密集，不需要定时器。
- 遇到 `FlvHeader`（只在重连时出现）把上一段 `_last_ts` 累进 `_media_offset`，因为每段首帧时间戳从 0 开始。
- `is_script_tag` 直接透传，不参与计算。
- `on_completed` 把 `lag` 归零。

### 3.3 HLS 模式

数据源是 `PlaylistDumper.duration`（EXTINF 累加，`hls/operators/playlist_dumper.py:56`），`HLSStreamRecorderImpl.__init__` 里 `attach` 三个信号：

```python
self._lag_monitor.attach(
    self._playlist_dumper.duration_updated,   # 每写完一个分片
    lambda: self._playlist_dumper.duration,   # 当前文件已累计时长
    self._playlist_dumper.file_closed,        # 切文件前
)
```

三个必答的细节：

1. **切文件不丢账**：`PlaylistDumper._reset()` 会在文件开关时把 `_duration` 清零，所以在 `file_closed`（该信号在 `_close_file()` 内、`_reset()` 之前同步发出）把当前 `duration` 累进 `_duration_base`。采样值 = `base + 当前文件 duration`。
2. **不能只靠事件驱动**：HLS 分片是**串行**下载（`_segment_fetcher` → `_segment_dumper` 单线程，没有 `merge`/`flat_map`），一片卡住就一个事件都不来 —— 而「卡住」正是最需要报警的场景。所以 `start()` 起一个 5 秒周期的 daemon 线程采样。
3. **生命周期**：`_on_start` 里 `reset()` + `start()`，`_on_stop` 里 `stop()` + `reset()`。重启时 `_do_stop` → `_do_start` 会重新走这两个钩子。

### 3.4 自动重启链路

```
RecordingLagMonitor.lagging
        │  （采集线程 / 定时线程）
        ▼
StreamRecorderImpl._on_lagging(lag)
        │  self._run_coroutine(self.restart())   ← 只提交，不等待
        ▼
StreamRecorderImpl.restart()
        ▼
_do_restart():  async with _stopped_lock:
                    if _stopped or _restarting: return
                    _restarting = True
                    await _do_stop()     # 断连、关文件、管线线程退出
                    await _do_start()    # 重新取流地址（可能换 CDN）、从直播点起录
                    _restarting = False
```

三个必须保住的不变量：

1. **不能阻塞**：`_emit_event()` 内部是 `_call_coroutine(...).result()`，会阻塞调用线程。而 `_do_stop()` 又在事件循环里 `run_in_executor(thread.join)` 等同一个线程 —— 用 `_emit_event` 发事件必然互等死锁。所以 `_on_lagging` 走 `_run_coroutine()`，异常交给 future 的 done callback 记日志。
2. **不能让上层以为录制结束**：`_do_stop` → `_dispose` → `_on_completed` 会发 `stream_recording_completed`，`Recorder` 收到后会把整场录制（含弹幕、后处理）停掉。所以 `_on_completed` 里加了 `if not self._restarting` 抑制。
3. **失败兜底**：`restart()` 捕获异常后，在**锁外**补发 `stream_recording_completed`，让上层正常收尾（锁内 emit 会与上层 `stop()` 抢同一把锁而死锁），然后继续抛出。

**重启节流**：`_last_restart_wall` 故意不随 `reset()` 清空。因为重启后落后量立即归零，若链路依旧很慢，1 分钟后又会到 60s；不记住上次重启时间就会反复切文件。

### 3.5 属性透传

```
FLVStreamRecorderImpl.rec_lag  ─┐
HLSStreamRecorderImpl.rec_lag  ─┼─▶ StreamRecorder.rec_lag ─▶ Recorder.rec_lag ─▶ RecordTask.status
StreamRecorderImpl.rec_lag=0.0 ─┘        （包装层代理）        （门面转发）      ─▶ TaskStatus.rec_lag
                                                                                          │
                                                                              GET /api/v1/tasks/data
                                                                                          ▼
                                                                            前端 1 秒轮询，状态栏/详情渲染
```

`StreamRecorderImpl.rec_lag` 返回 `0.0` 只是无实现时的兜底，两个子类都已覆写。注意链路有**两层包装**：`StreamRecorder` 和 `Recorder` 都要各自转发 `rec_lag`，漏掉任意一层都会让 `task.status` 抛 `AttributeError`（曾漏过 `Recorder` 一层）。

---

## 4. 改动清单

### 后端

| 文件 | 改动 |
|---|---|
| `core/operators/recording_lag_monitor.py` | **新增**。`RecordingLagMonitor` + `RecordingLaggingError` |
| `core/operators/__init__.py` | 导出 `RecordingLagMonitor` |
| `core/flv_stream_recorder_impl.py` | 构造 monitor、订阅 `lagging`、插入管道、覆写 `rec_lag`、启停时 `reset()` |
| `core/hls_stream_recorder_impl.py` | 构造 + `attach` + 订阅 `lagging`、覆写 `rec_lag`、启停时 `start/stop/reset` |
| `core/stream_recorder_impl.py` | `restart()` / `_do_restart()` / `_on_lagging()` / `_on_restart_finished()`、`_restarting` 抑制 `_on_completed`、`rec_lag` 基类兜底 |
| `core/stream_recorder.py` | `rec_lag` 属性代理 |
| `core/recorder.py` | `rec_lag` 门面转发（`Recorder` → `StreamRecorder`） |
| `task/models.py` | `TaskStatus.rec_lag: float = 0.0` |
| `task/task.py` | 填充 `rec_lag=self._recorder.rec_lag` |

### 前端

| 文件 | 改动 |
|---|---|
| `webapp/src/app/tasks/shared/task.model.ts` | `TaskStatus.rec_lag: number` |
| `.../status-display/*.{html,scss}` | 列表状态栏：`rec_lag >= 10` 显示「落后 h:mm:ss」，`>= 30` 转红 |
| `.../task-recording-detail/*.{html,scss}` | 详情面板新增「落后直播」统计项，同样 10 黄 / 30 红 |

### 第 12 节追加（选路策略，未提交）

| 文件 | 改动 |
|---|---|
| `core/operators/stream_url_resolver.py` | `rotate_routes()` 落地为环形轮换；`_pick_index` / `_next_index`；`reset()` 保留 `_last_host` |
| `core/operators/connection_error_handler.py` | 新增可选 `stream_url_resolver`，ConnectionError 时先 `rotate_routes()` 再等待重连 |
| `core/operators/request_exception_handler.py` | 403/404 改为先 rotate 再 reset；其余可重试异常也 rotate |
| `hls/operators/segment_fetcher.py` | `_before_retry` 顺序改为先 rotate 再 reset |
| `hls/operators/playlist_resolver.py` | `_before_retry` 补 `rotate_routes()` |
| `core/operators/stream_parser.py` | 注入 resolver，`EOFError` / `FlvDataError` 时 `rotate_routes()`（`codec 12` 除外） |
| `core/flv_stream_recorder_impl.py` | 构造 `StreamParser` 时注入 resolver |
| `core/stream_recorder_impl.py` | 构造 `ConnectionErrorHandler` 时注入 resolver |

### 文档

`AGENTS.md`：`core/` 段落补了 `RecordingLagMonitor` 与 `StreamURLResolver` 职责；Gotchas 增加「录制重启必须非阻塞地切回事件循环」「换线路必须先 rotate 再 reset」两条。

---

## 5. 配置项

后端阈值全部集中在 `RecordingLagMonitor.__init__`（`src/blrec/core/operators/recording_lag_monitor.py:53`）：

| 参数 | 默认 | 含义 |
|---|---|---|
| `lag_threshold` | `60.0` | 落后多少秒触发异常通知，同时也是进入重启判定的门槛 |
| `repeat_interval` | `600.0` | 通知节流与重启节流共用的最小间隔（重启节流跨 `reset()` 保持） |
| `restart_growth_window` | `60.0` | 判定延迟是否仍在增长的采样窗口（秒） |
| `restart_growth` | `10.0` | 一个窗口内落后量至少增加多少秒才触发重启 |
| `interval` | `60.0` | 进度日志间隔 |
| `tick_interval` | `5.0` | HLS 定时采样周期（FLV 不用） |

复位条件：落后回落到阈值一半以下（30s）时清空通知节流，允许下一轮重新提醒；回落到 `lag_threshold` 以下时清空增长采样，重新计时。延迟超过阈值但一个窗口内不再增长（或增量不足）时不重启；达到 `2 × lag_threshold`（默认 120s）时跳过增长确认直接重启，仍受 `repeat_interval` 节流。

前端阈值是模板里的**硬编码字面量**（`>= 10` 黄、`>= 30` 红），与后端不同源。要统一得把阈值做成接口字段，本次未做。

---

## 6. 部署

```bash
# 1) 前端构建（outputPath 直接指向 src/blrec/data/webapp）
cd webapp && npm run build

# 2) 重启 blrec
```

无需改配置文件、无需数据库迁移。

---

## 7. 验证状态与建议的验证步骤

**已验证**：`python -m py_compile` 全部通过；`TaskStatus` 构造与 `rec_lag` 默认值导入正常。

**未验证**：线程交互、重启时序、HLS 定时器、前端渲染 —— 本地没有 venv 与运行依赖。

建议上线后按顺序看：

1. 正常录制时，日志每 60 秒出现 `Recording progress: ... behind 00:00:0x`，数字应在个位数。若起步就是十几秒，说明基线没吃到，检查首帧/首片时序。
2. 详情面板「落后直播」数值与日志 `behind` 一致（前端 1 秒轮询，最多滞后 1 秒）。
3. 人为制造落后（低码率限速、或用 `tc` 限速）到 30s 以上：确认变红、`Recording lagged behind` 出现、10 秒内连接被重建（日志 `Stopping stream recorder` → `Starting stream recorder`，且**没有** `stream_recording_completed` 导致任务停掉）。
4. 重启后确认新文件正常生成、旧文件进后处理、弹幕文件未中断。
5. HLS 路径切 `stream_format=ts` 复测一遍，重点看切文件（filesize/duration limit）时 `behind` 是否突然掉一截 —— 若掉，说明 `file_closed` / `file_opened` 之间有双计。

---

## 8. 已知限制与副作用

1. **落后触发的重启保留统计**。`_on_lagging` 走 `restart(keep_statistics=True)`，`_do_start()` 在重启时调用 `Statistics.resume()`（保留累计字节数与 `_start_time`），页面上「录制用时 / 录制总计」不再跳回 0；`rec_rate` / `dl_rate` 会因重连短暂掉速。手动重启（`restart()` 默认参数）仍清零。
2. **每次重启切一个新视频文件**，旧文件按正常完成流程进后处理（转 mp4）。链路持续很慢时最多每 10 分钟切一个。
3. **HLS 首个分片落盘前 `rec_lag` 为 0**（没有基准）；若一开始就完全拉不到分片，只能靠 `NoNewSegments` 那批 warning 与 `disconnection_timeout` 发现。
4. **HLS 切文件瞬间可能短暂少算**：`_on_file_closed` 把 `duration` 累进 `base` 后，`PlaylistDumper` 的 `duration` 要到 `file_opened` 才归零，这段窗口内 `base + provider()` 会双计一个文件的时长。窗口是两个同步回调之间的极短时间，且下次 `file_opened` 后即恢复；只在恰好在窗口内采样时可见。若要彻底消除，可在 `_on_file_closed` 里同时把 provider 置空直到下一次 `duration_updated`。
5. **通知与重启阈值都是 60s**，实际是同时触发（先通知、后重启），不是两级。
6. **`restart` 失败会终止本场录制**（补发 `stream_recording_completed`）。这是有意的：留在「以为在录、其实没数据」的半停状态更糟。日志里搜 `Failed to restart stream recorder`。
7. **`_monitor.on_completed` 里写 `self._lag = 0.0` 没加锁**（`recording_lag_monitor.py:270`），与定时线程读存在理论竞态。CPython 下 float 赋值是原子的，实际无影响，但严格来说应由锁保护。
8. **前端 10/30 是硬编码**，改后端阈值不会同步改颜色。
9. **HLS 分片是串行下载**，不是并行多连接。它相对 FLV 的优势在于：单片指数退避重试、失败后 `rotate_routes()` 换线路、丢一片只丢几秒而非整段缓冲、`seq` 号可判定漏片 —— 而不是「绕过单流窗口」。

---

## 9. 后续可做（按性价比）

1. **量化链路，确认是限速还是窗口**：录制时 `iftop` / `nethogs` 看入向；`ss -tinm dst :443` 看 `cwnd` / `rtt` / `retrans`；4 条并发 curl 同一 flv 地址看总和是否线性增长。
   - 总和 ≈ 4×单条 → 单流受限（限速或窗口）
   - 总和 ≈ 单条 → 出口封顶
2. **`read_timeout` 3 → 10 或 30**（设置项合法值 3/5/10/30/60/180/300/600）。减少无谓重连，避免每次掉线丢掉缓冲区与 GOP 缓存。
3. **换 HLS**：`stream_format` 改 `ts` / `fmp4`。抗抖动粒度远好于 FLV 一断丢一段。
4. **降码率或降并发**：`quality_number=10000`（原画）对 1440p 要 7–8 Mbps，降到 400/250 是最省事的止血。
5. `buffer_size` 8K → 1M 减少写 syscall（本次不是瓶颈，顺手）。
6. **阈值可配置化**：把 10/30 从模板挪到接口字段，或至少在 `TaskStatus` 里带上阈值。
7. **前端趋势图**：`rec_lag` 目前只有瞬时值；若要画曲线，需要后端保留最近 N 个采样点或前端自行累积。

---

## 10. 分析方法与脚本

本次结论由三个脚本产出，都在 `tmp/`，可直接对新日志重跑：

| 脚本 | 产出 |
|---|---|
| `tmp/log_analyze.py` | 分段墙钟 vs 媒体时长 vs 收益率对比表 |
| `tmp/log_lat.py` | `Requesting live stream` → `Response received` 的 RTT 统计 |
| `tmp/log_rate.py` | 各分段内容码率、实际入向速率、收益率 |

常用排查 grep：

```bash
L=your.log
grep "Recording progress\|requesting restart\|Recording lagged" "$L"    # 本次新增
grep "Timestamp incontinuous\|Timestamp rebounded" "$L"                 # 时间戳跳变
grep "Cancel concat" "$L"                                               # 切段原因
grep "ReadTimeoutError" "$L"                                            # 拉流超时
grep "Total duration lost" "$L"                                         # 仅 HLS 有
```

---

## 11. 回滚

两批改动相互独立，可分别回滚：

- **落后监控**（已提交于 `380987c`）：还原 14 个文件，无数据迁移、无配置兼容问题；前端需重新 `npm run build`。
- **选路策略**（第 12 节，未提交）：还原上表中 8 个文件即可，`git checkout -- src/blrec/core/operators/stream_url_resolver.py src/blrec/core/operators/stream_parser.py src/blrec/core/operators/connection_error_handler.py src/blrec/core/operators/request_exception_handler.py src/blrec/core/flv_stream_recorder_impl.py src/blrec/hls/operators/segment_fetcher.py src/blrec/hls/operators/playlist_resolver.py src/blrec/core/stream_recorder_impl.py`。回滚后 `rotate_routes()` 回到空实现，行为与原来一致（即不轮换），不影响录制。

若只想关掉自动重启而保留日志与可视化，最小改法是把 `lag_threshold` 调到一个不可能达到的值（如 `1e9`），无需动代码结构；但这样也会同时关掉异常通知。

若只想关掉轮换，把各调用点的 `rotate_routes()` 去掉即可（`ConnectionErrorHandler.on_error`、两处 `_before_retry`、`StreamParser._before_retry`），resolver 会退回「每次重拉地址、按 `_pick_index()` 选第一条」的原始行为。

---

## 12. 附：直播流选路策略

### 12.1 为什么需要

原代码里 `StreamURLResolver` 已经有一套轮换的骨架（`_stream_urls` / `_url_index` / `rotate_routes()`），但 `rotate_routes()` 是 `pass`，而它被三处调用。等于所有「换线路」的意图都落在了空处。

三个具体后果：

1. `__call__` 开头 `self.reset()` 把 `_url_index` 归零，**每次重启都回到第一个 URL**。
2. 读超时的重试由 `ConnectionErrorHandler` 负责，它不认识 resolver，**重试全程复用同一条线路**。
3. `sort_by_host()` 固定把 `gotcha04` 排最前，于是每次重启都优先落回同一个节点。

这也是 12-01 那份日志里 `gotcha07` 连续被用了十几个小时的原因之一。

### 12.2 策略

**纯环形轮换**：不记失败、不拉黑，不增加重启耗时。

选择算法：

- **首次 / 换了节点**：`_last_host` 为空，或它不在新列表里，选第一条。
- **之后**：从 `_last_host` 在列表中的位置**再往后一条**开始，末条环绕回第一条。
- **轮换**：`rotate_routes()` 直接切 `(current + 1) % len(_stream_urls)`；候选只有一条时清空 `_stream_params`，让下次重拉 API。

`reset()` 清空当前线路（URL / params / 候选列表 / 下标），但**保留** `_last_host`，否则每次重启都会失忆、退回第一个节点。

不做失败记忆的原因：B 站每次返回的通常只是同一节点的 A/B 两台，拉黑其中一台等于强制另一台，收益有限；而主播下播同样表现为断流，容易误伤。轮换本身已经保证「不会反复撞同一台」。

### 12.3 触发点

| 场景 | 触发位置 | 行为 |
|---|---|---|
| 重启拉流（落后 / 手动） | `__call__` → `reset()` | 保留 `_last_host`，重拉 API 后从下一个开始 |
| 读超时、连接中断 | `ConnectionErrorHandler.on_error` | `rotate_routes()` 换线路，等待连通后重试新线路 |
| HTTP 403/404（签名失效） | `RequestExceptionHandler._before_retry` | 先 `rotate_routes()` 再 `reset()`，强制重取地址 |
| HLS 分片连续失败 | `SegmentFetcher._before_retry` | 同上 |
| HLS 长时间无新分片 | `PlaylistResolver._before_retry` | 同上 |
| FLV 解析阶段 EOF / 数据损坏 | `StreamParser._before_retry` | `rotate_routes()` 换线路；`codec 12` 例外，走降码率不轮换 |

`StreamParser` 这一处是后补的：FLV 的 EOF 与 `FlvDataError` 由解析器自己的 `retry` 吞掉，既不经过 `ConnectionErrorHandler` 也不经过 `RequestExceptionHandler`，所以此前即使想换线路，也没有人调 `rotate_routes()`。补上之后，FLV 的四条错误路径（连接中断、403/404、读超时、解析中断）都会换线路。

`_before_retry` 里仍是「先 rotate 再 reset」：反过来 `_stream_urls` 已被清空，`rotate_routes()` 只剩「清空 `_stream_params`、下次重拉 API」这一条路，多一次 API 调用，而新列表若仍只有一条就回到了原点。

为什么 `ConnectionErrorHandler` 也要改：读超时（`urllib3.ReadTimeoutError`）不是 `requests.exceptions.ConnectionError`，它会被 `RequestExceptionHandler` 接住；但真正的 `ConnectionError` 会在 `ConnectionErrorHandler` 内部被无限重试吞掉，永远到不了下游。两侧各管一类异常，不会重复轮换。

### 12.4 日志

```
INFO  Rotating stream url to 2/2: https://d1--ov-gotcha07b.bilivideo.com/...
INFO  No alternative stream url, will request a new one on the next attempt
```

排查时搜 `Rotating stream url` 即可还原整个切换过程；没有这一行而直接出现 `Got live stream url`，说明是走 `_pick_index()` 换的线。

### 12.5 已知限制

1. **只能换到 API 给出的候选**。实测每次只返回同一节点的 A/B 两台（`gotcha07` / `gotcha07b`），所以「轮换」多数时候是同机房两台机器之间切换。要换到别的 CDN 节点，仍取决于 B 站重新分配 —— 本策略只能保证「不会每次都固执地选同一个」，无法强制指定节点。
2. **不做失败记忆**：坏节点不会被跳过，只是在候选之间轮流。若 A/B 两台同时劣化（12-01 那份日志里的跨境限速就是这样），轮换不解决问题，得靠降码率 / 改 HLS / 换节点。
3. `_can_resue_url()` 探测新线路时是一次 3 秒超时的 GET，轮换后重试可能多这点开销。
4. 仅改拉流选路，不改变 API 平台（`rotate_api_platform()` 仍未被调用）。

### 12.6 验证

- `py_compile` 通过。
- `tmp/check_url_rotation.py` 用假数据复刻 `_pick_index` / `_next_index` 两个方法，覆盖首次选择、A/B 交替、三条依次环绕、节点不在列表、单条无可轮换、连续 rotate 序列，11 项断言全过。
- **未在真实拉流中验证**。上线后建议观察：多次重启时日志里 `Got live stream url` 的 host 是否在 A/B 之间交替；限速场景下是否出现 `Rotating stream url`。若想验证「换节点」，可对比重启前后的 `Got N available stream urls` 列表。
