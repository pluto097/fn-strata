# fnOS 集成说明

本文记录 Strata for fnOS 的集成决策、设备端布局、权限处理与真机验收清单。
规范依据：飞牛开发者文档 <https://developer.fnnas.com/llms-full.txt>（2026-12 快照）。

## 1. 总体方案

| 决策 | 选择 | 原因 |
| --- | --- | --- |
| 运行形态 | 原生 fpk（非 Docker） | 用户要求；原生生命周期可控、无容器层 |
| UI | Strata App Host 无头模式（`node server/index.mjs --dist dist`） | 官方支持的无壳运行方式；官方 UI 原样 |
| 访问方式 | 端口服务（`service_port=8791`，`checkport=true`） | 官方 UI 以根路径构建（`/assets/*`、`/api/*` 根绝对路径），统一网关前缀下资源会 404；端口直开与官方假设一致（网关方案见 §7） |
| 运行用户 | 专用包用户 `strata`（`run-as: package`） | fnOS FAQ 明确禁止 root 常驻；GPU 用附加组 |
| GPU 授权 | `join-groups: ["video", "render"]` | fnOS FAQ 推荐方式（设备文件权限 + 附加组） |
| 引擎/模型 | 不随 fpk 分发，首启在官方 UI 内下载 | fpk 体积、多显卡适配、官方更新链（feed 签名校验） |
| 构件来源 | 官方 AppImage 解包（host/node/control/harness） | 官方构件零修改 |

## 2. 安装后的目录布局

fnOS 框架目录（`/var/apps/strata/`）与数据卷映射：

| 路径 | 环境变量 | 内容 |
| --- | --- | --- |
| 框架目录 | — | `manifest`、`cmd/`、`config/`（privilege/resource）、`ICON*.PNG`、`wizard/` |
| `target` → @appcenter 卷 | `TRIM_APPDEST` | **`app.tgz` 内容直接解包在此根**：`strata/{host,node,control,harness}`、`config/strata.env.example`、`ui/` |
| `etc` → @appconf 卷 | `TRIM_PKGETC` | `strata.env`（用户可改）、`install-meta.conf` |
| `var` → @appdata 卷 | `TRIM_PKGVAR` | `host.log`、`host.pid`、`state/`（XDG_STATE_HOME） |
| `home` → @apphome 卷 | `TRIM_PKGHOME` | 进程的 `HOME`：`.strata` 等（聊天记录、设置） |
| `tmp` | `TRIM_PKGTMP` | `cache/`（XDG_CACHE_HOME） |
| 数据共享卷 | `TRIM_DATA_SHARE_PATHS` | `strata-data/`（XDG_DATA_HOME → 引擎组件）、`workspace/`（STRATA_WORKSPACE）、模型目录（UI 内设置指向此处） |

> ⚠️ 注意：fpk 里 `app/` 目录的内容（`app.tgz`）安装后解到 **target 根**，不是
> `target/app/`。`cmd/main` 等脚本中的载荷路径均为 `${TRIM_APPDEST}/strata/...`。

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
usermod -aG video strata
# 方案 B：udev 规则固定属组（持久，推荐）
echo 'KERNEL=="nvidia[0-9]*",GROUP="video",MODE="0660"' > /etc/udev/rules.d/99-strata-gpu.rules
echo 'KERNEL=="renderD*",GROUP="render",MODE="0660"' >> /etc/udev/rules.d/99-strata-gpu.rules
udevadm control --reload && udevadm trigger
```

修复后在应用中心重启 Strata。

## 4. memlock（风险 R2）

Strata 引擎需要锁定内存（官方 Docker 使用 `--ulimit memlock=-1:-1`）。
`install_callback` 在满足条件时（root 运行且当前 hard limit 非 unlimited）自动写入
`/etc/security/limits.d/90-strata.conf`。

注意：limits.d 是否作用于 fnOS 的应用启动路径取决于其进程派生方式（PAM 登录会话
通常生效，守护进程派生可能不生效）。若引擎报内存/锁页相关错误，用
`runuser -u strata -- bash -lc 'ulimit -l'` 检查；必要时联系 fnOS 或改用
`prlimit` 包装启动（当前 `cmd/main` 未使用，保持官方命令原样）。

## 5. 安全姿态

- `/api`（主机控制面）：同源 Origin 校验 + 每次启动随机 `x-strata-token`
  （host 注入页面 `<meta name="strata-token">`），跨站请求被拒绝（上游
  request-guard 机制，原样保留）。
- `/v1`（OpenAI 兼容 API）：CORS 全开；对外提供时应在 UI 设置 API Key。
- 8791 端口面向局域网：**不要端口映射到公网**；远程访问用 fnOS 防火墙限制来源
  或 Tailscale 等组网。
- 未接入 fnOS 开放 API（`api-scope`/`TRIM_API_TOKEN`）：v1 不需要文件授权接口，
  模型目录由用户在 UI 内指向数据共享卷。

## 6. 真机验收清单

在 x86_64 + NVIDIA 的 fnOS 测试机上：

1. `appcenter-cli install-fpk build/strata-<ver>-<rev>.fpk` 安装成功，桌面出现 Strata 图标。
2. 打开入口 → 官方 UI 加载；硬件检测列出 NVIDIA 卡；引擎建议与驱动匹配
   （cuda13 需驱动 ≥580.65，否则落 cuda12）。
3. UI 下载引擎（校验通过）→ 设置模型目录到数据共享卷 → 下载模型包。
4. 聊天流式输出正常；图片上传可用（VISION 开启时）。
5. 另一台机器：`curl http://<NAS>:8791/v1/models`（带 UI 配置的 Key）+ 一次
   chat completion；Claude Code/Codex 等工具可连接。
6. 应用中心停止 → `nvidia-smi` 显存释放（最多等 120s 优雅卸载）；启动恢复。
7. NAS 重启 → 应用自启；模型可直接加载。
8. 升级安装新版本 fpk → 聊天记录、模型、引擎仍在，服务正常。
9. 卸载：选“删除”后数据卷无残留、无进程；选“保留”后文件仍在。
10. `ps -u strata` 确认非 root；`id strata` 含 video/render；
    `$TRIM_PKGVAR/install.log` 无权限警告。

## 7. 阶段二（可选）：统一网关接入

若未来希望复用 NAS 域名与登录态（`/app/strata` 入口），需要：

1. 从源码重建官方 UI：`app/host` 的 Vite `base` 改为 `'./'`，API 调用改为
   相对/可配置基址（上游未提供该配置，属源码改动，违背“官方构件零修改”，
   故 v1 不做）。
2. 增加前缀剥离代理：监听 `${TRIM_APPDEST}/app.sock`，剥离 `/app/strata` 前缀
   后转发到 `127.0.0.1:8791`（SSE 直通）。
3. `app/ui/config` 改为 `gatewayPrefix`/`gatewaySocket` 入口；
   `manifest` 去掉 `service_port`。
4. 验证 SSE 流式事件（`/api/events`）经网关不缓冲。

## 8. 端口变更

当前固定 8791。变更方法：`fpk-template/manifest` 的 `service_port` 与
`fpk-template/app/ui/config` 的 `port` 同步修改后重新构建。
fnOS ≥1.2.1200 支持向导变量（`service_port=${wizard_port}` + `wizard/install`
表单），可作为后续增强（需同时设置 `os_min_version=1.2.1200`）。
