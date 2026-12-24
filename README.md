# Strata for fnOS — 飞牛 fnOS 原生应用

把 [Strata](https://github.com/Niko1221/Strata)（本地大模型推理应用）移植打包为
飞牛 fnOS **原生 fpk 应用**：官方 UI、官方完整核心功能；Strata 发布新版后，
**一条命令重新构建 fpk**（Windows 本机即可完成，无需 Linux/WSL）。

- 上游：[Niko1221/Strata](https://github.com/Niko1221/Strata)（MIT）
- 本仓库：fpk 模板 + 构建管线 + 文档。**不含任何上游二进制**——构建时从官方
  来源获取并校验（源码 git 钉定 tag、Node 校验和取自 Strata 官方脚本、
  Control 经 SHA-256、feed 经 Ed25519 验签），见 [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)。
- 目标环境：飞牛 fnOS ≥1.1.3100（x86_64，NVIDIA/AMD/Intel 显卡均可，引擎按卡自动下载）。

## 功能

- **官方 Web UI**（Strata App Host 无头模式）：聊天、模型库、引擎管理、自动
  调优、图片识别、外部模型 API 等。UI 以官方源码构建（仅 Vite `--base=./`
  构建参数，**零源码修改**），经网关适配器运行在 fnOS 统一网关之下。
- **统一网关入口**：桌面打开 Strata 即走 `http://<NAS>/app/fn-strata`，复用 NAS
  登录态，无需额外开放端口给 UI。
- **OpenAI / Anthropic 兼容 API**（`/v1`，端口 8791）：可配置 API Key，供
  Claude Code、Codex CLI 等编码工具连接（网关强制登录态，命令行工具走端口）。
- **引擎与模型首启下载**：按显卡自动选择引擎（cuda12/cuda13/hip/sycl），
  断点续传 + 完整性校验，全部走官方更新链（feed 签名校验）。
- **fnOS 生命周期**：安装 / 启动 / 停止 / 状态 / 升级 / 卸载（卸载时可选
  保留或删除模型数据）。
- **应用内更新面板**：侧栏「更多」菜单 →「检查应用更新…」→ 检查本仓库 Release
  的更新 feed（`fn-strata-update.json`），SHA-256 校验后下载安装包（首次下载提示
  选保存目录，之后沿用，可在「更多 → 存储位置…」里改），再在 fnOS 应用中心 →
  手动安装里选择该文件。另有「前往 Releases」按钮；更新源可改为镜像站链接
  （默认 github.com）。官方「设置 → 关于 → 更新」面板（含自动检查、侧栏更新按钮）
  保持原样可用（v9 起还原）。
- **存储根目录自选与数据迁移**：侧栏「更多」→「存储位置…」用 fnOS 目录选择器（随包官方
  SDK，不可用时退化为手工输入）选存储根 / 数据 / 工作区 / 模型目录，写入
  `strata.env` 重启生效；可一键把现有 `strata-data`/`workspace`/`models` 迁到
  新根（同卷 rename、跨卷复制 + 校验后删源）。
- **模型目录**：在应用内「设置 → 存储 → 模型文件夹」修改（默认
  `/vol1/@appshare/fn-strata/data/models`）；数据卷之外的目录先在 fnOS 应用设置
  →「授权目录」里授权 ACL。
- **官方图标**：应用图标 / 桌面入口图标来自官方 Strata 图标（圆角透明底，64/256）。
- 应用标识 `fn-strata`：目录 `/vol1/@appcenter/fn-strata`、`/vol1/@apphome/fn-strata`、
  `/vol1/@appdata/fn-strata`、数据共享卷 `/vol1/@appshare/fn-strata/data`。
- **安全姿态**：专用包用户运行（非 root）；GPU 通过 `video`/`render` 附加组
  授权；`/api` 有同源 + token 防护；对外 `/v1` 建议设置 API Key。

> 已知边界：随包不含 DeepSeek Harness 组件（agent 会话），相关功能按官方设计
> 优雅降级为“直接路径 + 提示”，聊天/模型/API 等核心功能不受影响。

## 架构

```
fnOS 桌面入口 ──/app/fn-strata（NAS 登录态）──> 统一网关 ──app.sock──> gateway shim
                                                                     │ 剥前缀 + 注入 __STRATA_HOST__
                                                                     │ /__fnos/* 应用内面板 API（更新/存储/SDK/widget）
                                                                     ▼
编码工具/局域网 ──http://<NAS>:8791/v1（API Key）──────────> Strata App Host（随包 Node，0.0.0.0:8791）
                                                                    ├─ 官方 Web UI（host/dist，源码重建）
                                                                    ├─ /api/*   聊天、模型库、引擎管理、调优
                                                                    ├─ /v1/*    OpenAI 兼容 API（可配 Key）
                                                                    └─ Strata Control（内嵌 Python）
                                                                         └─ runtime start → Strata 引擎进程
                                                                              引擎/模型由 UI 首启下载（官方机制）
数据：设置与聊天记录 → @apphome；引擎组件/模型/工作区 → 应用数据共享卷
```

fpk 内容 = fpk 模板（本仓库，含网关适配器 `app/shim/gateway.mjs`）+ 构建时
注入的官方构件：`app/fn-strata/{host,node,control}`。不打入引擎与模型
（体积、多卡适配）。

> 为什么 UI 要源码重建：官方 UI 以根路径构建（`/assets/*` 根绝对），在网关
> 前缀 `/app/fn-strata` 下资源会 404。官方 UI 的 HTTP 客户端原生支持
> `globalThis.__STRATA_HOST__` 基址注入（`src/lib/client.ts`），因此用官方
> 源码 + `vite build --base=./` 重建 + 网关注入适配器即可零源码修改跑在网关下。
> 详见 [docs/fnos-integration.md](docs/fnos-integration.md)。

## 仓库结构

```
fpk-template/            fpk 项目模板（manifest、权限、资源、网关入口、cmd/*、shim、wizard）
tools/fpk-build/         构建管线：build.py 一键 拉源码→下载构件→校验→构建 UI→组装→fnpack
docs/fnos-integration.md fnOS 集成决策、网关适配器说明、真机验收清单、风险与修复指引
docs/update-strata.md    Strata 新版本快速重打包流程
.github/workflows/       GitHub Actions 自动构建（每天检查上游新版 → 构建 → GitHub Release）
```

## 快速构建

构建产物：`build/fn-strata-<版本>.fpk`。**新 Strata 版本默认是纯版本号**（如 `fn-strata-0.2.36.fpk`，
不带任何后缀）；只有同一 Strata 版本需要重新打包时才带修订后缀（如 `fn-strata-0.2.35-8.fpk`）。
版本号自动取 Strata 版本。需要：Python ≥3.11、Node ≥24.12、git（均 Windows 可用）。

### 方式 A：Windows 本机（推荐）

```powershell
python tools/fpk-build/build.py                 # 最新正式版 → build/fn-strata-<版本>.fpk
python tools/fpk-build/build.py --version 0.2.35   # 钉定版本
python tools/fpk-build/build.py --rev 1         # 同版本重新打包 → 带 -1 后缀
python tools/fpk-build/build.py --smoke         # 追加本地冒烟测试（host+shim）
```

管线全在 Windows 上跑：git 稀疏克隆官方源码（tag 钉定）→ 下载官方 Control
tar.gz 与 nodejs.org Node（校验和取自 Strata 官方 `fetch-node.sh`）→
SHA-256/Ed25519 校验 → `npm ci` + `vite build --base=./` → 组装 → fnpack。

### 方式 B：GitHub Actions（零本地环境）

推送本仓库到 GitHub 后：`.github/workflows/build-fpk.yml` **每天**检查上游最新正式版，
有新版就自动构建并发布本仓库的 GitHub Release（tag `fn-strata-<fpk版本>`，附
`fn-strata-*.fpk` + `MANIFEST.txt`；已发布过则跳过）。也可 **Actions → Auto build fpk
(Strata latest) → Run workflow** 手动触发（可填 Strata 版本 / rev / force）。

## 安装

```bash
# fnOS 设备上（推荐，脚本化）
appcenter-cli install-fpk build/fn-strata-0.2.35-2.fpk
```

或：应用中心 → 手动安装入口 → 选择 `.fpk`。本地 `--nosign` 包安装时会出现
“未经验证”安全提示，属预期行为（不上架商店时无需处理）。

## 首次使用

1. 桌面打开 **Strata** 入口 → 网关地址 `http://<NAS>/app/fn-strata` 加载官方 UI
   （已带 NAS 登录态）。
2. 按 UI 提示下载引擎（约 0.5–0.7 GB，按显卡自动选择，可断点续传）。
3. 模型目录：默认 `/vol1/@appshare/fn-strata/data/models`（数据共享卷；模型数十 GB，
   勿放系统分区）。在应用内「设置 → 存储 → 模型文件夹」可修改（填绝对路径；不搬运
   已有模型；数据卷之外的目录先在 fnOS 应用设置→授权目录 授权）。
4. 下载模型包 → 开始聊天；流式输出、图片上传均可用。
5. 需要让其他设备/编码工具接入时：在 UI 中启用 `/v1` 的 API Key，
   Base URL 填 `http://<NAS IP>:8791/v1`（网关强制登录态，命令行工具走端口）。

> ⚠️ 安全：8791 端口面向局域网开放。请勿将其端口映射到公网；远程访问建议
> 使用 fnOS 防火墙限制来源或 Tailscale 等组网方式。对外提供 API 务必设置 Key。

## 数据目录

| 数据 | 位置 | 说明 |
| --- | --- | --- |
| 设置、聊天记录 | `/vol1/@apphome/fn-strata/.strata`（`TRIM_PKGHOME`） | 升级/重启保留 |
| 引擎组件、工作区 | `/vol1/@appshare/fn-strata/data/`（`TRIM_DATA_SHARE_PATHS`） | `strata-data/`、`workspace/` |
| 模型（默认） | `/vol1/@appshare/fn-strata/data/models` | 应用内「设置 → 存储 → 模型文件夹」可改（`STRATA_MODELS_DIR` 为默认值） |
| 日志、PID、临时 | `/vol1/@appdata/fn-strata`（`TRIM_PKGVAR`）、`TRIM_PKGTMP` | 卸载可选清理 |

## 更新 Strata

**本地跟随最新（无需改代码）**：克隆仓库后直接运行即可，脚本会每次刷新上游
`releases/latest/download/latest.json`、自动拉源码/构件、校验并打包：

```bash
python tools/fpk-build/build.py
# → build/fn-strata-<版本>.fpk
appcenter-cli install-fpk build/fn-strata-<版本>.fpk   # 升级安装，数据保留
```

`tools/fpk-build/pins.toml` 的 `[strata] version` 留空 = 跟随最新；要钉定某版本可填上，
或 `python tools/fpk-build/build.py --version 0.2.40`。每次运行都会刷新 latest.json，
feed/签名/校验和/图标等 meta 按 Strata 版本分目录缓存，新版本不会命中旧缓存。

**GitHub 自动构建**：`.github/workflows/build-fpk.yml` 每天检查上游最新版，有新版
自动构建并发布 GitHub Release（`fn-strata-<fpk版本>`，含 fpk + MANIFEST.txt）。

完整流程与验证清单：[docs/update-strata.md](docs/update-strata.md)。

## 常见问题

- **打开入口显示“拒绝连接”**：确认应用中心里 Strata 为“运行中”；若启动失败，
  错误提示与 `/var/apps/fn-strata/var/host.log` 会给出原因（端口占用、数据目录
  权限、包不完整等）。
- **启动失败提示端口占用**：`manifest` 已声明 `checkport=true`，系统会阻止
  占用端口的启动；按提示改端口（见 docs/fnos-integration.md 的端口说明）。
- **UI 提示找不到引擎/引擎不匹配**：官方机制会给出下载或提示；驱动过旧时
  自动落到 cuda12 引擎，仍不匹配则更新显卡驱动。
- **网关下聊天无流式输出**：SSE 经网关被缓冲的可能性存在（验收清单第 4 项）；
  若复现，把 `app/ui/config` 临时改回端口入口（`protocol=http`+`port=8791`）
  重打包即可回退，见 docs/fnos-integration.md §7。
- **停止后显存未释放**：应用停止会给引擎最多 120 秒优雅卸载；`nvidia-smi`
  确认。异常残留时重启应用或 NAS。
- **包用户 GPU 权限不足**：见 [docs/fnos-integration.md](docs/fnos-integration.md)
  的「GPU 权限」小节（含最小修复步骤）。
- **从旧 `strata` 应用迁移**：应用标识/目录已改为 `fn-strata`。请先**卸载旧 `strata` 应用**
  （否则 8791 端口会被占用）再安装新包；旧数据不会自动迁移，迁移命令见
  [docs/fnos-integration.md](docs/fnos-integration.md) §9.1。
- **界面图标不显示 / 按钮排版错乱**：v3 已修复（把源码硬编码的根绝对资源路径在构建时
  相对化）；请安装 0.2.35-5 或更新。
- **「有可用更新」点了没反应 / 官方「检查更新」**：v3 已修复版本误判；v7 曾隐藏
  「设置 → 关于 → 更新」整块与侧栏更新按钮并屏蔽 `/api/updates/check`，**v9 已还原**
  官方更新面板与真实检查。**fnOS 包更新**：fnOS 应用中心，或侧栏「更多」→
  「检查应用更新…」——读本仓库 Release feed，SHA-256 校验后下载安装包（首次选保存
  目录，之后沿用，可在「存储位置」里改，再到 fnOS 应用中心 → 手动安装里选它；
  「前往 Releases」按钮可打开 release 页）；更新源可改镜像站链接（默认 github.com）。
  若「检查更新」报 feed HTTP 404：通常是该 Release 缺少 `fn-strata-update.json`
  资产（v7 已重建 0.2.40-1 修复，且 workflow 缺 feed 会自愈）。
- **首启「无法读取下载列表」/ 检查更新失败，报 `'0.2.35\r' is not a version number…`**：
  根因是 Windows 上写的 `PAYLOAD-VERSION` 带了 CRLF，`STRATA_APP_VERSION` 末尾混入 `\r`。
  v5（0.2.35-7）已修（LF 写入 + 解析时 strip），装新包即可。
- **已有模型文件怎么用 / 为什么加载还会下载**：把文件放进默认模型目录
  `/vol1/@appshare/fn-strata/data/models`（fn-strata 数据共享卷）即可，不用改设置；
  或在 Models →「Use model files I have」先 Check，看 **Missing** 列表——只下载缺失文件
  （Qwen4 prepared 件/视觉 reader/draft 拖片等可选件按需）。详见
  [docs/fnos-integration.md](docs/fnos-integration.md) §11。

## 开源与许可

- 本仓库代码：[MIT](LICENSE)。
- Strata 及构建时获取的官方构件/源码：上游 MIT，版权归上游所有，本仓库不分发；
  详见 [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)。
- 推送到你的 GitHub：仓库已关联 remote 时直接 `git push -u origin main`；
  未关联时 `git remote add origin <你的仓库地址>`。
