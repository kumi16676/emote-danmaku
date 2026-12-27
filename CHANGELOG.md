# 更新记录

格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [Unreleased]

### 新增

- 阶段 C：FastAPI + SQLite(WAL) 后端（工作目录、任务引擎、外部工具适配器、
  REST/WebSocket API）、Vue 3 + TypeScript + Naive UI 控制台、Tauri v2
  桌面壳（Python Sidecar 生命周期 + 托盘驻留）与 Docker 服务端镜像。

### 修复

- `biliup` 投稿：注入可写 `TMP`/`TEMP`/`TMPDIR` 与 `cwd`、原始日志落盘、
  渐进降并发/切备用线重试、`21566/412/601/-101` 立即熔断；不再把
  `All files uploaded` 当作提交成功。
- Cookie 直投：修正 UPOS 分片 `chunk=0..total-1` 与 `start/end/total` 参数，
  支持 5 次指数退避重试、并发上传、进度回调、取消、JSON 分片断点续传、
  会话失效自动重建、封面/水印透传与默认 `certifi` TLS。
- 投稿逻辑：`write_marker` 合并多天已投记录；`scheduleDays=0` / `coverAt=0`
  不再被默认值吞掉；过期 `dtime` 回退立即发布；`_带表情` 视频正确命中原始
  封面；排序键对齐；`keepVideo` 落地 `keep` / `move_done` / `delete`。
- 自动补表情：新增统一 `http.py` 与 `EmoteResolver`（L0 本地 → L1a 直播间 →
  L1b 主站面板 → L1c 公开包 → L2 bem → 可选 L3 raw harvest）；`bem` 错误不再
  被静默吞掉，下载优先静态图；`xmlfile` 支持 `info[0][13]` 大表情；`cli`
  正确读取 `config.local.json` 并支持带空格表情名；`library` 补全线程锁。
- 核心库清理：`__init__` 懒加载并统一版本号；`ProgressEvent` 回调协议；
  `ass.py` 支持 `unknown=drop`、统计 `errors`、跨平台字体目录；清理
  `sync_login.py` 未使用的 SSL 函数并复用 `http.py`；`shift_xml.py` 与
  `xmlfile.py` 共享 XML 正则。

### 配置

- `config.json` 增加 `schemaVersion: 2`、`enable_raw_harvest: false`，
  并修正示例 `tags` 重复词。
- 文档同步：区分代码缺省与模板默认值、补齐 `--mode split` 与 9 项菜单。

## [1.1.0] - 2026-10-28

### 新增

- **接入 `bem` 自动补表情**：发现弹幕里有本地库没有的表情时，自动从 B 站
  全站表情库（七千多个表情包）按名字查找并下载。
  - 新增 `emote_danmaku/bem.py` 桥接层，复用 `bem.py` 的 `--json` 接口；
  - 新增命令 `library bem <弹幕.xml 或 表情名...>`；
  - 批处理菜单新增 `[7] 补齐缺失表情`；
  - 压制流程中 `bem_auto_fetch` 默认开启，补完自动重新生成 ASS。
- **查不到的表情自动跳过并逐个列出**，不会中断压制。
- 表情库索引缓存 7 天（`%LOCALAPPDATA%\emote-danmaku\bem_catalog.json`），
  避免每次压制都重新联网扫描。

### 配置

新增 `bem_auto_fetch`、`bem_path`、`bem_query`、`bem_proxy` 四项。

### 修复

- `convert` 命令引用了已删除的 `slot_pad` / `baseline_drop` 字段，运行即崩溃。
- `run_from_config.py` 与 `_render_options` 的 `side_bearing` 默认值不一致。

## [1.0.0] - 2026-10-28

首个公开版本。

### 功能

- 把录播姬 XML 中的 B 站表情弹幕（`[妙啊]`）在 ASS 中渲染为真实图片。
- 位图转 ASS 矢量绘图：调色板量化、像素边界追踪、RDP 轮廓简化。
- 本地表情包库：`library add`（手动导入）、`library fetch`（拉直播间表情包）、
  `library harvest`（从弹幕 `raw` 数据抓取）、`library list` / `prune`。
- 一键脚本 `auto_pipeline.py`：`report` / `fetch` / `import` / `harvest` / `run`。
- 批处理菜单 `一键出片.bat` + `config.json` 配置，支持 GPU 编码（NVENC / QSV / AMF）。
- 压制实时进度显示。

### 排版

- 用**透明占位绘图**保留 DanmakuFactory 算好的行宽与滚动轨迹（实测推进误差 0）。
- 表情按色层拆分为独立事件，避免 libass 的笔位推进导致图形右移。
- 自动删除表情前的 `\h` 硬空格，消除多余间隙。
- 按前置文字宽度补偿 libass 与 Pillow 的墨迹差异，使表情贴合文字。

### 兼容

- 支持标准模式录制的 XML（无 `raw` 数据）：表情缺失时保留文字并提示手动导入。
- 规避 DanmakuFactory 1.70 CLI 的 ANSI 参数解析问题（中文路径）。
