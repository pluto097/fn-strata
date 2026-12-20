# 第三方构件声明

本仓库（fn-strata）是 [Strata](https://github.com/Niko1221/Strata) 的飞牛 fnOS
打包工程。**仓库本身不包含任何上游二进制或模型文件**：构建脚本在构建时从
Strata 官方仓库/Releases 与 nodejs.org 获取源码与构件，逐一校验 SHA-256 与
签名后才组装进 fpk。

## Strata（上游项目）

- 来源：<https://github.com/Niko1221/Strata>
- 许可：MIT License（© Niko1221 及贡献者）
- 本仓库使用的官方构件（以构建时实际下载为准）：
  - Strata 源码（git tag 钉定，`app/host` 目录）：App Host 服务端
    （`server/`，原样使用）与 Web UI 源码（`src/`、`public/`，以官方源码 +
    `vite build --base=./` 构建参数重建，不改一行代码）。
  - `strata-control-<版本>-linux-x86_64.tar.gz`：Control/Terminal 官方独立包
    （内嵌 CPython 3.12 与哈希锁定的 Python 依赖），SHA-256 校验。
  - `strata-feed.json`（及 `.sig`）：官方更新 feed，Strata 运行时据此下载引擎与
    组件（Ed25519 签名，公钥见上游仓库 `terminal/strata_control/update_keys.json`）。
  - DeepSeek Harness 组件：**不随 fpk 分发**；agent 会话功能按上游设计优雅
    降级为“直接路径 + 提示”。
  - 引擎组件包（cuda12/cuda13/hip-*/sycl 等）与模型文件：**不随 fpk 分发**，
    由应用首启时在官方 UI 内从上游/Hugging Face 下载，遵循各自许可。
- 商标与品牌：Strata 名称与品牌素材归上游所有。fnOS 包图标 / 桌面入口图标自 v3 起
  使用官方 `app/desktop/src-tauri/icons/icon.png`（tag v0.2.35，原样来源，仅缩放生成
  64/256 尺寸）；使用时请遵守上游素材的使用条款。

## @trimjs/web-app（飞牛官方 fnOS JS SDK）

- 来源：npm <https://www.npmjs.com/package/@trimjs/web-app>，版本 0.7.0
  （`dist/index.js`，vendor 到 `dist/vendor/trim-web-app.js`），构建时校验 npm sha512
  integrity。
- 用途：页面右下角「飞牛应用设置」按钮调用 `TrimApp.openAppSetting()` 打开 fnOS 应用
  设置页（模型目录 / 授权目录）。官方发布，仅随 fpk 分发其 ESM 构建；其许可/条款以
  飞牛官方发布为准（该包未随 tarball 附带 LICENSE 文件）。

## Node.js

- 随包 Node.js 运行时取自 nodejs.org 官方构建（linux-x64），版本与 SHA-256
  摘要解析自 Strata 官方 `app/desktop/scripts/fetch-node.sh`，遵循
  [Node.js 许可](https://github.com/nodejs/node/blob/main/LICENSE)（MIT）。

## CPython 与 Python 依赖

- Strata Control 内嵌 python-build-standalone CPython 3.12，遵循
  [PSF 许可](https://docs.python.org/3/license.html)及其依赖各自的开源许可
  （依赖清单与哈希锁定见上游 `packaging/locks/`）。

## 飞牛 fnOS / fnpack / appcenter-cli

- 飞牛 fnOS 为 fnnas（深圳飞牛）产品；`fnpack`、`appcenter-cli` 为飞牛官方
  开发工具，遵循其官网发布条款。本仓库仅调用这些工具，不分发其副本
  （构建脚本会按需从 <https://static2.fnnas.com/fnpack/> 下载 fnpack 到本地
  `tools/fpk-build/bin/`，该目录不入库）。

## 模型文件

用户在应用内下载的模型（Qwen 系列、Hy4-Flash、Inkling 等）遵循其在
Hugging Face 上各自发布页声明的许可，由用户自行下载与承担合规责任，
不属于本仓库分发范围。
