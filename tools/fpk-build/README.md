# fpk 构建管线

把 Strata 官方源码与构件打包为飞牛 fnOS 原生 `.fpk` 应用（源码模式 v2）。
宿主与 UI 都从上游源码构建；基准测试分享卡片所需的 `strata-cards` 只从官方
AppImage 中取用。完整载荷构建需在 Linux x86_64 上执行（现有发布工作流满足）；
模板 / stub 构建仍可在其他平台运行。仅依赖 Python 3.11+ 标准库（`tomllib`
需要 3.11+）；UI 构建另需 Node ≥24.12 与 git。

## 用法

```bash
# 最新正式版（默认跟踪 latest）
python tools/fpk-build/build.py

# 指定 Strata 版本（fpk 版本默认 = Strata 版本，如 0.2.36）
python tools/fpk-build/build.py --version 0.2.35
# 同一 Strata 版本重新打包才用修订号（如 0.2.35-2）
python tools/fpk-build/build.py --version 0.2.35 --rev 2

# 只跑部分阶段
python tools/fpk-build/build.py --stage fetch --stage verify

# 本地冒烟测试：起 App Host + 网关 shim 并探测（需真实载荷）
python tools/fpk-build/build.py --smoke

# 注入 manifest changelog（压成一行；workflow 自动生成一行传它）
python tools/fpk-build/build.py --changelog build/changelog.txt

# 本地证书签名（仅 Linux/POSIX）：用 fnpack cert import 导入的默认证书
python tools/fpk-build/build.py --version 0.2.45 --sign

# 或显式指定另一组成对文件（不能与 --sign 同时使用）
python tools/fpk-build/build.py --version 0.2.45 \
  --cert /secure/developer.crt --key /secure/developer.key

# 模板与打包环节的冒烟测试（假载荷，跳过 UI 构建）
python tools/fpk-build/build.py --stub-payload

# 校验链自检（RFC 8032 向量）
python tools/fpk-build/verify_release.py --selftest
```

产物：`build/fn-strata-<版本>.fpk`（同版本重建才带 `-<rev>`）；溯源清单：`build/MANIFEST.txt` 与
包内 `app/fn-strata/PAYLOAD-VERSION`。

## 阶段

| 阶段 | 内容 | 平台要求 |
| --- | --- | --- |
| fetch | git 稀疏克隆 Strata 源码（tag 钉定，含 host、cards、desktop scripts）；下载 Control tar.gz、nodejs.org Node、官方 AppImage、SHA256SUMS、feed、feed 签名、官方 Ed25519 公钥 | 任意（有网络 + git） |
| verify | feed Ed25519 验签；Control SHA-256（与 SHA256SUMS 交叉核对）；Node SHA-256（与 fetch-node.sh 记录值比对）；AppImage SHA-256 vs SHA256SUMS | 任意 |
| build-ui | `npm ci`（lock 未变时跳过）→ 恢复缓存的官方源码 → 校验全部 fnOS 源码补丁锚点后应用（含 HTTP UUID 兼容、回环 API 地址、监控弹窗，以及基准阶段的空闲等待、有限重试和再次运行隔离）→ `npm run typecheck` → `vite build --base=./`；把硬编码根绝对资源（`/icons/*`、`/brand/*`、`/examples/*`、`/strata-done-sound.wav`）改写为 `./…` 并断言无残留 | Node ≥24.12 |
| assemble | 官方 server 源码 + 重建 dist + Node 二进制 + Control + AppImage 中提取的 `cards/strata-cards` + 模板 → `build/fpk-root/`；用官方 `icon.png` 生成 `ICON.PNG`(64)/`ICON_256.PNG`(256)/`ui/images/icon_64|256.png`；`npm pack @trimjs/web-app` 内置目录选择 SDK 为 `app/shim/vendor/trim-sdk.js`（失败仅警告）；用上游样例实际渲染一次卡片并校验 PNG；`--changelog` 注入 manifest `changelog=`；写版本与溯源 | 真实载荷需 Linux x86_64（图标需 Pillow；SDK 需 npm） |
| pack | 默认调用 `fnpack build --nosign`（缺失时自动下载官方 fnpack）；显式传 `--cert/--key` 时只在 POSIX 上准备权限并让 fnpack 直接签名 | 未签名任意；签名 Linux/POSIX |
| smoke | 本机起 host + shim（TCP 模式）探测 UI/API/代理/注入 | 任意 |

## 构件来源与校验

| 构件 | 来源 | 校验 |
| --- | --- | --- |
| App Host 服务端 | Strata 源码 `app/host/server` + 构建期 fnOS 补丁 | git tag 钉定；补丁锚点先校验后写入 |
| Web UI | Strata 源码 `app/host` + 构建期 fnOS 补丁（`vite build --base=./`） | 类型检查、补丁锚点校验、dist 相对路径断言 |
| Node 运行时 | nodejs.org 官方 linux-x64 构建 | SHA-256 vs Strata 官方 `fetch-node.sh` 记录值 |
| Control | 官方 release `strata-control-*-linux-x86_64.tar.gz` | SHA-256 vs feed + SHA256SUMS.txt |
| 基准测试卡片渲染器 | 官方 release AppImage 内的 `strata-cards` 及其许可文件 | AppImage SHA-256 vs SHA256SUMS.txt；样例渲染并校验 2400×1260 PNG；哈希记录到 `PAYLOAD-VERSION` |
| feed | 官方 release | Ed25519 验签（公钥取自对应 tag 的 `update_keys.json`，与运行时 `strata update` 同一信任链） |
| 官方应用图标 | Strata 源码 `app/desktop/src-tauri/icons/icon.png`（tag v0.2.35，512 RGBA） | 记录 sha256 到 `PAYLOAD-VERSION`；Pillow LANCZOS 生成 64/256 |

任何一步失败即中止，不产出包。

基准测试的四阶段补丁同时等待上一阶段连接关闭和引擎连续空闲，再启动下一阶段；只对忙、MTP 槽位冲突、临时服务或连接错误做有限重试，其他错误会带阶段名和原始原因结束任务，不会保存缺项结果。界面开始新运行时使用全新的任务 ID，不会把旧任务的完成或失败套到本次运行上。

**重要——fnpack 的 manifest checksum**：fnpack 打包时会在 manifest 中写入
`checksum = md5(app.tgz)`，fnOS 安装时校验该值。Windows 版 fnpack 把所有文件
写成 0666（无可执行位），管线在打包后重写 tar 权限（node、卡片渲染器、control
可执行文件、cmd 脚本 → 0755）并**同步重算 manifest 中的 checksum**，最后做完整性自检
（条目、size、可执行位、checksum 一致性）——缺任何一步都会导致安装报
“不是有效的 fpk 安装包”或运行时无法启动。

**签名包不能再走上述修正**：`--sign` 会让 fnpack 使用先前通过
`fnpack cert import -key … -crt …` 导入的默认证书，调用时不再传 `--nosign`；
不传 `--sign` 时仍走下面的未签名路径。飞牛签名覆盖包内文件哈希，打包后改 tar 或 manifest
会使签名失效。因此签名模式先在 Linux 暂存目录设好权限（生命周期脚本、Node、
Control 可执行文件为 0755），再由 fnpack 写入 `META-INF` 并签名；之后只读取检查
manifest、文件 SHA-256 和权限，不写回包。产物为
`build/fn-strata-<版本>-signed.fpk`，不覆盖已有的未签名产物。Windows 版 fnpack
无法保留 POSIX 权限，所以 Windows 上会在下载前拒绝签名参数，未签名路径不变。
`--sign` 使用 fnpack 自己保存的导入材料；显式 `--cert/--key` 只从仓库外路径读取。
材料不入库、不进 payload、不上传 CI；私钥不会写进产物或日志，公开证书仅由 fnpack
按签名格式放进 `META-INF/developer.crt`。云端自动构建始终未签名，不传 `--sign`。

**v3 (0.2.35-5) 要点**：`appname` 改为 `fn-strata`（payload 目录 `app/fn-strata`、prefix `/app/fn-strata`、
产物 `fn-strata-<ver>.fpk`）；`cmd/main` 的 `STRATA_APP_VERSION` 取 `PAYLOAD-VERSION` 的所 `strata_version`
（不能用 fpk 修订号 `0.2.35-N`：Control 的 `app_version_key` 会当预发布 < 正式版 0.2.35 → 恒提示有更新，而 fpk 无 Tauri shell
更新桥 → 点了没反应）；默认 `STRATA_MODELS_DIR=${data_share}/models`；模型目录在应用内「设置 → 存储 →
 模型文件夹」修改（v4 已移除 v3 的 fnOS `wizard/config` 字段与「飞牛应用设置」按钮 / @trimjs/web-app SDK；v6 重新引入该 SDK 作为应用内面板的目录选择器，v7 起入口在「更多 → 存储位置…」）。
详见 `docs/fnos-integration.md` §9。

**v5 (0.2.35-7) 要点**：`PAYLOAD-VERSION` / `manifest` / `MANIFEST.txt` 改用 `_write_lf`
按字节写 LF（Windows 的 `write_text` 会变 CRLF）；`_verify_fpk` 与 smoke 都断言
`PAYLOAD-VERSION` 无 `\r`；`cmd/main` 解析 `strata_version` 时 `tr -d '\r'` 并校验
`x.y.z`。曾因 `STRATA_APP_VERSION="0.2.35\r"` 让 Control 的 `app_version_key()` 抛
FeedError → `update --check` 恒 exit 5 → 引擎下载列表读不出、检查更新失败。

**v6 (0.2.35-9) 要点**：应用内面板（网关 `__fnos` 路由：更新检查/下载（v8 起只保留检查 + 下载安装包）/
存储根目录自选与迁移、目录选择 SDK `@trimjs/web-app@0.7.0` 内置为
`app/shim/vendor/trim-sdk.js`，失败仅警告）；`cmd/main` 存储根取 `STRATA_STORAGE_DIR`
（默认数据共享卷），导出 `STRATA_STORAGE_ROOT`/XDG_DATA_HOME/`STRATA_WORKSPACE`/
`STRATA_MODELS_DIR`；`install_callback`/`upgrade_callback` 写 sudoers
（`/etc/sudoers.d/90-fn-strata-appcenter`）+ `$TRIM_PKGETC/update.conf`；manifest
`micro_app=true` + `changelog=`（`--changelog` 注入）；workflow 随 Release 追加上传
应用内更新 feed `fn-strata-update.json`。详见 `docs/fnos-integration.md` §7.5/§12。

**v7 (0.2.40-1) 要点**：修复更新 feed 404——0.2.36–0.2.40 的 release 都缺
`fn-strata-update.json`（workflow 的 feed 步骤只在 v6 之后才有，而旧「release 已存在就
skip」永远不会补）；pins 改 `rev_for=0.2.40, rev=1` 重新发布 0.2.40-1，workflow 的 skip
现在要求 assets 里有 feed，缺失会重建自愈。隐藏原应用更新 UI：网关对
`GET /api/updates/check` 直接应答 current（`fnos:true`），widget 隐藏「设置 → 关于 →
更新」区块与 `.nav-update-btn` 并清旧缓存（该屏蔽已在 v9 还原）。删掉右下角 fn 悬浮球 → MutationObserver 在
官方「更多」菜单（FloatingMenu）里注入「检查应用更新…」「存储位置…」两项，打开居中
对话框。更新源可改：默认 `https://github.com`，`POST /__fnos/update/source` 写
`$TRIM_PKGETC/update-source.json`（base 或完整 feed URL）；env 改名
`STRATA_FNOS_UPDATE_FEED`（避免与上游 Control 的 `STRATA_UPDATE_FEED` 撞名），base
模式下 feed 下载地址按镜像改写。smoke 新增：屏蔽 check、source roundtrip、widget 菜单
标记，并隔离 `TRIM_PKGETC/VAR/TMP`。详见 `docs/fnos-integration.md` §13。

**v8 (0.2.40-2) 要点**：修 `POST /__fnos/storage` 只带 `{restart:true}` 时被 400
「没有要写入的目录」挡掉（先于 restart 分支的 keys 检查）→ 只有 `!hasKeys && !body.restart`
才 400。更新面板只保留 检查更新 / 下载安装包 / 前往 Releases：移除「安装更新」按钮
（`POST /__fnos/update/install` 与 sudoers `install-fpk` 留作 0.2.40-1 旧面板升级
legacy）。下载目录 `$TRIM_PKGETC/update-download.json` + `POST /__fnos/update/download-dir`
+ `GET storage`/`update` 的 `downloadDir`；未设置时下载回 `409 code=no_download_dir`；
首次「下载安装包」弹目录选择器（SDK/prompt）→ 保存 → 立即下载；`startDownload` 落该
目录（`path.basename`），state 增 `dir`；`GET update` 增 `releasesUrl`（base 型镜像 →
`<base>/pluto097/fn-strata/releases`）供「前往 Releases」按钮；`checkDir` 改
`path.isAbsolute`。smoke 增 restart-only 200、downloadDir、releasesUrl、legacy install。详见 `docs/fnos-integration.md` §14。

**v9 (0.2.40-3) 要点**：还原「设置 → 关于 → 更新」官方更新面板——widget 删除
`hideLegacyUpdates()` / `.fnos-legacy-hidden` CSS / 两处调用 / 清 update-check 缓存；
gateway 删除 `/api/updates/check` 拦截块（恢复前缀透明转发 host → Control 官方检查）；
smoke 删除 masked 断言、加 `fnos-legacy-hidden` 不存在断言。我们自己的「更多」菜单
更新面板与 `__fnos` 路由不变。详见 `docs/fnos-integration.md` §15。

## 历史说明

v1 采用“官方 AppImage 解包”路线（需 Linux/WSL 解 squashfs）。v2 改为源码
模式后该路线移除（`extract_appimage.sh` 已删除，历史见 git）。目前宿主与 UI
仍由源码构建；只对上游未单独发布、仅随桌面版分发的 `strata-cards` 局部解包
官方 AppImage，因此真实载荷装配需要 Linux x86_64。

## 版本钉定

`pins.toml` 的 `[strata] version` 留空 = 跟踪最新；填写后固定版本。
`[fpk] rev` 为同一 Strata 版本的 fpk 修订号（模板/脚本变更时 +1），只对 `rev_for` 指定的 Strata 版本生效（默认 0 → 纯版本号）。
