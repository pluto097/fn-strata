# fnOS 集成说明

本文记录 Strata for fnOS 的集成决策、设备端布局、权限处理与真机验收清单。
规范依据：飞牛开发者文档 <https://developer.fnnas.com/llms-full.txt>（2026-12 快照）。

> **当前应用标识（2026-12-30）**：注册包名与 `manifest.appname` 为
> `com.pluto097.strata`，网关前缀为 `/app/com.pluto097.strata`，载荷目录为
> `app/com.pluto097.strata`。Linux 包用户/组为 `com_pluto097_strata`（用户名不
> 直接使用反向域名中的点号）。下文 §9 等历史验收记录保留当时的 `fn-strata`
> 标识，GitHub 仓库与 Release/feed 命名不变。

## 1. 总体方案

| 决策 | 选择 | 原因 |
| --- | --- | --- |
| 运行形态 | 原生 fpk（非 Docker） | 用户要求；原生生命周期可控、无容器层 |
| UI | Strata App Host 无头模式（`node server/index.mjs --dist dist`） | 官方支持的无壳运行方式；官方 UI 源码原样 |
| 访问方式 | **统一网关为主**（`/app/com.pluto097.strata`，复用 NAS 登录态）+ **保留 8791 端口**（`service_port=8791`，`checkport=true`） | 网关复用系统域名与登录态；端口保留供 `/v1`（编码工具无法携带 NAS 登录态过网关）与网关异常时的备用 UI 访问 |
| 运行用户 | 专用包用户 `com_pluto097_strata`（`run-as: package`） | fnOS FAQ 明确禁止 root 常驻；GPU 用附加组 |
| GPU 授权 | `join-groups: ["video", "render"]` | fnOS FAQ 推荐方式（设备文件权限 + 附加组） |
| 引擎/模型 | 不随 fpk 分发，首启在官方 UI 内下载 | fpk 体积、多显卡适配、官方更新链（feed 签名校验） |
| 构件来源 | 源码模式：官方源码（git tag 钉定，host server 原样）+ UI 源码重建（`vite build --base=./` + 构建期 fnOS 补丁，官方 git 仓库零改动）+ nodejs.org 官方 Node（校验和取自 Strata 官方 `fetch-node.sh`）+ 官方 Control tar.gz（SHA-256） | 全管线 Windows 可跑；每个构件可独立校验；harness 不含（agent 功能按官方设计降级） |
| 网关适配 | `app/shim/gateway.mjs`（零依赖 Node 反向代理） | 官方 UI 根路径构建与网关前缀冲突的桥接层，见 §7 |

## 2. 安装后的目录布局

fnOS 框架目录（`/var/apps/com.pluto097.strata/`）与数据卷映射：

| 路径 | 环境变量 | 内容 |
| --- | --- | --- |
| 框架目录 | — | `manifest`、`cmd/`、`config/`（privilege/resource）、`ICON*.PNG`、`wizard/` |
| `target` → @appcenter 卷 | `TRIM_APPDEST` | **`app.tgz` 内容直接解包在此根**：`com.pluto097.strata/{host,node,control}`、`shim/gateway.mjs`、`app.sock`（运行时）、`config/strata.env.example`、`ui/` |
| `etc` → @appconf 卷 | `TRIM_PKGETC` | `strata.env`（用户可改）、`install-meta.conf`、`update.conf`（appcenter-cli 路径与 sudoers 探测结果，install/upgrade 回调写；网关读取） |
| `var` → @appdata 卷 | `TRIM_PKGVAR` | `host.log`、`host.pid`、`shim.pid`、`state/`（XDG_STATE_HOME） |
| `home` → @apphome 卷 | `TRIM_PKGHOME` | 进程的 `HOME`：`.strata` 等（聊天记录、设置） |
| `tmp` | `TRIM_PKGTMP` | `cache/`（XDG_CACHE_HOME） |
| 数据共享卷 | `TRIM_DATA_SHARE_PATHS` | `strata-data/`（XDG_DATA_HOME → 引擎组件）、`workspace/`（STRATA_WORKSPACE）、`models/`（默认模型目录，STRATA_MODELS_DIR）；存储根可被 `STRATA_STORAGE_DIR` 覆盖（应用内面板写入，v6） |

> ⚠️ 注意：fpk 里 `app/` 目录的内容（`app.tgz`）安装后解到 **target 根**，不是
> `target/app/`。`cmd/main` 等脚本中的载荷路径均为 `${TRIM_APPDEST}/com.pluto097.strata/...`。

## 3. GPU 权限（风险 R1）

`config/privilege` 已声明 `join-groups: ["video", "render"]`。安装时
`install_callback` 会检查包用户对 `/dev/nvidia0`、`/dev/dri/renderD128` 的可读性
并写警告日志（`$TRIM_PKGVAR/install.log`）。

若日志出现权限警告，在 NAS 上以 root 执行最小修复（二选一，**不要 chmod 777**，
FAQ 明确禁止）：

```bash
# 查看设备节点属组
ls -l /dev/nvidia* /dev/dri/renderD*
# 方案 A：把包用户加入设备节点所属组（示例为 video）
usermod -aG video fn-strata
# 方案 B：udev 规则固定属组（持久，推荐）
echo 'KERNEL=="nvidia[0-9]*",GROUP="video",MODE="0660"' > /etc/udev/rules.d/99-strata-gpu.rules
echo 'KERNEL=="renderD*",GROUP="render",MODE="0660"' >> /etc/udev/rules.d/99-strata-gpu.rules
udevadm control --reload && udevadm trigger
```

修复后在应用中心重启 Strata。

## 4. memlock（风险 R2）

Strata 引擎需要锁定内存（官方 Docker 使用 `--ulimit memlock=-1:-1`）。
`install_callback` 在满足条件时（root 运行且当前 hard limit 非 unlimited）自动写入
`/etc/security/limits.d/90-fn-strata.conf`。

注意：limits.d 是否作用于 fnOS 的应用启动路径取决于其进程派生方式（PAM 登录会话
通常生效，守护进程派生可能不生效）。若引擎报内存/锁页相关错误，用
`runuser -u fn-strata -- bash -lc 'ulimit -l'` 检查；必要时联系 fnOS 或改用
`prlimit` 包装启动（当前 `cmd/main` 未使用，保持官方命令原样）。

## 5. 安全姿态

- `/api`（主机控制面）：同源 Origin 校验 + 每次启动随机 `x-strata-token`
  （host 注入页面 `<meta name="strata-token">`），跨站请求被拒绝（上游
  request-guard 机制，原样保留）。经网关时 shim 把转发请求的 `Host` 头设为
  `Origin` 的 authority，保证 host 的同源判定（origin == host）通过；host 绑定
  `0.0.0.0`，不做额外 Host 白名单校验。
- `/v1`（OpenAI 兼容 API）：CORS 全开；对外提供时应在 UI 设置 API Key。
  网关会强制校验 NAS 登录态，命令行工具（curl/Claude Code/Codex）无法过网关，
  一律走 8791 端口。
- 8791 端口面向局域网：**不要端口映射到公网**；远程访问用 fnOS 防火墙限制来源
  或 Tailscale 等组网。
- 网关入口（`/app/fn-strata`）：仅已登录 NAS 用户可访问（fnOS 网关校验会话），
  并附带 `X-Trim-Userid` 等用户头（Strata v1 未消费这些头，仅透传）。
- fnOS 开放 API 已接入（v6）：`config/resource` 声明 `api-scope:
  trim.file.userAccess,trim.file.sharedAccess`；网关把 `POST /__fnos/storage` 的
  模型目录同步 best-effort 代理到 host 的 `/api/storage/models-directory`（unix 侧
  `POST /api/v1/trimapp`，`Bearer $TRIM_API_TOKEN`）；应用内面板的目录选择器用官方
  SDK `@trimjs/web-app`（`pickUserFile`，构建时内置为 `app/shim/vendor/trim-sdk.js`，
  fnOS 版本不足或 SDK 缺失时退化为手工输入路径）。默认模型目录仍为数据共享卷下的
  `models/`（`STRATA_MODELS_DIR`），存储根可被 `STRATA_STORAGE_DIR` 覆盖。

## 6. 真机验收清单

在 x86_64 + NVIDIA 的 fnOS 测试机上：

1. `appcenter-cli install-fpk build/fn-strata-<ver>-<rev>.fpk` 安装成功，桌面出现 Strata 图标。
   （构建管线已在打包后重写 tar 权限：`cmd/*`、node 二进制、control 可执行文件
   均带可执行位；若手工解包过旧版 fpk 可用 `ls -l /var/apps/fn-strata/target/strata/node/node`
   抽查。）
2. 打开桌面入口 → 加载 `http://<NAS>/app/fn-strata` → 官方 UI 出现（已带 NAS 登录态，
   无需再输密码）；硬件检测列出 NVIDIA 卡；引擎建议与驱动匹配
   （cuda13 需驱动 ≥580.65，否则落 cuda12）。
3. UI 下载引擎（校验通过）→ 模型目录：默认 `/vol1/@appshare/fn-strata/data/models`，可在应用内「设置 → 存储 → 模型文件夹」修改 → 下载模型包。
4. **聊天流式输出正常（SSE 经网关不缓冲——关键验证项，见 §7.3 风险 R-A）**；
   图片上传可用（VISION 开启时）；大引擎文件导入（`/api/engine/from-file`）
   经网关不被截断（风险 R-D；受限时改用端口页操作）。
5. 另一台机器：`curl http://<NAS>:8791/v1/models`（带 UI 配置的 Key）+ 一次
   chat completion；Claude Code/Codex 等工具可连接。
6. 网关异常回退演练：手动杀掉 shim 进程（`kill $(cat /var/apps/fn-strata/var/shim.pid)`）
   → 端口入口 `http://<NAS>:8791` 仍可用 → 重启应用后网关入口恢复。
7. 应用中心停止 → `nvidia-smi` 显存释放（最多等 120s 优雅卸载）；启动恢复。
8. NAS 重启 → 应用自启；模型可直接加载。
9. 升级安装新版本 fpk → 聊天记录、模型、引擎仍在，服务正常。
10. 卸载：选“删除”后数据卷无残留、无进程；选“保留”后文件仍在。
11. `ps -u fn-strata` 确认非 root；`id fn-strata` 含 video/render；
    `$TRIM_PKGVAR/install.log` 无权限警告。
12. **应用内面板（v7）**：侧栏「更多」菜单有「检查应用更新…」「存储位置…」两项；
    原「设置 → 关于 → 更新」区块不显示、侧栏无更新按钮；「检查更新」返回 feed 版本或
    feedError（不崩、可强制刷新）；「更新源」可改镜像链接（默认 github.com）并恢复默认；
    存储面板目录选择器能打开（或退化为手工输入），保存并重启后新根生效；迁移完成后
    抽查新根下模型/工作区文件齐全。

## 7. 统一网关适配器（v2 实现）

### 7.1 为什么需要适配器

官方 UI 以 Vite 默认 `base='/'` 构建：`index.html` 引 `/assets/*`、组件内
`fetch('/api/*')`、`fetch('/icons/sprite.svg')` 均为根绝对路径。fnOS 统一网关
把 `/app/fn-strata/*` 转发到应用 socket 且**保留前缀**，根绝对路径的请求会绕过
网关直接打到 NAS 根域 → 404。

### 7.2 适配方案（官方源码 + 构建期补丁）

1. **UI 源码重建**：官方源码 + `vite build --base=./`（命令行参数，不改代码）。
   资源、动态 import、CSS url、favicon 全部变为相对路径，前缀安全。
2. **基址注入**：官方 UI 的 HTTP 客户端（`src/lib/client.ts`）原生支持
   `globalThis.__STRATA_HOST__`（`BASE = __STRATA_HOST__ ?? ''`），`api.*` 与
   EventSource 全部走 `${BASE}${path}`。shim 对 HTML 响应注入
   `window.__STRATA_HOST__='/app/fn-strata'` → 主 API 层全部前缀安全。
3. **散落调用补丁**：约 13 处组件内直接 `fetch('/api/...')`/`fetch('/icons/...')`
   绕过 client.ts。shim 注入的适配器同时补丁 `fetch`/`EventSource`/URL，把
   `/api/`、`/icons/`、`/assets/` 开头的根绝对路径加上前缀。
4. **反向代理**：shim 监听 `${TRIM_APPDEST}/app.sock`（chmod 0666），剥前缀后
   流式反代到 `127.0.0.1:8791`；`Host` 头策略：带 `Origin` 的请求用 Origin 的
   authority（保证 host 同源判定通过），导航请求保持原样。SSE/流式/上传不缓冲。

### 7.3 风险与验证

| # | 风险 | 验证/缓解 |
| --- | --- | --- |
| R-A | 网关对 SSE（`/api/events`、聊天流）缓冲 | 验收清单第 4 项真机验证；Strata 客户端自带 10s 静默重连 watchdog，最坏为事件延迟；彻底失效则入口回退端口型（一行配置） |
| R-C | fetch 补丁遗漏某些根绝对调用 | 补丁覆盖三前缀；验收抽查：退出按钮、更新检查、引擎文件导入、sprite.svg |
| R-D | 网关对大上传（引擎导入 >500MB）的体积限制 | 真机探测；受限则文档指引在端口页（`:8791`）操作导入 |
| R-E | 网关改写 Host 头导致同源校验 403 | shim 已用 Origin authority 作 Host；若仍 403，查 host.log 的 request-guard 记录 |

### 7.4 回退路径

若网关方案在真机上不可接受：`app/ui/config` 改回端口入口
（`"protocol": "http", "port": "8791", "url": "/"`，去掉 gateway 两字段），
重新构建即可；shim 与 `app.sock` 保留不影响端口入口。

### 7.5 应用内面板（「更多」菜单）与 `__fnos` 路由（v6；v7 并入「更多」）

网关在剥前缀转发时向页面注入面板脚本（`app/shim/widget.js`，`<script>` 标签随注入
适配器一起下发），全部走网关前缀、继承 NAS 登录态校验。v7 起不再有右下角悬浮球：
入口在官方侧栏「更多」菜单（FloatingMenu，portal 到 body 的 `div.menu[role=menu]`，
`aria-label` 与 `.nav__more` 按钮相同）里注入两项——「检查应用更新…」和
「存储位置…」，各打开一个居中对话框（遮罩 + ×/Esc 关闭）。

- **更新检查 / 下载安装包**：`GET /__fnos/update` 读本仓库 Release 的更新 feed
  （默认 `https://github.com/pluto097/fn-strata/releases/latest/download/fn-strata-update.json`，
  6 小时缓存，`force=1` 立即刷新）；`POST /__fnos/update/download` 流式下载到所选
  下载目录并计算 SHA-256（`.part` 落盘完成后改名）。v8 起新面板不再提供应用内一键
  安装：下载完只显示文件完整路径与「fnOS 应用中心 → 手动安装 → 选择该文件」指引。
  `POST /__fnos/update/install` 仅保留给 0.2.40-1 旧 widget 升级过渡（legacy，见 §14）。
  状态：`update-state.json`。
- **下载目录（v8）**：`POST /__fnos/update/download-dir {dir}` 写
  `$TRIM_PKGETC/update-download.json`（空=清空）；未设置时 `/update/download` 返回
  `409 {code:'no_download_dir'}`。面板首次点「下载安装包」先弹目录选择器（fnOS SDK，
  失败退化手工输入）→ 保存 → 立即下载；之后沿用该目录。`GET /__fnos/storage` /
  `GET /__fnos/update` 的 `downloadDir` 显示当前值，「存储位置」里的「下载目录…」可改。
- **前往 Releases（v8）**：`GET /__fnos/update` 返回 `releasesUrl`（默认
  `https://github.com/pluto097/fn-strata/releases`；base 型镜像源 →
  `<base>/pluto097/fn-strata/releases`），面板按钮新开窗口打开。
- **更新源（镜像站）**：默认 `https://github.com`。可在更新对话框的「更新源」里填
  base 地址（与 GitHub 同构路径）或完整 feed URL（`.json` 结尾）→
  `POST /__fnos/update/source` 保存到 `$TRIM_PKGETC/update-source.json`（空值=恢复
  默认，同时清 feed 缓存）；base 模式下 feed 里的 `https://github.com/...` 下载地址
  会换成镜像前缀。部署级可用 `STRATA_FNOS_UPDATE_FEED` 覆盖（优先级：UI 设置 →
  该 env → 默认）。**别用 `STRATA_UPDATE_FEED`**：上游 host 的 Control 运行时把它
  当官方 Control/引擎 feed 的 `--feed`，会互相污染。
- **官方更新面板（v9 还原）**：v7 曾用网关直接应答 `GET /api/updates/check`
  （`current` + `fnos:true`）并让 widget 用 class 隐藏「设置 → 关于 → 更新」区块、
  侧栏 `.nav-update-btn`、清 `localStorage['strata.update-check.v1']`；**v9 已全部撤掉**：
  `/api/updates/check` 正常转发 host（Control 官方检查），官方更新面板、自动检查开关、
  Installed engines/Diagnostics 与侧栏更新按钮都按上游原样显示。8791 端口直连本来就是官方原样。
- **存储根目录与迁移**：`GET /__fnos/storage` 返回当前存储根 / 数据 / 工作区 /
  模型目录及覆盖状态；`POST /__fnos/storage` 把 `STRATA_STORAGE_DIR` /
  `STRATA_DATA_DIR` / `STRATA_WORKSPACE` / `STRATA_MODELS_DIR` 写入 `strata.env`
  （逐行原子重写），best-effort 同步 host 的模型目录注册，可选触发应用重启；
  `POST /__fnos/storage/migrate` 把旧存储根下 `strata-data` / `workspace` / `models`
  迁到新根（同卷 `rename`、跨卷复制 + 大小校验后删源），进度见 `migrate-state.json`。
  v8 修复：只带 `{restart:true}` 的 `POST /__fnos/storage` 也接受（此前被
  「没有要写入的目录」400 挡掉，导致选完目录点「保存并重启」失败）。
- `GET /__fnos/widget.js`（面板脚本）、`GET /__fnos/sdk.js`（目录选择 SDK 包成
  经典脚本，未内置时返回 404 JSON）。

## 8. 端口变更

当前固定 8791。变更方法：`fpk-template/manifest` 的 `service_port` 修改后
重新构建（网关入口不依赖端口；`app/ui/config` 为网关型，无 port 字段）。
fnOS ≥1.2.1200 支持向导变量（`service_port=${wizard_port}` + `wizard/install`
表单），可作为后续增强（需同时设置 `os_min_version=1.2.1200`）。
## 9. v3 (0.2.35-5) 变更

### 9.1 应用标识改为 fn-strata

- `manifest.appname=fn-strata`；安装目录 `/vol1/@appcenter/fn-strata`、`/vol1/@apphome/fn-strata`、`/vol1/@appdata/fn-strata`；
  数据共享卷 `/vol1/@appshare/fn-strata/data`（`config/resource` 的 `fn-strata/data`）。包用户/组 `fn-strata`。
- 网关前缀 `/app/fn-strata`：`app/ui/config`、`cmd/main` GATEWAY_PREFIX、gateway shim 默认值三处一致。
- 载荷顶层目录 `${TRIM_APPDEST}/fn-strata/{host,node,control}`（原 `strata/`）。
- **迁移**：新旧是两个应用。先卸载旧 `strata` 应用（否则 8791 端口会被旧应用占用），旧数据不会自动迁移。可选手动迁移（停掉旧应用后，以 root）：
  ```bash
  mv /vol1/@apphome/strata/.strata /vol1/@apphome/fn-strata/.strata      # 设置/聊天/状态
  mv /vol1/@appshare/strata/data/* /vol1/@appshare/fn-strata/data/        # 引擎组件 / 工作区 / 模型
  chown -R fn-strata:fn-strata /vol1/@apphome/fn-strata /vol1/@appshare/fn-strata/data
  ```
  或在新应用里重新下载模型。旧的 state.json 里记录的模型目录如已不存在，在应用内设置里重新指定即可。

### 9.2 模型存储目录（应用内设置）

- 默认 `${data_share}/models` → `/vol1/@appshare/fn-strata/data/models`（`cmd/main setup_env` 的 `STRATA_MODELS_DIR` 默认值；`strata.env` 可覆盖）。host 的 `defaultModelDirectory()` 读取它（state 无 modelsDir 时）。
- 修改：在 **Strata 应用内「设置 → 存储 → 模型文件夹」**里改 —— host 自带 `/api/storage/models-directory`
  （`validateModelsDirectory + changeModelsDirectory` 保存 `state.modelsDir`，持久且优先于 env）。
  浏览器环境没有系统文件夹选择器时，UI 会弹输入绝对路径的对话框。
  - 目录需存在且应用用户（`fn-strata`）可写；数据卷之外的目录请先在 fnOS「应用设置 → 授权目录」授予 ACL。
  - **不移动已有模型文件**：请把旧模型移到新目录，或选空目录后重新下载。
- v3 曾加过 fnOS `wizard/config` 的「模型存储目录」字段与右下角「飞牛应用设置」按钮（@trimjs/web-app SDK、
  `micro_app=true`）——v4 已全部移除，改回应用内设置；v6（0.2.35-9）重新引入该 SDK 作为
  应用内存储面板的目录选择器（见 §7.5；v7 起从「更多 → 存储位置…」打开），
  `micro_app=true` 也回到 manifest。
- v6 存储根：`STRATA_STORAGE_DIR` 一次覆盖数据共享卷根（`cmd/main` 的存储根默认即数据
  共享卷，导出 `STRATA_STORAGE_ROOT` + XDG_DATA_HOME/`STRATA_WORKSPACE`/`STRATA_MODELS_DIR`）；
  `STRATA_DATA_DIR` / `STRATA_WORKSPACE` / `STRATA_MODELS_DIR` 可分别覆盖各自子目录；
  应用内面板可一键把旧根的 `strata-data`/`workspace`/`models` 迁到新根。

### 9.3 「有可用更新」提示点过没反应

- 原因：此前 `STRATA_APP_VERSION` = fpk 版本 `0.2.35-N`。Control 的 `app_version_key()` 把带 `-` 的当预发布（键值 < 正式版 `0.2.35`）→ feed 的 app 版本永远"更新"；
  而 fpk 里没有 Tauri shell 更新桥（`appUpdater=null`），点更新只会更新 Control/引擎，装不了 app → 提示永远在。
- 修复：`cmd/main` 的 `STRATA_APP_VERSION` 改取 `PAYLOAD-VERSION` 的 `strata_version`（0.2.35）→ 状态 current，提示消失。
- **应用本体更新走 fnOS 应用中心（安装新 fpk）或侧栏「更多」→「检查应用更新…」**
  （读本仓库 Release feed，SHA-256 校验后下载安装包；v8 起下载完到 fnOS 应用中心 →
  手动安装 选择该文件，见 §7.5/§14）；v7 曾隐藏原「设置 → 关于 → 更新」区块与侧栏
  更新按钮并屏蔽 `/api/updates/check`，**v9 已还原**官方更新面板与真实检查。

### 9.4 UI 图标不显示 / 按钮排版错乱

- 源码硬编码的根绝对路径 `/icons/sprite.svg`（`<use href>` 图标 sprite）、`/brand/*.svg`、`/examples/*.svg`、`/strata-done-sound.wav` 不走 window.fetch，
  fetch 前缀补丁覆盖不到；网关下走根路径 404 → 图标全缺、按钮只剩错位文字。
- 修复：`build.py` 的 `stage_build_ui` 后处理 `_rewrite_root_absolute_assets(dist)` 把 dist 内 JS/CSS/HTML 中这些字面量改为 `./…` 相对路径，并断言无残留（不动 `/api/`、`/v1`）。

### 9.5 官方图标

- 来源：官方 `app/desktop/src-tauri/icons/icon.png`（tag v0.2.35，512×512 RGBA 圆角透明底；sha256 3b26050b…）。
- Pillow LANCZOS 生成 `ICON.PNG`（64×64，规范要求；旧模板是 512）、`ICON_256.PNG`（256×256）、`app/ui/images/icon_64.png`、`icon_256.png`。

### 9.6 重启/安装的 sudoers（v6；v8 起只用于重启 + legacy 安装）

- `install_callback` / `upgrade_callback` 探测 `appcenter-cli` 后写
  `/etc/sudoers.d/90-fn-strata-appcenter`：包用户可 `sudo -n` 免密执行
  `appcenter-cli install-fpk|stop|start|restart fn-strata`；探测结果与 cli 路径写入
  `$TRIM_PKGETC/update.conf`（网关读取）。
- 用途：存储目录/迁移后的「重启 Strata」用 `stop/start`；`install-fpk` 是 v6 应用内
  一键安装的遗留权限，v8 起新面板不再调用（只给旧 0.2.40-1 widget 的升级过渡）。
- sudoers 写失败（如非 root 安装）时重启失败退化为提示手动重启（`restart:'none'`），不崩。

## 10. v5 (0.2.35-7) 修复：`STRATA_APP_VERSION` 末尾的 `\r`

- **根因**：Windows 上 `build.py` 用 `Path.write_text` 写 `PAYLOAD-VERSION` 得到 CRLF
  （`strata_version=0.2.35\r\n`）；`cmd/main` 的 `sed | head -n 1` 留下 `\r` →
  `STRATA_APP_VERSION="0.2.35\r"` → Control 的 `app_version_key()` 抛 FeedError
  （`'0.2.35\r' is not a version number (expected like 0.1.46 or 0.1.46.1)`）→
  `strata update --check` 恒 exit 5 → 首启「下载引擎」读不到下载列表、设置里「检查更新」失败。
- **修复**：`build.py` 新增 `_write_lf`，`PAYLOAD-VERSION` / `manifest` / `MANIFEST.txt`
  一律 LF 写入，并断言包内 `PAYLOAD-VERSION` 无 CR；`cmd/main` 解析 `strata_version` 后
  `tr -d '\r'` 并校验纯 `x.y.z`（不合法则回落 `TRIM_APPVER`）；`strata.env` 的
  `STRATA_MODELS_DIR` 等路径变量也去尾部 `\r`（Windows 编辑器可能写出 CRLF）。
- **效果**：`update --check` 恢复 → 引擎下载列表可读、可下载；Settings「检查更新」正常；
  `qwen4_family.app_too_old()` 也不再误判旧 app。

## 11. 使用已有模型文件（少下载）

- **最省事**：默认模型目录 `/vol1/@appshare/fn-strata/data/models` 就是 fnOS 文件管理里可见的
  fn-strata 数据共享卷 —— 把模型文件放进去即可，不需要改任何设置。
- **改目录**：应用内「设置 → 存储 → 模型文件夹」填绝对路径；数据卷外目录先在 fnOS
  「应用设置 → 授权目录」授权 ACL。`strata.env` 的 `STRATA_MODELS_DIR` 可作为默认值
  （`state.modelsDir` 为空时生效）。
- **Models →「Use model files I have」**：输入文件夹/文件路径 → **Check**（`strata scan`，只读）：
  - 列出识别到的文件与验证状态；**Missing** 列出缺少的文件（名字/大小/落点）——只有这些缺失
    文件才需要按「Download the missing …」下载；文件齐全时才会出现 `Start`（原地使用，不复制、不改名）；
  - 自定义量化/自制版本用「Use as my own build…」；
  - Qwen4 的 prepared 件（tiers）、视觉 reader（mmproj）、draft 拖片等属于上游的可选/准备件，
    加载时可能仍从云端下载——不想下就在 Models 页把 Drafting/图片等关掉，或选不含它们的加载方式。
- **仍出现「加载即从云端下载」且不明原因**：记下下载列表里的**文件名/大小**与当时的操作路径
  （Use model files → Start？普通 Load？），据此判断是 Missing 必需件还是可选件。

## 12. v6（0.2.35-9）：应用内更新与存储迁移

- **更新 feed**：workflow 每次 Release 随 fpk 上传 `fn-strata-update.json`
  （`{fpk_version, strata_version, tag, filename, url, sha256, changelog, published_at}`）；
  网关默认读 `releases/latest/download/fn-strata-update.json`（6h 缓存）；
  v7 起更新源可在面板里改（存 `update-source.json`，默认 github.com），env 为
  `STRATA_FNOS_UPDATE_FEED`；`changelog` 与 manifest 的 `changelog=`
  同源（构建时 `--changelog` 注入，压成一行）。
- **更新链**：检查（feed 比对 fpk 版本）→ 下载（流式 + SHA-256 + `.part` 改名 +
  状态文件）→ 安装（`sudo -n appcenter-cli install-fpk`，detached；sha256 不符拒装）
  → fnOS 升级回调接管。feed 不可达时面板显示 feedError，不阻断其他功能。
- **存储迁移**：`cmd/main` 存储根取 `STRATA_STORAGE_DIR`（默认数据共享卷），导出
  `STRATA_STORAGE_ROOT` + XDG_DATA_HOME / `STRATA_WORKSPACE` / `STRATA_MODELS_DIR`；
  迁移移动 `strata-data` / `workspace` / `models` 三个子目录（同卷 rename、跨卷
  复制 + 校验 + 删源，状态文件记进度可重试）。
- **SDK 与 manifest**：构建时 `npm pack @trimjs/web-app@0.7.0` 内置
  `dist/index.cjs` 为 `app/shim/vendor/trim-sdk.js`（失败仅警告不阻断）；
  `manifest` 加 `micro_app=true` 与 `changelog=`（build.py `--changelog` 注入）。

## 13. v7（0.2.40-1）：feed 404 修复、更新源镜像、入口并入「更多」菜单

- **feed 404 的根因**：0.2.36–0.2.40 的 Actions run 全部基于 v6 之前的 `ec286b8`，
  workflow 还没有上传 `fn-strata-update.json` 的步骤；而且旧逻辑「该 tag 的 release
  已存在 → 整体 skip」永远不会补 feed。已上线的最新 release 只有 `.fpk` 与
  `MANIFEST.txt` → `releases/latest/download/fn-strata-update.json` 404（网络正常）。
- **修复**：pins `rev_for=0.2.40, rev=1` → 重新打包发布 `0.2.40-1`（同一 Strata
  0.2.40 的修订版）。workflow 的「已发布」检查改为：release 存在**且** assets 里有
  `fn-strata-update.json` 才 skip，否则重建（缺 feed 自愈）。已装的 0.2.35-9 旧
  widget 读同一个 feed URL，新 release 出现后即可发现并升级到 0.2.40-1。
- **更新源**：`GET /__fnos/update` 新增 `defaultFeedUrl` 与
  `source:{value, kind:'default'|'custom'|'env', feedUrl}`，`feedUrl` 动态；
  `POST /__fnos/update/source {source}` 写 `$TRIM_PKGETC/update-source.json`
  （base 或以 `.json` 结尾的完整 feed URL，空=恢复默认）；缓存绑定 feedUrl。
  环境变量改名 `STRATA_FNOS_UPDATE_FEED`，避免与上游 Control 的 `STRATA_UPDATE_FEED`
  撞名（`control-runtime.mjs` 把它传给 `strata update --feed`）。
  feed 的 GitHub 下载地址在 base 模式下按镜像前缀改写。
- **入口**：删掉右下角 `fn` 悬浮球；widget 用 MutationObserver 在官方「更多」
  FloatingMenu 里注入「检查应用更新…」「存储位置…」两项（`data-fnos-menu-item`），
  点击后打开居中对话框；存储面板的 SDK 目录选择器不变。
- **屏蔽原更新**：网关拦截 `GET /api/updates/check` 返回 `current`（`fnos:true`）；
  widget 隐藏「设置 → 关于 → 更新」整块与 `.nav-update-btn`，清旧检查缓存。
  （v9 已还原这些屏蔽，见 §15。）
- **未做**：「feed 404 时改从 GitHub API 拼一个 feed」的兜底——会把未含 v7 的旧 fpk
  当更新推给用户；feed 与 fpk 必须同一次构建产出。

## 14. v8（0.2.40-2）：修「保存并重启」失败；只检查 + 下载安装包；下载目录；Releases 按钮

- **「重启失败：没有要写入的目录」根因**：`POST /__fnos/storage` 在进入 `restart`
  分支前先要求有目录键（`if (!Object.keys(keys).length) return 400 ...`）；而「保存并
  重启」只发 `{restart:true}`（目录已在选完时逐个 `saveDir` 写入），于是必中 400。
  迁移后的「重启使新目录生效」同理。修复：只有 `!hasKeys && !body.restart` 才 400；
  `envWrite` / host 模型目录同步只在有 keys 时做；restart-only 返回
  `restart:'started'` 或 `'none'`。
- **面板只保留：检查更新、下载安装包、前往 Releases**。删掉「安装更新」按钮（旧
  `POST /__fnos/update/install` 与 sudoers install-fpk 权限保留作 legacy 过渡，新面板
  不调用）。下载完成显示 `已下载安装包：… / 保存位置：…` 与手动安装指引。
- **下载目录**：`$TRIM_PKGETC/update-download.json {"dir":"..."}`；新路由
  `POST /__fnos/update/download-dir`；`GET /__fnos/storage` / `update` 返回
  `downloadDir`；未设置时 `POST /__fnos/update/download` →
  `409 {code:'no_download_dir'}`。面板首次点「下载安装包」先弹目录选择器 → 保存 →
  立即下载；之后沿用。「存储位置」里有「下载目录…」按钮可改。`startDownload` 用
  `path.basename(filename)` 落到该目录（旧 `$TRIM_PKGTMP/updates` 不再使用），
  state 增 `dir`。
- **Releases 按钮**：`GET /__fnos/update` 增 `releasesUrl`；面板「前往 Releases」新开
  窗口打开。
- **兼容**：0.2.40-1 旧面板的「检查更新 → 下载更新 → 安装更新」仍可用（legacy install
  路由未删），升级到 0.2.40-2 后才是新界面。
- **smoke**：`POST storage {restart:true}` 200、downloadDir 默认空 / 下载 409
  `no_download_dir` / 设置与清空 / 相对路径 400 / `releasesUrl` / legacy install 可达。

## 15. v9（0.2.40-3）：还原「设置 → 关于 → 更新」官方更新面板

- **撤掉 v7 的屏蔽**：
  - `widget.js` 删除 `hideLegacyUpdates()`（给含 `.settings-versions` 的
    `section.settings-section`、`.nav-update-btn`、设置搜索的自动检查 field 加
    `fnos-legacy-hidden` class 的逻辑）、`.fnos-legacy-hidden` CSS、两处调用，
    以及启动时清 `localStorage['strata.update-check.v1']` 的那行；
    只保留 MutationObserver 注入「更多」菜单两项。
  - `gateway.mjs` 删除 `GET /api/updates/check` 的拦截块（不再返回伪造的
    `current`/`fnos:true`）→ 该请求按普通前缀剥离路径转发 host，host 调 Control 的
    官方更新检查（`checkComponentUpdates` → `control.updateCheck`）。
- **结果**：设置 → 关于 → 更新 的 Strata/Engine 版本行、「检查更新」按钮、
  「自动检查更新」开关、Installed engines/Diagnostics 重新显示；侧栏更新按钮也回来。
  我们自己的「更多」菜单更新面板（检查 / 下载安装包 / 下载目录 / Releases 按钮）
  与 `__fnos/*` 路由不变，两套并存。
- **smoke**：删掉 masked `/api/updates/check` 断言；widget 断言新增
  `fnos-legacy-hidden` 不存在（防还原不全）。
- **发布**：pins rev 3 → `0.2.40-3`。

## 16. v10（0.2.41-1）：飞牛文件选择器接入（NAS 文件夹）

所有需要「选文件夹」的入口统一接到飞牛 `@trimjs/web-app` SDK 的目录选择器；
桥不可用时（直连 `:8791`、局域网页面、SDK 加载失败）自动回退官方输入路径
对话框/原生文件夹选择，功能不降级。

### 16.1 桥：`app/shim/pick.js`

- 网关向页面注入 `<script src="{prefix}/__fnos/pick.js">`；该脚本按需加载
  `{prefix}/sdk.js`（网关包装的官方 TrimApp SDK，vendor 缺失时 404 → 桥失效 →
  回退），暴露全局：
  `window.__FNOS_PICK_DIR__(opts) -> Promise<string|null>`，
  `opts = { title?, directory? = true, accept? }`。
- 目录模式调 `sdk.pickUserFile({ directory: true, title })`；**不传 `sidebarGroup`**
  —— @trimjs/web-app 0.7.0 的 web 实现只允许省略或恰好 `['myFiles']`，传多个
  直接返回 `code=1`（0.2.41-1 传了 3 个 group，结果所有选择器都被当成"取消"，
  0.2.41-2 修正）。SDK 返回 `{code,msg,data}`：`code=0` 取 `data[0]` 的绝对 NAS
  路径（`/vol1/...`）；`code=-1`（Cancelled）或空结果 → `null`；其它 code 或
  异常 → reject `unavailable`，UI 侧落到官方回退。
- 0.2.41-1 的 `postWithFolderFallback` 在 host 拒绝路径（400）后会静默重开
  选择器；0.2.41-2 改为抛出该 400 让调用方显示原因。
- host 端点全部原生接受 `{ path }` 类型路径（`/api/native/models-folder/*`、
  `/api/skills/add`、`/api/workspaces*`、`/api/local-models`、
  `/api/storage/models-directory`），SDK 返回的路径直接当作用户输入的路径提交。

### 16.2 网关新路由（`gateway.mjs`）

| 路由 | 行为 |
| --- | --- |
| `GET /__fnos/pick.js` | 桥脚本本体（no-store） |
| `GET /__fnos/ls?dir=` | 目录列表：`opendir` + `lstat`（不追符号链接），相对路径 400，不存在/非目录 404，上限 1000 条 + `truncated`；返回 `{dir, parent, entries:[{name, path, isDir, bytes}], truncated}` |
| `GET /__fnos/read?file=` | 单文件原始字节（octet-stream，no-store），>8MB 413，相对路径 400，不存在/非普通文件 404 |

### 16.3 构建期 UI 补丁（0.2.45 起 18 处，挂在共享入口上）

官方 git 源码不动；`tools/fpk-build/ui_patches.py` 在 `vite build` 前把补丁施加到
克隆树。0.2.45 重构了官方目录流程，旧版逐按钮大段替换已不可靠；现在统一挂在
选择目录的共享函数上，模型导入的两个页面也由同一个 hook 覆盖：

1. **`lib/folder-pick.ts`**（3 处）：补上 `tr` import；把
   `postWithFolderFallback(url, signal?, title?)` 开头改为有桥先试 SDK 选目录，
   选中后用同一个 `signal` `api.post(url, { path })`，取消直接返回取消；无桥或
   SDK reject 才落回官方宿主选择器/路径输入流程。文件尾部新增
   `__FNOS_PICK_DIR__` 声明、`hasFnosPicker`、`fnosPick`、`fnosChooseFolder`
   （`null`=取消，`undefined`=无桥/失败）。聊天文件夹、工作区、技能预览因此自动接入，
   不再单独补丁 `chat-folder.ts`、`store.ts`、`ChatDownloadReview.tsx`。
2. **`screens/Skills.tsx`**（2 处）：本机门槛改为
   `hasFnosPicker() || pageIsOnThisComputer(...)`，NAS 网关页面可显示导入按钮；
   `previewFolder` 仍由统一目录桥选择。
3. **`components/ModelImportCheck.tsx`**（4 处）：共享 `useModelImport` 新增
   `choose()`：选中才 `check(path)`，取消不扫描；SDK 失败或无桥调用原 `check('')`。
   返回并绑定共享选择器按钮，覆盖 `UseModelFiles` 与 `CustomLocalModel`，不再分别改这两个组件。
4. **`components/ModelsFolderDialog.tsx`**（2 处）：`pick('')` 先调用
   `fnosChooseFolder`；取消结束，选中路径直接进入官方目录规划，失败回落原流程。
5. **`components/SettingsStorage.tsx`**（2 处）：保留的目录编辑表单旁增加仅桥可用时
   显示的「浏览 NAS」按钮，只填路径，保存仍走原逻辑。
6. **`components/LocalModelImport.tsx`**（2 处）：本机文件浏览旁增加同款按钮，
   选中后填路径并打开该目录；手工路径和文件浏览保留。新版已无 `GuidedSetup`，不再打该补丁。
7. **`components/ComposerControls.tsx`**（3 处）：聊天「添加文件夹」→ SDK 选目录 →
   `GET /__fnos/ls` 列目录 → 文本扩展名且单文件/累计 ≤256KB 的文件逐个
   `GET /__fnos/read` 读成 `File`（上限 64 个）→ `addFilesLatest.current(files)`；
   空目录提示、SDK 失败回退原生 `webkitdirectory`。扩展名表放在注入函数内，因为新版
   官方 `textTypes` 不再由该组件定义。
8. **i18n**：`ui-en/ui-zh.json` 按内容追加 3 条（Browse NAS / Choose a folder on
   the NAS / No text files found in that folder.），使用下一个空闲 `uiNN`，中英同 id。

**避免半补丁和坏包**：每次 `build-ui` 先将缓存源码 `git reset --hard` 到钉定
tag，再一次性检查全部目标文件与唯一锚点；有任何漂移就列出全部问题并且一个文件也
不写。补丁后先运行官方 `npm run typecheck`，再 Vite 构建。补丁不再用“替换文本已存在”
判断幂等，因为上游可能自己写出了相同代码。

### 16.4 回退语义

| 场景 | 行为 |
| --- | --- |
| fnOS 网关页面 + SDK 可用 | 上述入口走飞牛目录选择器；选中路径作为 `{ path }` 交给现有接口 |
| 直连 `:8791` / 局域网 / vendor 缺失 | `__FNOS_PICK_DIR__` 不存在或 reject → 官方宿主选择器及其路径输入回退；聊天回退原生 `webkitdirectory` |
| 用户取消选择器 | `null` → 表单保持原值，不提交 |
| host 拒绝选中的路径 | 与官方输入路径的拒绝一致：调用方显示原因，不静默重开第二个选择器 |

### 16.5 smoke 新增断言

`GET /__fnos/pick.js` 200 且含 `__FNOS_PICK_DIR__`/`pickUserFile`；注入页面含
pick.js 标签；`ls`/`read` 往返（建 `hello.txt` → 列出 → 读回原文）；相对路径 400、
不存在 404。

### 16.6 版本

Strata 0.2.40 → **0.2.41**（上游 2026-12-23 发布）；pins `rev_for = "0.2.41"`,
`rev = "1"` → fpk **0.2.41-1**。

## 17. v11（0.2.41-2）：修好飞牛选择器 + 补上「更改文件夹 / 选择文件夹」

用户实测 0.2.41-1 两处按钮仍走 host 的系统对话框（报「没有找到文件夹选择器」）。
复核还发现 0.2.41-1 的桥本身就有阻断级 bug，所以当时**所有** fnOS 选夹入口
其实都没成功。

- **根因 1（阻断级）**：`pick.js`、`widget.js` 给 `sdk.pickUserFile` 传
  `sidebarGroup: ['myFiles','storage','external']`。vendored `@trimjs/web-app@0.7.0`
  的 web `pickUserFile` 只接受省略或恰好 `['myFiles']`，否则同步抛
  「Extension authorization picker currently supports single selection in myFiles only」，
  并被包成 `{code:1,msg,data:[]}` **resolve** 回来。`pick.js` 只看 `resp.data[0]`
  → 当成用户取消（静默无反应）；`widget.js` 的 `chooseDir` 同样得到空数据
  →「已取消」。
- **根因 2**：`pick.js` 不检查 `resp.code`，SDK 业务失败都当取消、不回退手输。
  `widget.js` 也一样。
- **根因 3**：两处官方按钮没打补丁 —— 设置→储存→模型文件夹的「更改文件夹」在
  `ModelsFolderDialog.tsx` 的 `ModelsFolderCard`（旧补丁只改 `SettingsStorage`
  的旧版表单，fnOS 上 `hasNativeFolderCard` 为真、旧表单不渲染）；
  模型→使用本地模型文件→使用我已有的模型文件 的「选择文件夹」在
  `UseModelFiles.tsx`（同型 `NativeLocalModel.tsx` 的 `CustomLocalModel` 也是）。
- **根因 4**：`postWithFolderFallback` 选完路径后收到 400 会静默重开选择器；
  picker 标题是 API URL（`/api/skills/add — fn-strata`）；`pickWorkspace` 失败
  会成 unhandled rejection。

### 修法

- `pick.js`：目录请求改为 `{ directory: true }`（**去 `sidebarGroup`**）；解析
  `{code,msg,data}`：`code=0`→`data[0]`，`code=-1`/cancel→`null`，其它→reject
  `unavailable`（上层回退官方流程）。`widget.js::chooseDir` 同样去 sidebarGroup
  并按 code 分类：取消→`onCancel()`，其它错误→`manual()` 手输。
- `build.py` 补丁 13 → 27：
  - `postWithFolderFallback(url, title?)`：只试一次 fnosPick；成功→
    `api.post(url,{path})`，取消→`{cancelled:true}`，SDK 失败→落回官方流程；
    host 400 直接抛给调用方显示原因（不再循环）。新增 `tr` import 与
    `fnosChooseFolder(title?)`（`null`=取消、`undefined`=无桥/失败）。
  - `ModelsFolderDialog.tsx`：`pick('')` 先 `fnosChooseFolder(tr('Change folder'))`
    再走原 `pick(path)`；所有「更改文件夹 / Choose another folder / 重选」都经过它。
  - `UseModelFiles.tsx`、`NativeLocalModel.tsx`：新增 `chooseFolder()`（`pending`
    包住 SDK 等待，防连点），原「Choose folder」按钮改为调用它 → `check(dir)`。
  - `lib/chat-folder.ts`、`lib/store.ts` 的 `postWithFolderFallback` 调用传可读
    标题（`tr('Add skill')` / `tr('Choose the folder this chat works in')` /
    `tr('Add a workspace folder')`）；`pickWorkspace` 失败 toast。
  - `ComposerControls.tsx` 的 fnOS 预读按累计字节 ≤256KB 提前跳过（与 `addFiles`
    的总量上限一致）。
- **验证**：干净源码重打后 `fnOS UI patches: 27/27 applied`，再跑一次 `0/27`
  （幂等）；`tsc --noEmit` exit 0；smoke 全过；一次性 Playwright 脚本
  （`build/tmp/ui-test-v10.mjs`，mock `window.TrimApp.pickUserFile` 复刻 0.7.0 的
  sidebarGroup 校验与 `{code,msg,data}` 返回）验证：设置→储存「更改文件夹」与
  `#/models/local`「选择文件夹」都调用 SDK 且 `POST .../plan` / `.../files/scan`
  的 body.path 是所选目录；取消不发请求；code=1 回退官方流程。
- **版本**：pins `rev = "2"`（`rev_for = "0.2.41"`）→ fpk **0.2.41-2**。
