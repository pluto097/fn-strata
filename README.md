# Strata for fnOS — 飞牛 fnOS 原生应用

把 [Strata](https://github.com/Niko1221/Strata)（本地大模型推理应用）移植打包为
飞牛 fnOS **原生 fpk 应用**：官方 UI、官方完整核心功能、官方构件零修改；
Strata 发布新版后，**一条命令重新构建 fpk**。

- 上游：[Niko1221/Strata](https://github.com/Niko1221/Strata)（MIT）
- 本仓库：fpk 模板 + 构建管线 + 文档。**不含任何上游二进制**——构建时从官方
  Releases 下载并校验（SHA-256 + Ed25519 feed 签名），见 [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)。
- 目标环境：飞牛 fnOS（x86_64，NVIDIA/AMD/Intel 显卡均可，引擎按卡自动下载）。

## 功能

- **官方 Web UI**（Strata App Host 无头模式，构件原样）：聊天、模型库、引擎
  管理、自动调优、图片识别、外部模型 API 等。
- **OpenAI / Anthropic 兼容 API**（`/v1`）：可配置 API Key，供 Claude Code、
  Codex CLI 等编码工具连接（官方 `strata connect` 同款地址格式）。
- **引擎与模型首启下载**：按显卡自动选择引擎（cuda12/cuda13/hip/sycl），
  断点续传 + 完整性校验，全部走官方更新链。
- **fnOS 生命周期**：安装 / 启动 / 停止 / 状态 / 升级 / 卸载（卸载时可选
  保留或删除模型数据）。
- **安全姿态**：专用包用户运行（非 root）；GPU 通过 `video`/`render` 附加组
  授权；`/api` 有同源 + token 防护；对外 `/v1` 建议设置 API Key。

## 架构

```
fnOS 桌面入口/浏览器 ──http──> Strata App Host（随包 Node，0.0.0.0:8791）
                                 ├─ 官方 Web UI（host/dist）
                                 ├─ /api/*   聊天、模型库、引擎管理、调优
                                 ├─ /v1/*    OpenAI 兼容 API（可配 Key）
                                 └─ Strata Control（内嵌 Python）
                                      └─ runtime start → Strata 引擎进程
                                           引擎/模型由 UI 首启下载（官方机制）
数据：设置与聊天记录 → @apphome；引擎组件/模型/工作区 → 应用数据共享卷
```

fpk 内容 = fpk 模板（本仓库）+ 官方构件（构建时注入）：
`app/strata/{host,node,control,harness}`。不打入引擎与模型（体积、多卡适配）。

> 为什么用端口服务而不是统一网关：官方 UI 以根路径构建（`/assets/*`、`/api/*`
> 根绝对路径），在网关前缀下无法工作，除非改源码重 build UI——本方案坚持
> 官方构件零修改。网关接入方案见 [docs/fnos-integration.md](docs/fnos-integration.md)。

## 仓库结构

```
fpk-template/            fpk 项目模板（manifest、权限、资源、入口、cmd/*、wizard）
tools/fpk-build/         构建管线：build.py 一键 下载→校验→解包→组装→fnpack
docs/fnos-integration.md fnOS 集成决策、真机验收清单、风险与修复指引
docs/update-strata.md    Strata 新版本快速重打包流程
.github/workflows/       GitHub Actions 云端构建（可选路径）
```

## 快速构建

构建产物：`build/strata-<版本>-<修订>.fpk`（如 `strata-0.2.35-1.fpk`）。版本号自动取 Strata 版本。

### 方式 A：Windows 本机（下载/校验/组装/打包）+ WSL（解包）

```powershell
# 1) 安装 WSL（如尚未安装，需重启一次）
wsl --install
# 2) 一键构建（fetch/verify/assemble 在 Windows，extract 自动走 WSL，
#    fnpack 自动下载 Windows 版）
python tools/fpk-build/build.py
```

### 方式 B：直接在 fnOS 设备上构建（无需 WSL）

fnOS 基于 Debian，可直接在 NAS 上完成全部步骤：

```bash
sudo apt-get install -y squashfs-tools curl   # 解包工具
git clone https://github.com/pluto097/fn-strata.git && cd fn-strata
python3 tools/fpk-build/build.py
```

### 方式 C：GitHub Actions（零本地环境）

推送本仓库到 GitHub → **Actions → Build fpk → Run workflow**（可填 Strata
版本，默认最新）→ 运行结束后下载 `strata-fpk` artifact。

## 安装

```bash
# fnOS 设备上（推荐，脚本化）
appcenter-cli install-fpk build/strata-0.2.35-1.fpk
```

或：应用中心 → 手动安装入口 → 选择 `.fpk`。本地 `--nosign` 包安装时会出现
“未经验证”安全提示，属预期行为（不上架商店时无需处理）。

## 首次使用

1. 桌面打开 **Strata** 入口（或浏览器访问 `http://<NAS IP>:8791`）。
2. 按 UI 提示下载引擎（约 0.5–0.7 GB，按显卡自动选择，可断点续传）。
3. 在 UI「设置 → 存储」把模型目录指到数据共享卷（模型数十 GB，勿放系统分区）。
4. 下载模型包 → 开始聊天；流式输出、图片上传均可用。
5. 需要让其他设备/编码工具接入时：在 UI 中启用 `/v1` 的 API Key，
   Base URL 填 `http://<NAS IP>:8791/v1`。

> ⚠️ 安全：8791 端口面向局域网开放。请勿将其端口映射到公网；远程访问建议
> 使用 fnOS 防火墙限制来源或 Tailscale 等组网方式。对外提供 API 务必设置 Key。

## 数据目录

| 数据 | 位置 | 说明 |
| --- | --- | --- |
| 设置、聊天记录 | `@apphome`（`TRIM_PKGHOME`） | 升级/重启保留 |
| 引擎组件、模型、工作区 | 应用数据共享卷（`TRIM_DATA_SHARE_PATHS`） | 安装时创建，UI 内可改模型目录 |
| 日志、PID、临时 | `@appdata`（`TRIM_PKGVAR`）、`TRIM_PKGTMP` | 卸载可选清理 |

## 更新 Strata

```bash
python tools/fpk-build/build.py --version 0.2.40   # 或 --latest
appcenter-cli install-fpk build/strata-0.2.40-1.fpk  # 升级安装，数据保留
```

完整流程与验证清单：[docs/update-strata.md](docs/update-strata.md)。

## 常见问题

- **启动失败提示端口占用**：`manifest` 已声明 `checkport=true`，系统会阻止
  占用端口的启动；按提示改端口（见 docs/fnos-integration.md 的端口说明）。
- **UI 提示找不到引擎/引擎不匹配**：官方机制会给出下载或提示；驱动过旧时
  自动落到 cuda12 引擎，仍不匹配则更新显卡驱动。
- **停止后显存未释放**：应用停止会给引擎最多 120 秒优雅卸载；`nvidia-smi`
  确认。异常残留时重启应用或 NAS。
- **包用户 GPU 权限不足**：见 [docs/fnos-integration.md](docs/fnos-integration.md)
  的「GPU 权限」小节（含最小修复步骤）。

## 开源与许可

- 本仓库代码：[MIT](LICENSE)。
- Strata 及构建时下载的官方构件：上游 MIT，构件版权归上游所有，本仓库不分发；
  详见 [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)。
- 推送到你的 GitHub：仓库已关联 remote 时直接 `git push -u origin main`；
  未关联时 `git remote add origin <你的仓库地址>`。
