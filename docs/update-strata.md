# Strata 更新与快速重打包

目标：Strata 发布新版后，开发者用最短路径产出新的 fpk。

## 一条命令重打包

```bash
# 跟踪最新正式版（默认）
python tools/fpk-build/build.py
# 或钉定版本 / 修订号
python tools/fpk-build/build.py --version 0.2.40 --rev 1
# 追加本地冒烟测试（起 host + 网关 shim 并探测）
python tools/fpk-build/build.py --smoke
```

**默认就是“跟随最新”**（不需要改任何代码）：`pins.toml` 的 `[strata] version` 留空时，每次运行都会
重新读取 `https://github.com/Niko1221/Strata/releases/latest/download/latest.json`（失败时回落本地缓存），
并按 Strata 版本分区缓存 feed / 签名 / SHA256SUMS / update_keys / 图标（`build/cache/meta/v<版本>/`）——
新版本不会命中旧缓存。

**版本号规则**：新 Strata 版本默认就是**纯 Strata 版本号**（如 0.2.36 → `com.pluto097.strata-0.2.36.fpk`，无 `-8`/`-1` 后缀）。
只有同一 Strata 版本需要重新打包（模板/脚本改动）时才用修订后缀 `-<rev>`：`pins.toml` 的
`[fpk] rev` 只对 `rev_for` 指定的版本生效（现在 rev=2、rev_for=0.2.40 → 0.2.40-2）；上游发新版
（0.2.41）时自动回到 0。同版本重建：把 `rev` 加 1，或 workflow 手动填 `rev`，或命令行 `--rev N`。

管线自动完成（全平台，Windows 本机即可）：

1. **fetch**：git 稀疏克隆 Strata 源码（tag 钉定，`app/host` + 脚本）；下载
   官方 Control tar.gz、nodejs.org Node（版本与校验和解析自 Strata 官方
   `fetch-node.sh`）、feed 元数据。
2. **verify**：feed Ed25519 验签；Control SHA-256（与 SHA256SUMS.txt 交叉核对）；
   Node 归档 SHA-256（与 fetch-node.sh 记录值比对）。
3. **build-ui**：`npm ci`（lock 未变时跳过）→ 恢复缓存的官方源码并先校验全部
   fnOS 补丁锚点 → 应用补丁 → `npm run typecheck` → `vite build --base=./`，
   断言 dist 资源为相对路径；把硬编码根绝对资源路径（`/icons/*` 等）改写成 `./…`。
4. **assemble**：官方 server 源码（原样）+ 重建 dist + Node 二进制 + Control
   → `app/com.pluto097.strata/{host,node,control}`；用官方 `icon.png` 生成 64/256 图标；
   `npm pack @trimjs/web-app` 内置目录选择 SDK（失败仅警告）；`--changelog`
   注入 manifest `changelog=`；
   合并模板 → 默认 `fnpack build --nosign`；仅在 Linux 本地显式传 `--cert/--key`
   时改为最终的签名打包。

产物 `build/com.pluto097.strata-<版本>.fpk`（同版本重建才带 `-<rev>`），溯源见 `build/MANIFEST.txt` 与
`app/com.pluto097.strata/PAYLOAD-VERSION`（各构件 SHA-256、源码 commit、版本）。

## GitHub Actions 自动构建

`.github/workflows/build-fpk.yml`：
- `schedule` 每天（cron `0 0 * * *`，UTC=北京时间 08:00）检查上游 `latest.json`；
- 解析 Strata 版本与 fpk 版本：`inputs.rev` 为空 → 调 `build.effective_rev()`（默认 0 = 纯版本号；
  pins 的 rev 只对 rev_for 指定版本生效）→ fpk 版本 = `0.2.36` 或 `0.2.36-<rev>`；
  tag = `fn-strata-<fpk版本>`；本仓库已有该 tag 的 GitHub Release**且** assets 里有
  `fn-strata-update.json` → 跳过（release 存在但缺 feed 时会重建并补上，自愈）；
- 否则：Ed25519 自检 → `build.py --version <v> --rev <rev>` → smoke →
  upload-artifact → `gh release create`（附 `com.pluto097.strata-*.fpk` + `MANIFEST.txt`，`--latest`）。
- 随后 `gh release upload --clobber` 追加 `fn-strata-update.json`（应用内更新
  feed，见下节）；changelog 由 workflow 自动生成一行并 `--changelog` 传入构建。
- 手动：Actions → **Auto build fpk (Strata latest)** → Run workflow（inputs：`strata_version`、`rev`、`force`）。
- `force=true`：即使该版本 Release 已存在也重建，并 `gh release upload --clobber` 覆盖资产。
- 权限：workflow 自带 `permissions: contents: write`（用默认 GITHUB_TOKEN 发 Release）。
  公开仓库的 schedule 在 60 天无仓库活动后可能被 GitHub 自动停用（到 Actions 页面点一次启用即可）。
- 依赖：ubuntu-latest + Python 3.12 + Node 24 + `pip install pillow`（图标缩放）。

## 应用内更新 feed（终端用户）

每次 Release 除 fpk 与 MANIFEST.txt 外还上传 `fn-strata-update.json`，供应用内
侧栏「更多」→「检查应用更新…」读取：

```json
{
  "fpk_version": "0.2.40-2",
  "strata_version": "0.2.40",
  "tag": "fn-strata-0.2.40-2",
  "filename": "fn-strata-0.2.40-2.fpk",
  "url": "https://github.com/pluto097/fn-strata/releases/download/fn-strata-0.2.40-2/fn-strata-0.2.40-2.fpk",
  "sha256": "<fpk 的 sha256>",
  "changelog": "<与 manifest changelog= 同源的一行说明>",
  "published_at": "2026-12-23T00:00:00Z"
}
```

- 网关默认读 `https://github.com/pluto097/fn-strata/releases/latest/download/fn-strata-update.json`
  （6 小时缓存，面板可强制刷新）；可在更新对话框的「更新源」里改镜像站链接（base 地址
  与 GitHub 同构路径，或完整 feed URL），保存在 `$TRIM_PKGETC/update-source.json`
  （默认 github.com，可一键恢复默认）。部署级可用 `STRATA_FNOS_UPDATE_FEED` 覆盖；
  **不要用 `STRATA_UPDATE_FEED`**——上游 host 的 Control 运行时把它当官方 Control/引擎
  feed 的 `--feed`。
- 下载链（v8）：面板「检查应用更新…」→ 有新版点「下载安装包」；首次下载先选保存
  目录（之后沿用，可在「存储位置」→「下载目录…」改），流式下载 + SHA-256 校验后
  存到该目录；下载完显示完整路径，再到 fnOS 应用中心 → 手动安装 选择该文件。
  「前往 Releases」按钮可新开窗口打开本仓库 releases 页。
  旧版 0.2.40-1 面板的「安装更新」（`appcenter-cli`，`POST /__fnos/update/install`）
  保留作升级过渡（legacy，新面板不调用）；细节见
  [docs/fnos-integration.md](fnos-integration.md) §7.5/§14。
- v7 曾隐藏原应用「设置 → 关于 → 更新」区块并让网关直接应答 `/api/updates/check`；
  **v9 已还原**官方更新面板与真实检查（官方更新走 Control 的官方 feed）。本 feed
  只负责 fnOS 包（fpk）的更新。

## 哪些更新不需要重打包

| 变化 | 是否需要重打包 fpk |
| --- | --- |
| 引擎更新（cuda/hip/sycl 组件） | **否**：应用运行时经官方 feed（Ed25519 签名）在「设置 → 关于 → 更新」面板更新（v9 已还原该面板） |
| 模型更新/新模型 | 否：UI 内下载 |
| Control/Terminal 更新 | 通常否（随包 control 走）；大版本变化时重打包以带入新 control |
| Strata 新版本（App Host/UI/Node） | **是**：重打包（UI 自动源码重建） |

## 重打包后的验证（最小集）

1. 构建日志无 ERROR；`build/MANIFEST.txt` 校验链完整（feed 验签 OK、control/
   node SHA-256 OK）。
2. 可选：`--smoke` 本地冒烟（host 起服务、dist 相对路径、shim 代理 + 注入断言）。
3. 测试机升级安装：`appcenter-cli install-fpk build/com.pluto097.strata-<新>.fpk`。
4. 抽查：网关入口 UI 打开、聊天流式输出、引擎/模型可用、`/v1` 可用、停止后
   显存释放、聊天记录保留。
5. 若上游改了布局（build.py 会断言 `app/host/package.json`、`server/index.mjs`、
   `dist/index.html`、control 的 `BUNDLE.json`/`strata.py`、node 归档成员的存在；
   失败即提示），按报错调整对应定位逻辑。

## 数据兼容

- 用户数据（聊天记录、设置、模型、引擎组件）都在 `@apphome`/`@appdata`/数据
  共享卷，不在 `target`，升级天然保留。
- 当前包名是 `com.pluto097.strata`。它不会自动沿用旧 `fn-strata` 的应用目录或
  数据卷；更换包名属于新应用身份，旧数据需另行迁移。
- Strata 大版本间若需要数据迁移（如旧目录布局），由官方 Control 的迁移机制
  处理（参见上游 DOCKER.md 的旧版迁移说明），fpk 层不做额外迁移。

## 发布到 GitHub（开源）

```bash
git tag -a fpk-0.2.40-1 -m "Strata 0.2.40"
git push origin main --tags
```

可选：把 `build/com.pluto097.strata-*.fpk` 作为 GitHub Release 附件（仓库公开时他人可直接
下载安装）。自动构建和默认本地构建始终是 `--nosign` 的未签名包，仅供本地调试或
第三方分发；不要把它当作已认证的商店包。

**本地签名不经过 GitHub**：在 Linux 开发机先通过 `fnpack cert import -key …
-crt …` 导入证书，之后执行下面的命令即可让 fnpack 直接使用已导入的默认证书
（调用时不再传 `--nosign`）：

```bash
fnpack cert status
python tools/fpk-build/build.py --version 0.2.45 --sign
```

输出 `build/com.pluto097.strata-<版本>-signed.fpk`，同时保留已有的未签名产物。签名由 fnpack
最后一步执行，之后不再改写 tar 或 manifest；所以签名模式不会走 Windows 的打包后
权限修正，Windows 本机会明确拒绝签名。也可不改 fnpack 的导入配置，显式传
`--cert /安全目录/developer.crt --key /安全目录/developer.key`（与 `--sign` 互斥）。
证书和私钥不要放进仓库、GitHub Secrets 或云端构建；云端 workflow 不传 `--sign`，
保持未签名。`.crt` 是平台签发的证书，`.key` 是申请时生成并与之配对的私钥，仅有
`.crt` 无法签名。证书申请与工具说明：
<https://developer.fnnas.com/docs/quick-started/app-signing>。
