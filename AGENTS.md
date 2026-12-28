# AGENTS.md

## Project Overview

Bilibili Live Streaming Recorder (blrec) - 前后端分离的 B 站直播录制工具

- **Backend**: Python (FastAPI + uvicorn) in `src/blrec/`
- **Frontend**: Angular 15 (ng-zorro-antd) in `webapp/`
- **Package**: Published to PyPI as `blrec`

## Quick Start

```bash
# 安装开发环境
python3 -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -e .[dev]

# 运行应用
python -m blrec  # 默认访问 http://localhost:2233

# 或直接运行 ASGI
uvicorn blrec.web:app
```

## Development Commands

### Backend (Python)
```bash
# 安装依赖（含开发工具）
pip install -e .[dev]

# 代码格式化
black src/
isort src/

# 类型检查
mypy src/

# Lint 检查
flake8 src/
```

### Frontend (Angular)
```bash
cd webapp
npm install
npm start        # 开发服务器 http://localhost:4200
npm run build    # 生产构建
npm test         # 单元测试
```

## Code Style & Tools

### Python
- **Formatter**: Black (line-length=88, skip-string-normalization, skip-magic-trailing-comma)
- **Import sorting**: isort (profile=black)
- **Linting**: flake8 (ignore: D203, W504, W503, E203)
- **Type checking**: mypy (strict mode, pydantic plugin)

### Angular
- ESLint configured in `.eslintrc.json`
- TypeScript ~4.9.5
- Angular 15 with ng-zorro-antd 15

## Architecture Notes

### 文档维护约定

这份文档是**活文档**，覆盖率不要求一次到位。任何 agent 在任务过程中发现"这里有个功能/模块，文档没写"时，**有义务顺手补上**，不要只在回复里提一句就过。判断依据与落点如下：

| 你发现了什么 | 写到哪里 | 写法要求 |
|---|---|---|
| 一个新的包、模块、或某个文件在模块里承担的角色 | `### Key Modules` 对应职责分组 | 一句话说清**职责**，关键文件点出**类名/函数名**；不确定就只写职责，别猜 |
| 一条新的 HTTP 路由或中间件 | `### 后端 Web 层` 的路由表 / 中间件列表 | 补 `前缀` 或 `文件名 - 作用`；路由表按模块名排序对齐 |
| 一个新的前端页面、服务、组件、管道 | `### 前端结构` | 归到对应小节（顶层模块 / `settings/` 子组件 / `core/services/` / `shared/`），并写清**路由 path 与组件名的差异**（如有） |
| 一条前后端之间的数据链路或字段约定 | `### 设置读写链路` 或新开同类小节 | 写清**方向**（谁调谁）、**关键函数名**、以及双方的**字段名映射** |
| 一个会导致人踩坑的行为、时序、pydantic/框架陷阱 | `## Common Gotchas` 对应分组 | 症状 + 原因 + 正确做法三者齐全；只写"注意 X"没有价值 |
| 一个反复要读的入口文件 | `## Important Files` | 一行说明它的职责，别只写文件名 |

补充时的硬性要求：

- **必须核实**再写。用 `ls` / `grep` / `Read` 确认文件、类名、函数名、路由 prefix 与文档描述一致，不要凭记忆或推测下笔。
- **发现文档与代码不符时一并修正**（不只是"缺"，"错"同样要改）。例如路由表里的 prefix 变了、模块被重命名、小节里引用的文件已不存在 —— 改完顺手核对同一主题的其他小节是否也过时。
- **不要写本机绝对路径**（如 `C:\Users\...`）。这份文档是共享的，路径要写成仓库相对路径或通用描述。
- **不写决策溯源**（谁在什么时候定的、原来是什么样）。只写**现在是什么**和**为什么**；改动历史交给 git。
- **不重复**已有表述。补之前先搜一遍关键词，已有覆盖就只做修正、不加一段同义话。
- 拿不准某段该放哪，**就近放在最相关的小节末尾**，宁可位置不完美，也别放弃补充。
- 单次补充**不要重排或整段重写**无关内容，控制 diff 范围，方便 review。

### Entry Points
- CLI: `src/blrec/cli/main.py` → `blrec` command
- ASGI: `src/blrec/web/__init__.py` → `blrec.web:app`
- Settings: `~/.blrec/settings.toml` (TOML format)

### Key Modules

后端顶层包（`src/blrec/`，按职责分类）：

**录制与媒体**
- `core/` - 核心录制逻辑。`recorder.py` 是录制主控，驱动 `stream_recorder.py`（FLV/HLS 两种实现由 `flv_stream_recorder_impl.py` / `hls_stream_recorder_impl.py` 提供）
  - 其余模块：`danmaku_receiver.py` / `raw_danmaku_receiver.py`（弹幕与原始弹幕的接收侧，cmd → 领域消息）、`danmaku_dumper.py`（弹幕→XML）、`raw_danmaku_dumper.py`（原始弹幕→JSONL）、`cover_downloader.py`（封面下载）、`metadata_provider.py`、`path_provider.py`、`stream_param_holder.py`、`statistics.py`
- `core/operators/` - `recording_lag_monitor.py` 的落后监控见「录制落后监控」小节；`stream_url_resolver.py` 负责取流地址并在重启/重连时环形轮换线路（见 Common Gotchas）
- `flv/` - FLV 流解析与元数据注入。含 AMF/AVC 编解码、`metadata_analysis.py` / `metadata_injection.py`（在 FLV 中读写 keyframe 元数据）、`bits_io.py` / `struct_io.py` 等底层 IO
- `hls/` - HLS 流处理（TS 分片）
- `danmaku/` - 弹幕文件层。`io.py` 负责 XML 读写（`<d>` / `<gift>` / `<guard>` / `<sc>` / `<toast>`）、`combination.py` 与 `concatenation.py` 处理多分片弹幕的合并
- `postprocess/` - 后处理。`postprocessor.py` 编排、`remux.py`（FLV→MP4）、`ffmpeg_metadata.py`、`ffmpeg_limits.py`（ffmpeg 子进程的性能限制：`FFMPEG_THREADS` 写死为 1、`FFMPEG_MAX_CONCURRENCY` 取可用 CPU 核数，`ffmpeg_slot()` 是跨任务共用的并发信号量，`lower_process_priority()` 在 POSIX 上把子进程降到 nice 10 + ionice 最低档、Windows 上直接跳过）

**B 站接口**
- `bili/` - B 站 API 与弹幕协议。`api.py`（`WebApi` / `AppApi`）、`danmaku_client.py`（WS 客户端，16 字节包头解包 + `DanmakuCommand` 枚举）、`live.py` / `live_monitor.py`（直播间信息与开播监听）、`wbi.py`（wbi 签名）、`gift_v2.py`（protobuf 礼物消息）、`net.py`（HTTP 会话）、`helpers.py`（含 `get_nav` 等）。`test/` 是该模块内嵌的测试目录

**应用与配置**
- `task/` - 任务管理。`task_manager.py`（`RecordTaskManager`）、`task.py`（`RecordTask`，每个 room_id 一个）
- `setting/` - 配置模型与读写。`models.py`（pydantic 模型）、`setting_manager.py`（`change_settings` + `apply_*_settings` + TOML 落盘）
- `application.py` - 应用总控（`Application`），持有 settings_manager / task_manager / space_monitor / space_reclaimer / notifiers / webhooks；`info` 属性汇总 `AppInfo`（含 `version` 与 `git_version` / `git_branch` / `git_title`）供「关于」页使用，git 信息在 `Application` 构造时取一次
- `cli/` - CLI 入口，用 **typer**（非 click）。所有参数最终转成 `BLREC_*` 环境变量供应用读取

**磁盘与清理**
- `disk_space/` - `space_monitor.py`（剩余空间监控）、`space_reclaimer.py`（按保留策略删旧录像，释放空间或房间限额清理后顺带清掉输出目录下的空目录；竖屏录像在释放空间与体积限额下默认保留，仅在前者压到冷静期下限、后者删到只剩竖屏时才放弃；天数限额下同样保留）、`stats.py`（`aggregate_recording_stats`，文件统计页的数据源，口径见下）

**事件与通知**
- `event/` - 事件中心。基于 reactivex `Subject`，`event_center.py`（`EventCenter` 单例）、`event_submitters.py`（各业务事件 → `Event`）、`event_emitter.py`、`models.py`、`typing.py`
- `webhook/` - 订阅 EventCenter 并向配置的 URL 推送
- `notification/` - 通知渠道。`notifiers.py`（Email/Serverchan/Pushdeer/Pushplus/Telegram/Bark/Gotify 业务封装）、`providers.py`（SMTP、HTTP 等通道实现）
- `exception/` - 异常中心。`exception_center.py`（`ExceptionCenter` 单例）、`exception_handler.py`、`exception_submiter.py`

**基础设施**
- `logging/` - loguru 配置。`configure_logging.py`、`context.py`（`async_task_with_logger_context`，给异步任务绑定 room_id 日志上下文）
- `path/` - 路径拼装（`cover_path` / `danmaku_path` / `playlist_path` 等）
- `update/` - 查询 PyPI 最新版本；`helpers.py` 另有 `find_repo_dir()`（从包目录向上找含 `.git` 的仓库根）、`git_pull()`（在仓库根跑 `git pull --ff-only`，stdout 与 stderr 合并返回）与 `git_head_commit()`（`git rev-parse HEAD`），供 `/api/v1/update/git` 使用
- `utils/` - 通用工具。`ffprobe.py`、`libc.py`（`malloc_trim`，任务销毁后归还内存）、`io.py`、`hash.py`、`string.py`、`url.py`、`patterns.py`、`mixins.py`、`operators/`（子包）、`git.py`（`get_git_info` 返回 `GitInfo`：`describe` 版本、当前分支、HEAD 提交标题；从包目录向上找 `.git`，非 git 安装全为 `None`）

### 录制落后监控（`core/operators/recording_lag_monitor.py`）

`RecordingLagMonitor` 统计录制落后直播的秒数，数值经 `TaskStatus.rec_lag` 输出给前端。

- **计量口径**
  - FLV：按 tag 时间戳增量累计（段内时间戳只增不减），不启动 `_tick`，仅在 tag 到达时更新
  - HLS：按 `PlaylistDumper.duration` 累计；切文件时以 `file_closed` 时刻 `duration_provider()` 实际末值（尚未清零）累加进 `_duration_base` 并清零当前段时长 `_last_file_duration`，由 `_tick` 定时线程按 `tick_interval` 采样
- **通知与重启**
  - `lag ≥ 60s` 且非枯竭挂起时走异常中心通知，600s 节流且落后量需比上次通知时增长；窗口平均下载速率高于 0.95 倍媒体码率时不通知（`media_rate` 未知为 0 时不豁免通知）
  - 重启时刻另记入 `StreamRecorderImpl._lag_restart_times`（最近 10 次），经 `TaskStatus.lag_restart_times` 下发，前端落后图表用 markLine 竖线标记
- **日志与码率**
  - 进度日志和落后告警同时打印按媒体时间的码率（下载字节 / 媒体时间戳推进）与 `dl_rate`（下载字节 / 墙钟），两者分叉即网络/链路跟不上；分类只标记 `timeline behind`。进度日志仅在落后量比上次输出时增长才打印
  - `media_rate`：60s 滑动窗口内的下载字节 / 媒体时间戳推进（按 `rate_sample_interval` 节流采样，每次以窗口内最早样本为基准重算，值随时间连续变化；窗口内媒体推进不足 `media_rate_min_span` 时取 0 表示未知，不豁免通知），日志、重启判定与 `TaskStatus.media_rate` / `TaskStatusHistory.media_rate` 共用，前端在「录制速度」图上叠加橙色实线「媒体码率」
- **断流重拉**（600s 节流）
  - lag 达到阈值且窗口平均下载速率连续 60s 低于 0.8 倍媒体码率时触发。窗口平均下载速率与 `media_rate` 同为 60s 窗口的下载字节 / 墙钟（避免 HLS 整分片脉冲入账导致瞬时 `dl_rate` 归 0 误判）；窗口墙钟不足 `media_rate_min_span` 或无 `bytes_provider` 时回退 `dl_rate`
  - 兜底：lag 达到两倍阈值（120s）且窗口平均下载速率未高于 0.95 倍媒体码率时触发
- **源头供流枯竭豁免**：按固定低字节阈值 `stall_low_byte_rate`（10 KB/s，连续区间字节速率低于该值；健康慢链路每秒仍有几十 KB 流量，不满足该阈值）
  - HLS：连续低字节段（且段内媒体推进 / 墙钟 < `stall_media_ratio`）持续 `stall_suppress_duration`（2s）进入候选抑制，持续 `stall_duration`（8s）确认停滞；`fetching_provider` 报分片在途（`SegmentFetcher.fetching`）时跳过停滞判定与候选抑制并清空低字节样本（慢分片下载期间字节与媒体同样不推进，属链路在传而非源头枯竭）；按 `_wall_credited_until` 水位线把候选段墙钟追溯补进 `_stalled_wall` 从 lag 扣除（lag 回落到枯竭段起点水平并挂起）；恢复供流立即退出并补扣最后一次采样到恢复间未被媒体推进覆盖的墙钟，仅打本地 `logger.info`
  - FLV：相邻两次更新间隔 ≥ `gap_min_duration`（10s）时判定长空档，按空档期间的下载字节（`bytes_provider` 与上次更新时的差值，首次空档或无基线直接满足）判定：低于 `stall_low_byte_rate * 墙钟` 视作源头断流，把空档中未被媒体推进覆盖的墙钟（`wall_delta - 本次恢复媒体推进`）计入 `_stalled_wall` 免除，并在空档后 `gap_min_duration` 冷却期内抑制通知/重拉；仍在收字节则是慢链路，不免除且不刷新冷却时间，正常告警/重拉。不用 tag 输出间隔估媒体流速：tag 经 GOP 排序后成批输出，该窗口接近 0，慢链路会被误判为断流而全部豁免
- **HLS 流形态实测**：见 `docs/bilibili-live-hls-stream-shape.md`。真实流以 1s 分片为主（约 20% 为 0.16s 碎片段），健康网络单段下载 p99 0.43s、相邻完成间隔 p99 0.94s；HLS 停滞确认要求完成间隔约 8–13s，即吞吐掉到流码率 10–15% 或单段进重试循环才触发
- **其它**：`media` 回退时平移 `_media_base` 锚点保持 lag 连续、不中断采样；`stop()` 在锁内取局部 `stop_event`
- **断流/重连对统计的影响**
  - 仅 `_on_start` / `_on_stop` 调 `reset()`（lag 归 0，`_last_restart_wall` 保留以维持 600s 重启节流）；透明重连（parser retry / `RequestExceptionHandler` / `ConnectionErrorHandler` 重订阅上游）和 `ExceptionHandler` 全链重订阅都不清空 monitor 状态
    - 异常重订阅只经 `dispose()` 清 `_last_ts`，新连接 `media` 从低位开始，靠 `_update` 的 `_media_base` 平移保持连续
  - FLV 断流期间无 tick，lag 冻结；恢复后首个 tag 的 `wall_delta` 一次包含整段断流墙钟。`< gap_min_duration`（10s）的短断流不触发豁免，断流时长沉淀为 lag 台阶（下载速率正常时不通知/不重拉，但 `rec_lag` 虚高，直到后续长空档豁免截断或 stop/start 清零）
  - HLS 由 `_tick` 采样：断流 2s 进入抑制、8s 确认 stalled 并追溯扣除，恢复补扣；`< 2s` 断流照常计 lag

### 组件关系

```
RecordTaskManager
  └── RecordTask (per room_id)
        ├── Live                    # 直播间信息、API 调用
        │     ├── webapi (WebApi)   # ─┐ 共享引用
        │     └── appapi (AppApi)   # ─┤
        ├── DanmakuClient           # 弹幕 WebSocket 客户端
        │     ├── webapi (WebApi)   # ─┤ 同一对象
        │     └── appapi (AppApi)   # ─┘
        ├── LiveMonitor             # 通过 DanmakuClient 监听直播状态
        ├── Recorder                # 录制核心，驱动 StreamRecorder/DanmakuDumper 等
        └── Postprocessor           # 后处理（转码/注入元数据）
```

### 后端 Web 层（`src/blrec/web/`）

- `main.py` - 创建 FastAPI 实例 `blrec.web:app`，注册中间件、路由器，并把 `Application` 注入各 router 的模块级 `app` 变量（`tasks.app = app` 这种写法）
- `dependencies.py` - FastAPI 依赖（从 `app` 里取 `Application` / 各 manager）
- `schemas.py` - 请求/响应体的 pydantic 模型
- `responses.py` - 响应封装辅助
- `security.py` - API Key 鉴权。仅当设置了 `BLREC_API_KEY`（或 `--api-key`）时才挂载 `Depends(security.authenticate)`
- `middlewares/base_herf.py` - 注入 `<base href>`
- `middlewares/route_redirect.py` - **SPA 顶级路由白名单**，见 Common Gotchas
- 静态资源通过 `WebAppFiles` 挂载在 `/`，指向打包进 `src/blrec/data/webapp/` 的前端产物

路由清单（`web/routers/`）：

| 模块 | 前缀 |
|---|---|
| `tasks.py` | `/api/v1/tasks` |
| `settings.py` | `/api/v1/settings` |
| `application.py` | `/api/v1/app` |
| `validation.py` | `/api/v1/validation` |
| `login.py` | `/api/v1/login` |
| `update.py` | `/api/v1/update` |
| `recordings.py` | `/api/v1/recordings` |
| `websockets.py` | 无前缀，`/ws/v1/events`、`/ws/v1/exceptions` |

`application.py` 的重启/重载：

- `/restart` 是应用层软重启（`exit()` + `launch()`，模块仍在 `sys.modules`，源码改动不生效）
- `/reload` 才是重载代码：通过后台任务在响应返回后用 `os.execvpe` 按当前命令行重启进程，重启前剔除 `--open` 以免重复打开浏览器。命令行与环境变量原样复用，因此启动时由 CLI 写入的 `BLREC_*` 覆盖项在重启后依然生效
- `/reload_when_idle` 把重载排成 `Application._idle_reload_task`，每 5s 用 `Application.is_idle()` 检查一次，直到没有任何任务处于 `recording` / `remuxing` / `injecting` 才真正调用 `reload_code()`；空任务列表或任务都在 `waiting` 时立即生效，排队期间新开播会继续等。响应为 202，重复调用不会叠加排队

`update.py` 的 `/git` 在仓库根（`find_repo_dir()` 从包目录向上找 `.git`）跑 `git pull --ff-only`：

- 只接受 fast-forward，本地有分叉/未提交冲突时 git 直接报错、工作区不变
- 找不到仓库返回 404，`git pull` 退出码非 0 返回 500 并原样带回输出且不重载
- 成功时用 pull 前后的 `git rev-parse HEAD` 判断有无更新：HEAD 没变返回 200 且不排重载；HEAD 变了返回 202 并接着调 `reload_code_when_idle()`（`data.reload_queued` 表示是否新排上队，`data.updated` 表示 HEAD 是否变化）
- 因此拉取到新代码后仍要等当前录制结束才重启进程

### 前端结构（`webapp/src/app/`）

顶层模块：
- `tasks/` - 任务列表与详情（含 `add-task-dialog`、`task-detail`、`task-settings-dialog`、`toolbar`）
- `settings/` - 设置页，每个分组一个子组件（见下）
- `stats/` - 文件统计页
- `about/` - 关于页
- `shared/` - 通用组件、指令、管道、工具
- `core/` - HTTP 服务、拦截器、模型

`settings/` 子组件（`settings-routing.module.ts` 里是**平铺路由**，没有嵌套）：
- 组件目录：`output-settings`、`recorder-settings`、`danmaku-settings`、`post-processing-settings`、`disk-space-settings`、`bili-api-settings`、`header-settings`、`logging-settings`、`notification-settings`、`webhook-settings`
- `notification-settings` 内含 email / serverchan / pushdeer / pushplus / telegram / bark / gotify 共 7 个渠道子页；`webhook-settings` 内含 `webhook-manager`
- 路由 path 与组件名不同名，需要对照：`''` → `SettingsComponent`（主页），`email-notification` / `serverchan-notification` / `pushdeer-notification` / `pushplus-notification` / `telegram-notification` / `bark-notification` / `gotify-notification`，以及 **`webhooks`（复数）** → `WebhookManagerComponent`
- 每个子路由都配了对应的 Resolver（`settings/shared/services/*.resolver.ts`），靠 `resolve: { settings: ... }` 在进入组件前预取设置

`core/services/` 主要服务：
- `setting.service.ts` - 设置读写（`getSettings` / `changeSettings` / `changeTaskOptions`）
- `url.service.ts` - 拼 API 与 WebSocket URL（`makeApiUrl` / `makeWebSocketUrl`）
- `auth.service.ts` - API Key 存 `localStorage`（键 `app-api-key`），由 `storage.service.ts` 封装
- `event.service.ts` / `exception.service.ts` - 订阅 `/ws/v1/events` 与 `/ws/v1/exceptions`
- `validation.service.ts` - 目录与 cookie 校验
- `login.service.ts` - 扫码登录
- `app.service.ts` - 应用信息/状态/重启/退出
- `update.service.ts` - 查询新版本
- `router-scroll.service.ts` - 路由切换时的滚动位置恢复（接口在 `router-scroll.service.intf.ts`）

`shared/components/`：`input-filesize`、`input-duration`、`page-section`、`sub-page`
`shared/pipes/`：`datarate`、`dataurl`、`duration`、`filename`、`filesize`、`filestatus`、`progress`、`quality`

### 设置读写链路（前端 → 后端）

- 前端 `SettingsResolver` 路由守卫调 `GET /api/v1/settings?include=...`
- 表单变更经 `SettingsSyncService.syncSettings()` 做深度 diff，只 PATCH 变化的字段
- 后端 `SettingsManager.change_settings()`：逐字段比较 → `apply_{name}_settings()` → `dump_settings()` 写 TOML

几个约定：
- 前端模型 `webapp/src/app/settings/shared/setting.model.ts` 与后端 `setting/models.py` 字段名一一对应（后端 snake_case，前端 camelCase，由 pydantic 的 `camel_case` alias generator 转换）
- `SettingsIn` 是**输入侧**模型，`SettingsOut` 是**输出侧**模型，二者形状按此分工：客户端不该能写的字段，不进 `SettingsIn`；服务端写、客户端只读的元数据（如 `cookie_updated_at` / `login_info`），靠 `SettingsOut` 下发。具体做法与坑见 Common Gotchas「服务端写入的元数据要挡住客户端伪造」
- 任务级设置（`TaskOptions`）会 shadow 全局设置，显式传 `null` 表示取消 shadow

### 文件统计页数据口径（`disk_space/stats.py`）

- 以输出目录的**一级子目录为房间**，只统计 `.flv/.mp4/.ts/.m4s`；根目录散落录像归入空名房间
- 录像时间**优先取文件名时间戳**（`YYYY-MM-DD-HHMMSS` 或 14 位紧凑格式），解析不出才退回 `mtime`
- 同一响应里带上输出目录所在分区的 `disk_total` / `disk_free`（`shutil.disk_usage`）；输出目录还没创建时逐级向上取父目录所在分区，取不到则两字段为 `null`，前端据此决定是否显示「磁盘剩余」

### 任务文件详情数据口径

- `GET /api/v1/tasks/{room_id}/videos` 与 `/danmakus` 返回 `VideoFileDetail` / `DanmakuFileDetail`（`task/models.py`），前端对应 `webapp/src/app/tasks/shared/task.model.ts`，字段名一致（snake_case）
- 视频的 `start_time` / `end_time` / `duration` 与弹幕的 `danmu_count` 只对**不再写入的文件**统计；录制中的文件返回 `null`，前端显示「—」
- 起点取文件名时间戳（`utils/string.py::parse_recording_time()`，与文件统计页共用），取不到用 `mtime`；终点 = 起点 + 时长。时长来自 `ffprobe`，按路径缓存；弹幕条数数 XML 的 `<d ` 行，同样按路径缓存。前端用 `startMs` / `endMs` 交给 Angular `date` 管道，时长显示 `HH:mm:ss`

## Common Gotchas

### 环境与部署

- **Python version**: Requires 3.10+ (pyproject.toml: `requires-python = ">= 3.10"`)
- **ffmpeg/ffprobe**: 必须系统安装，用于 FLV→MP4 转换
- **Settings file**: 首次运行自动创建，可通过 `-c` 指定路径
- **Docker volumes**: `/cfg` (settings), `/log` (logs), `/rec` (recordings)
- **Port**: 默认 2233，可通过 `--port` 修改

### 后端

- **循环导入**：`blrec.core.__init__` → `recorder` → `setting` → …… 直接 `import blrec.core`（不经 `blrec.setting`）会触发 `ImportError: cannot import name 'Recorder' from partially initialized module`。**必须先 `import blrec.setting`**，再 `import blrec.core.*`
- **新增 SPA 顶级路由**：必须同步更新 `web/middlewares/route_redirect.py` 里的 `_pattern`（当前为 `^/(tasks|settings|about|stats)($|/.*$)`），否则直接刷新该 URL 会被重定向到 `/`（表现为 404）
- **环境变量开关**：`BLREC_CONFIG` / `BLREC_OUT_DIR` / `BLREC_LOG_DIR` / `BLREC_API_KEY` / `BLREC_IPV4` / `BLREC_DANMAKU_ONLY` / `BLREC_PROGRESS` 等，CLI 参数只是这些环境变量的前置写法
- **pydantic validator 不能重复注册**：在同一进程内删掉 `blrec.setting` 的 `sys.modules` 条目后重新导入，会报 `ConfigError: duplicate validator function ... set allow_reuse=True`。写验证脚本时每个导入场景要用独立进程
- **设置变更的时序**：`SettingsManager.change_settings()` 里若要在写入后拿到"旧值"，必须在 `update_settings()` **之前**读取 `dst_*`。写入之后 `dst` 已被覆盖，`dst.cookie != src.cookie` 之类的新旧比较恒为 False
- **服务端写入的元数据要挡住客户端伪造**：`SettingsIn` 是客户端可控的输入模型。像"cookie 上次更新时刻""最近一次登录结果"这类只应由服务端写的字段，不能出现在 `SettingsIn` 所接受的子模型里
  - 做法：让 `SettingsIn.header` 用更窄的 `HeaderOptions`（只含 `user_agent` / `cookie`），同时在 `SettingsOut` 显式声明 `header: HeaderSettings`
  - 若只在 `SettingsIn` 收窄而不覆盖 `SettingsOut`，pydantic 会把子类**静默降级**成父类，字段被丢掉
- **弹幕 XML 写入前必须按 XML 1.0 字符集过滤**：`danmaku/io.py` 往 lxml 节点填 `uname` / `text` 时，只要含 `U+FFFE`、`U+FFFF` 或半个 emoji 造成的 lone surrogate（如 `'\ud83d'`），就抛 `ValueError: All strings must be XML compatible`，整个弹幕文件写入中断
  - 原因：lxml 只接受 XML 1.0 `Char` 产生式允许的字符，比 `unicodedata.category(c) != 'Cc'` 严得多（`Cs` / 非字符 `Cn` 都漏网）
  - 已经由 `remove_control_characters()` 按码位区间过滤，`record_value_serializer()` 也走它；新增写入字段别绕过这两个入口
  - 真剔除字符时会打一条 WARNING（含码位、字段名、原文片段，同一码位 60 秒限流），日志里搜 `XML-incompatible` 即可反查脏数据来自哪条弹幕/哪个字段
  - 万一写盘仍然失败，`_dumping_loop` 会把异常包成 `DanmakuWriteError`，message 里带原始消息的 `repr`（前端异常弹窗、`format_exception`、日志都能看到，`_handle_message` 的拆分就是为这层包装服务的），这层包装不要去掉
- **录制重启必须非阻塞地切回事件循环**：`StreamRecorderImpl._emit_event()` 内部是 `_call_coroutine(...).result()`，会阻塞调用线程。落后监控是在采集线程或定时线程里触发重启的，此时若用 `_emit_event()` 发事件，线程卡在等事件循环，而事件循环正卡在 `_do_stop()` 的 `run_in_executor(thread.join)` 上等同一个线程 —— 两边互等、录制永久挂死
  - 做法：`_run_coroutine()` 只提交不等待，用 future 的 done callback 记录异常
  - `restart()` 持 `_stopped_lock` 执行，与外部 `start()` / `stop()` 串行，并在 `_do_stop` 期间用 `_restarting` 抑制 `stream_recording_completed`（否则 `Recorder` 会把整场录制停掉）
  - 落后触发的重启传 `keep_statistics=True`：`_do_start()` 在重启时用 `resume()` 续接 `Statistics`（保存 `_start_time` 与累计字节数），普通启停才 `reset()`
  - `StreamStatistics` / `SizedStatistics` 的 `__call__` 不再在订阅时自动复位；新增统计运算符时别把 `reset()` 塞回去，否则重启后 `_run()` 重新订阅时会再次清零，`keep_statistics` 就失效了
  - 文件列表同理：`_do_restart()` 期间 `_restarting` 为真，`_reset()` 不清 `_files`，新一场直播由 `Recorder._prepare()` 调 `clear_files()`
- **换线路要先 `rotate_routes()` 再 `reset()`**：`reset()` 会清空 `_stream_urls`，反过来 `rotate_routes()` 只剩「清空 `_stream_params`、下次重拉 API」这一条路，多一次调用，新列表若仍只有一条就等于没换
  - `StreamURLResolver` 是**纯环形轮换**，不记失败也不拉黑；`reset()` 故意不清 `_last_host` —— 清了轮换就退化成「每次重启都用第一个」
  - FLV 的 EOF/`FlvDataError` 在 `StreamParser._before_retry` 里轮换，不经过上面两个异常处理器，新增错误类型时记得在那儿也接一份
- **aiohttp `ws_connect(timeout=...)` 控制的是 close 握手等待，不是连接超时**：`DanmakuClient._disconnect()` 调 `ws.close()` 时会等服务端回 CLOSE 帧，`ws_connect(timeout=5)` 在 aiohttp 里被解释成 `ClientWSTimeout(ws_close=5)`，网络差时每个房间退出都要等满 5 秒，且 float 写法已 deprecated
  - 正确写法是显式传 `ClientWSTimeout(ws_close=1)`；接收超时由 `_receive()` 自己传 `timeout`，不受影响
- **断流重连的异常层级决定是否切新文件**：`ConnectionErrorHandler` 只接物理连接错误（`aiohttp.ClientConnectionError` / `requests.ConnectionError`），等待 `disconnection_timeout`（默认 600s）后 `completed` 停止录制
  - 读超时（`ReadTimeoutError`，连接还在但无数据）不匹配，落到 `RequestExceptionHandler` 重试并 `rotate_routes()`，不受 `disconnection_timeout` 约束
  - 正常重连由 `concat` 拦截新 `FlvHeader` 合并进原文件；切新文件的途径：最外层 `ExceptionHandler` 全链重订阅（`fix` 的 `delta < -10000` 抛 `EOFError`、非 `ENOSPC` 写盘错误等，重建 `Dumper`）、视频或音频解码配置变化触发 `concat` CANCEL 透传 `FlvHeader`（`common.has_the_same_decoder_config` 按核心解码参数比较：视频用 `AVCSequenceHeaderParser` 解析 AVC 配置，音频解析 `AudioSpecificConfig` 的 audioObjectType / 采样率 / 声道数 / frameLengthFlag，均忽略封装层附加数据；解析失败或非常规编码回退严格比较）、`RecordingLagMonitor` 触发的重启、直播 stop/start
  - `sort.py::push_gop_tags` 下发前把 `gop_tags` 摘到局部并立即清空；数据丢失跳变触发 `EOFError` 中断时不会残留旧 GOP，避免下次 `FlvHeader` / `avc_end_sequence` 重放导致无限重连（回归见 `tests/lag_runtime/check_sort_no_replay.py`）
- **async 事件监听器里不能用 `threading.Lock` 包住 `await`**：日志停在 `dump:_close_file` 与 `stream_recorder_impl:_on_video_file_closed` 各两次（同一文件重复触发），之后所有房间的录制、HTTP 接口、后处理一起停摆，无异常也不退出
  - 原因：`_on_video_file_closed` 经 `_emit_event` → `_call_coroutine` 把 `_emit('video_file_completed')` 投递到共享主事件循环；监听器持 `threading.Lock`（阻塞式、不可重入）再 `await`，第二次事件进入时在同一事件循环线程上阻塞式 `acquire()`，把整个线程冻住，与 `_call_coroutine(...).result()` 的调用方互等（同类互等见上条「录制重启必须非阻塞地切回事件循环」）
  - 做法：`core/danmaku_dumper.py` / `core/raw_danmaku_dumper.py` / `core/cover_downloader.py` 的 `_lock` 统一用 `asyncio.Lock` + `async with`；新增 async 监听器时不要引入阻塞式同步锁
- **采集线程与 Disposer 线程并发调用 `flv/operators/dump.py::Dumper._close_file` 会重复派发 `file_closed`**：日志中同一文件的 `Closed file` 与 `Video file completed` 各出现两次，是上面那条死锁的触发源
  - 原因：原实现仅以 `not self._file.closed` 判重，检查与 `close()` 之间无锁；两线程都通过后读到同一个 `self._path` 并各自发事件，`file.close()` 幂等所以不抛异常
  - 做法：用 `_file_lock` 把「检查 → 取 path → `close()` → 置空 `_file`」原子化，`_open_file` / `_reset` / `path` 同锁保护；`_close_file(reset=True)` 把 `_reset` 的清理并入同一临界区，避免 `_close_file()` 与 `_reset()` 两步之间插入 `_open_file()` 导致新文件被置空而漏发 `file_closed`。但 `_file_closed.on_next` 与 `_path_provider()` 必须在锁外调用——前者同步触发监听器并经 `_call_coroutine` 等主事件循环，后者同样会 `_call_coroutine` 取直播间时间戳，持锁调用会引入新的互等

### 前端

- **`tsc` 不检查 Angular 模板**：模板绑定错误（如 TS2322）只在 build 时暴露。静态覆盖模板用 `./node_modules/.bin/ngc -p tsconfig.app.json`（cwd = `webapp/`），产物落 `webapp/out-tsc`（已被 `webapp/.gitignore` 忽略）
- **`FormGroup.setValue` vs `patchValue`**：`setValue` 要求 key 完全匹配，表单对象上多出（或少）任何字段都会抛错。服务端可能返回比表单更多的字段，此时必须用 `patchValue` 并显式列出表单字段
- **`Nullable<T>` 是字段级映射**（`{ [K in keyof T]: T[K] | null }`），不是整体 nullable。给标量加 null 用 `number | null`，别写 `Nullable<number>`。此外 `Nullable<Pick<T, ...>>` 也可用来从宽模型里裁出窄形状（对应后端"收窄输入模型"的写法）
- **Annotated FormControl 布局**：`nz-form-item` 里 `nz-form-label` + `nz-form-control` 的组合受 `settings/shared/styles/_setting.scss` 控制；`.setting-value` 靠 `margin-left: auto` 右对齐

## 测试指南

### 现状
- **后端没有常驻测试套件**：版本库不含 pytest 类后端测试（`pyproject.toml` 的 `dev` 依赖里也没有 pytest）。可复用的手工测试/回归脚本在 `tests/lag_runtime/`（`run_`/`check_` 前缀，不会被 pytest 自动收集）；一次性验证脚本放 `tmp/`（被 `.gitignore` 忽略）。产物写新文件、不覆盖原数据
- **前端** `webapp/` 只有 Angular 脚手架生成的 `*.spec.ts`，`npm test` 即 `ng test`（Karma）

### 静态检查（改完必跑）
- Python 语法：`python -m py_compile src/blrec/<path>.py`；开发工具没装时按 Black（88 列、skip-string-normalization）与 isort 人工核对格式
- 前端类型：`cd webapp && node node_modules/typescript/lib/tsc.js --noEmit -p tsconfig.app.json`
- **Angular 模板**：`tsc` 不检查模板绑定，改 `.html` 后必须用 `ngc` 静态覆盖一遍（命令与产物位置见 Common Gotchas「前端」第 1 条）

### 后端脚本验证
- **隔离验证**：跑真实代码做验证时，用独立 venv + `PYTHONPATH` 指向本仓库 `src/`，别往开发环境装包。某些工具链下 **stdout/stderr 不被捕获**，脚本结果宜写文件再读回
- **导入顺序**：脚本里先 `import blrec.setting`，再 `import blrec.core.*`，否则触发循环导入（见 Common Gotchas）
- **不要在一个事件循环里反复 `asyncio.run()`**：循环内多次创建/销毁事件循环会在几百次后硬崩。应写成一个 `async def main()`，在单次 `asyncio.run(main())` 里跑完所有用例
- **mock 位置**：`unittest.mock.patch` 要打在**函数被定义的地方**，不是被使用的地方。例如 `setting_manager._check_cookie_login_info` 内写的是 `from ..bili.helpers import get_nav`，则应 patch `blrec.bili.helpers.get_nav`
- **纯逻辑改动**（`RecordingLagMonitor`、清理策略、统计口径等）：直接构造对象并注入假 provider（`rate_provider` / `bytes_provider`），或喂合成的 item / tag 序列；比搭真实流快且能精确控制断流时序。`RecordingLagMonitor` 的 `lag_threshold` / `repeat_interval` 等阈值可构造时调小以提高灵敏度
- **耗时命令**（真实录制、编译、安装依赖）先问用户是否由用户自己跑

### 真实流与端到端验证
- **取流**：`getRoomPlayInfo`（`protocol=0,1`、`format=0,1,2`、`codec=0,1`）取 `http_stream/flv/avc`、`http_hls/fmp4/avc`；可用档位看 `current_qn` / `accept_qn`（blrec 会按 `accept_qn` 回退）
- **时间戳口径**：B 站直播 FLV 的 tag 时间戳是**绝对媒体时间**（每条连接起点都不为 0 且各不相同），不能当墙钟；`correct()` 以每条连接首个 data tag 归零，`Prober` / `Analyser` 依赖 `streams[0]` 为视频流
- **HLS**：`http_hls/fmp4/avc` 段名为纯数字、`EXTINF` 的 title 是十六进制长度 + CRC，符合 `SegmentFetcher` 与 `sequence_number_of()` 的假设；`EXT-X-MAP` 初始化段要和分片一起喂 `ffprobe`，`tfdt` 同样是绝对时间；**`ts` 格式不兼容现有代码**（段名非纯数字），HLS 录制器固定请求 `fmp4`
- **断流注入**：真实服务器不能按需断流。要测「源头断流」就在本地起 HTTP 中继转发真实 CDN 数据，在要断的位置暂停转发再恢复（FLV 恢复后时间戳连续，与源头停滞一致）；HLS 播放列表是 3 段滑动窗口（约 10–15s），暂停过久旧段被淘汰会丢段，与源头停滞表现不同，只适合测正常录制或短停
- **本地夹具**：用系统 `ffmpeg` 生成；`testsrc` 太易压缩（即使 `-qp 0` 也只有几百 kbps），要造高码率样本用噪声源 `nullsrc + geq=random(...)`；`ffprobe` 单次解析约 0.6s，别对一大批文件逐个探测

### 断流与延迟测试脚本（`tests/lag_runtime/`）
- 前提：`blrec` 可导入（editable 安装或 `PYTHONPATH=src`）；`ffmpeg` / `ffprobe` 在 `PATH`（可用 `FFMPEG` / `FFPROBE` 指定路径）；脚本产物写 `tmp/lag_runtime/`
- `make_flv_fixture.py`：用 ffmpeg 生成 `tmp/lag_runtime/live_fixture.flv`（45s、320x240@10fps H.264 + AAC、2s GOP）；输出已存在时拒绝覆盖，加 `--force` 才重写
- `run_flv_recording_test.py`：本地 HTTP 服务按媒体时间实时发送夹具，在 9s / 20s / 31s 各暂停 11s，驱动真实 `FLVStreamRecorderImpl`；耗时约 82s，需先生成夹具
- `run_relay_live_test.py <throttle|stall|drop> [seconds]`：本地中继转发真实直播间 FLV，`LAG_TEST_ROOM` 选房间（默认 1986461465）
  - `throttle` 按 45KB/s 固定速率转发；`stall` 在 12–23s、28–39s 暂停转发（上游仍读入、恢复 burst、时间戳连续）；`drop` 在暂停期按 FLV tag 边界丢弃字节（恢复跳过中间内容、时间戳前跳，仅作用于首个连接）
  - 结果与日志写 `tmp/lag_runtime/relay_<mode>*`
- `check_sort_no_replay.py [conn1.flv conn2.flv]`：离线回归 `sort()` 的 GOP 缓冲清理。默认用夹具构造前跳 12s 的两段（首段到 8s，第二段 0–25s 整体平移 20s）喂给 `flv_ops.process(sort_tags=True)`，断言 `fix` 只抛 1 次 `EOFError` 且带新 `FlvHeader` 重试后仍有输出；传两个真实抓包文件时用真实数据
- 测试参数缩放：脚本把 `lag_threshold` / `rate_gap_duration` 调为 10s、`repeat_interval` 调为 30s、`read_timeout` 设 60（大于模拟暂停 11s，因此不会触发读超时重连）；`RecordingLagMonitor` 默认阈值 60s / 600s 不变
- 坑：中转取上游必须探测可用 host 并在失败时重拉播放地址（首轮 `getRoomPlayInfo` 可能返回 TLS 不可达的 gotcha 主机）；`stall` / `drop` 要把暂停计划传进中转，漏传会静默不注入断流；夹具重连总是从 ts=0 重放，不会触发 `fix` 的 `delta < -10000`，不能用来验证「恢复丢内容」的跳变路径，必须用真实流或带前跳时间戳的输入

## Build & Release

```bash
# 构建分发包
python -m build --sdist --wheel

# 发布到 PyPI（需要 token）
twine upload dist/*
```

CI/CD: GitHub Actions 自动发布到 PyPI（推送 `v*.*.*` 标签触发）

## Important Files

- `pyproject.toml` - 项目元数据和依赖
- `settings.toml` - 示例配置文件
- `src/blrec/setting/models.py` - 全部配置模型（`Settings` / `SettingsIn` / `SettingsOut` 及各分组）
- `src/blrec/setting/setting_manager.py` - 设置读写与热应用（`change_settings` / `apply_*_settings`）
- `src/blrec/web/main.py` - FastAPI 装配（中间件、路由、静态资源）
- `src/blrec/web/middlewares/route_redirect.py` - SPA 顶级路由白名单
- `webapp/src/app/settings/shared/setting.model.ts` - 前端设置模型
- `webapp/src/app/settings/shared/services/settings-sync.service.ts` - 前端设置同步（diff + PATCH）
- `Dockerfile` - Docker 构建配置
- `.github/workflows/` - CI/CD 流水线
