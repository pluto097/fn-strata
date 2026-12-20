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

管线自动完成（全平台，Windows 本机即可）：

1. **fetch**：git 稀疏克隆 Strata 源码（tag 钉定，`app/host` + 脚本）；下载
   官方 Control tar.gz、nodejs.org Node（版本与校验和解析自 Strata 官方
   `fetch-node.sh`）、feed 元数据。
2. **verify**：feed Ed25519 验签；Control SHA-256（与 SHA256SUMS.txt 交叉核对）；
   Node 归档 SHA-256（与 fetch-node.sh 记录值比对）。
3. **build-ui**：`npm ci`（lock 未变时跳过）+ `vite build --base=./`，断言
   dist 资源为相对路径；把硬编码根绝对资源路径（`/icons/*` 等）改写成 `./…`，
   vendor 官方 fnOS SDK（`@trimjs/web-app`）到 `dist/vendor/`。
4. **assemble**：官方 server 源码（原样）+ 重建 dist + Node 二进制 + Control
   → `app/fn-strata/{host,node,control}`；用官方 `icon.png` 生成 64/256 图标；
   合并模板 → `fnpack build --nosign`。

产物 `build/fn-strata-<版本>-<修订>.fpk`，溯源见 `build/MANIFEST.txt` 与
`app/fn-strata/PAYLOAD-VERSION`（各构件 SHA-256、源码 commit、版本）。

零本地环境时：GitHub Actions（仓库 → Actions → Build fpk → Run workflow）。

## 哪些更新不需要重打包

| 变化 | 是否需要重打包 fpk |
| --- | --- |
| 引擎更新（cuda/hip/sycl 组件） | **否**：应用运行时经官方 feed（Ed25519 签名）在 UI 内更新 |
| 模型更新/新模型 | 否：UI 内下载 |
| Control/Terminal 更新 | 通常否（随包 control 走）；大版本变化时重打包以带入新 control |
| Strata 新版本（App Host/UI/Node） | **是**：重打包（UI 自动源码重建） |

## 重打包后的验证（最小集）

1. 构建日志无 ERROR；`build/MANIFEST.txt` 校验链完整（feed 验签 OK、control/
   node SHA-256 OK）。
2. 可选：`--smoke` 本地冒烟（host 起服务、dist 相对路径、shim 代理 + 注入断言）。
3. 测试机升级安装：`appcenter-cli install-fpk build/fn-strata-<新>.fpk`。
4. 抽查：网关入口 UI 打开、聊天流式输出、引擎/模型可用、`/v1` 可用、停止后
   显存释放、聊天记录保留。
5. 若上游改了布局（build.py 会断言 `app/host/package.json`、`server/index.mjs`、
   `dist/index.html`、control 的 `BUNDLE.json`/`strata.py`、node 归档成员的存在；
   失败即提示），按报错调整对应定位逻辑。

## 数据兼容

- 用户数据（聊天记录、设置、模型、引擎组件）都在 `@apphome`/`@appdata`/数据
  共享卷，不在 `target`，升级天然保留。
- Strata 大版本间若需要数据迁移（如旧目录布局），由官方 Control 的迁移机制
  处理（参见上游 DOCKER.md 的旧版迁移说明），fpk 层不做额外迁移。

## 发布到 GitHub（开源）

```bash
git tag -a fpk-0.2.40-1 -m "Strata 0.2.40"
git push origin main --tags
```

可选：把 `build/fn-strata-*.fpk` 作为 GitHub Release 附件（仓库公开时他人可直接
下载安装）。注意 `--nosign` 包仅供本地调试分发；若将来上架飞牛商店，需按
fnOS 文档申请开发者证书并改用签名打包（管线已预留：去掉 `--nosign` 即可，
证书配置见 <https://developer.fnnas.com/docs/quick-started/app-signing>）。