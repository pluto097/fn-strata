# Strata for fnOS

把 [Strata](https://github.com/Niko1221/Strata) 打包为飞牛 fnOS 原生 fpk 应用。

- 上游：Niko1221/Strata（MIT）
- 环境：fnOS ≥ 1.1.3100，x86_64
- 本仓库：fpk 模板、构建管线和文档，不包含上游二进制
- 第三方打包，非 Strata 官方发行版本

## 功能

- 官方 Web UI：聊天、模型库、引擎管理、图片识别、自动调优等
- 统一网关入口 `/app/com.pluto097.strata`，复用 NAS 登录态
- 飞牛 NAS 文件夹选择：聊天目录、模型目录、模型导入、技能导入
- OpenAI / Anthropic 兼容 API：`/v1`，端口 8791，可配置 API Key
- 引擎与模型首次使用时按显卡下载，支持断点续传和完整性校验
- 「更多 → 检查应用更新…」下载新版 fpk；「更多 → 存储位置…」配置目录并迁移数据
- 官方安装、启动、停止、升级、卸载生命周期，卸载时可保留模型数据

## 构建

需要 Python ≥ 3.11、Node ≥ 24.12、git。

```bash
python tools/fpk-build/build.py                 # 最新 Strata 正式版
python tools/fpk-build/build.py --version 0.2.45
python tools/fpk-build/build.py --rev 1         # 同版本重新打包
python tools/fpk-build/build.py --smoke         # 追加本地冒烟测试
```

默认产物为 `build/com.pluto097.strata-<版本>.fpk`。版本号跟随 Strata；同一版本重建才加 `--rev` 后缀。构建会固定上游 tag，校验源码和官方构件，然后应用 fnOS UI 补丁、执行类型检查、构建前端并用 fnpack 打包。

### 本地签名（Linux）

先用 `fnpack cert import` 导入证书，再执行：

```bash
fnpack cert status
python tools/fpk-build/build.py --version 0.2.45 --sign
```

- `--sign` 使用 fnpack 已导入的证书，调用 `fnpack build` 时不再传 `--nosign`
- 产物为 `build/com.pluto097.strata-<版本>-signed.fpk`，不覆盖未签名包
- 也可显式传 `--cert 证书.crt --key 私钥.key`，不能与 `--sign` 同时使用
- 仅支持 Linux/POSIX；Windows 版 fnpack 会丢失可执行位，无法生成有效签名包
- 私钥不要放进仓库或上传 GitHub；签名后不再改写包

### GitHub Actions

[自动构建工作流](.github/workflows/build-fpk.yml) 每天检查上游新版并发布未签名 fpk。也可手动触发并指定版本、rev 或 force。云端构建不接收证书，不生成签名包。

## 安装

```bash
appcenter-cli install-fpk build/com.pluto097.strata-<版本>.fpk
```

也可在 fnOS 应用中心手动安装。未签名包会提示“未经验证”，属正常现象。

## 首次使用

1. 打开桌面 Strata，进入 `http://<NAS>/app/com.pluto097.strata`。
2. 按界面提示下载匹配显卡的引擎和模型。
3. 默认模型目录为 `/vol1/@appshare/com.pluto097.strata/data/models`，可在「设置 → 存储 → 模型文件夹」修改。数据卷外的目录需先在 fnOS 应用设置中授权。
4. 外部工具使用 API 时，在界面中设置 API Key，Base URL 填 `http://<NAS IP>:8791/v1`。

8791 端口面向局域网开放，不要映射到公网；对外提供 API 时务必设置 API Key。

## 数据目录

| 数据 | 位置 |
| --- | --- |
| 设置、聊天记录 | `/vol1/@apphome/com.pluto097.strata/.strata` |
| 引擎组件、工作区 | `/vol1/@appshare/com.pluto097.strata/data/` |
| 模型（默认） | `/vol1/@appshare/com.pluto097.strata/data/models` |
| 日志、PID、临时文件 | `/vol1/@appdata/com.pluto097.strata` |

## 更新

```bash
python tools/fpk-build/build.py
appcenter-cli install-fpk build/com.pluto097.strata-<版本>.fpk
```

应用内「设置 → 关于 → 更新」保持官方行为；fnOS 安装包通过应用中心或「更多 → 检查应用更新…」更新。升级安装保留数据。版本配置见 [pins.toml](tools/fpk-build/pins.toml)，流程见 [更新指南](docs/update-strata.md)。

## 常见问题

- **入口拒绝连接**：确认应用为“运行中”，查看 `/var/apps/com.pluto097.strata/var/host.log`。端口占用时按应用提示处理。
- **已有模型仍提示下载**：把文件放入默认模型目录，或使用“Use model files I have”检查缺失文件；只下载缺少的部分。
- **GPU 权限不足**：见 [fnOS 集成说明](docs/fnos-integration.md) 的「GPU 权限」。
- **旧 `strata` / `fn-strata` 应用占用端口**：先卸载旧应用再安装 `com.pluto097.strata`；新包名不会自动接管旧应用目录或迁移旧数据。

## 文档与许可

- [构建管线](tools/fpk-build/README.md)
- [fnOS 集成说明](docs/fnos-integration.md)
- [更新与重打包](docs/update-strata.md)
- 本仓库：[MIT](LICENSE)；上游与第三方构件：[THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)
