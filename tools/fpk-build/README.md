# fpk 构建管线

把 Strata 官方发布构件打包为飞牛 fnOS 原生 `.fpk` 应用。仅依赖 Python 3.11+
标准库（`tomllib` 需要 3.11+）。

## 用法

```bash
# 最新正式版（默认跟踪 latest）
python tools/fpk-build/build.py

# 指定版本 / 修订号（fpk 版本 = <strata>-<rev>，如 0.2.35-1）
python tools/fpk-build/build.py --version 0.2.35 --rev 2

# 只跑部分阶段
python tools/fpk-build/build.py --stage fetch --stage verify

# 模板与打包环节的冒烟测试（假载荷，不需要 Linux）
python tools/fpk-build/build.py --stub-payload

# 校验链自检（RFC 8032 向量）
python tools/fpk-build/verify_release.py --selftest
```

产物：`build/strata-<版本>.<修订>.fpk`；溯源清单：`build/MANIFEST.txt`。

## 阶段

| 阶段 | 内容 | 平台要求 |
| --- | --- | --- |
| fetch | 下载 AppImage、SHA256SUMS、feed、feed 签名、官方 Ed25519 公钥 | 任意（有网络） |
| verify | AppImage SHA-256 比对 + latest.json 交叉核对 + feed Ed25519 验签 | 任意 |
| extract | 解包 AppImage，取出 `host/`、`node/`、`control/`、`harness/` 等 | **Linux 或 WSL** |
| assemble | 模板 + 载荷合成 `build/fpk-root/`，写版本与溯源 | 任意 |
| pack | 调用 `fnpack build --nosign`（缺失时自动下载官方 fnpack） | 任意（fnpack 有 Windows/Linux/macOS 版） |

## Windows 开发机的 extract 方案

1. **WSL**（推荐）：`wsl --install` 后重启，管线自动经 `wsl.exe` 调用
   `extract_appimage.sh`。
2. **fnOS 设备上直接构建**：NAS 是 Debian 系，`apt-get install squashfs-tools`
   后整条管线可在 NAS 上运行（见 README 方式 B）。
3. **GitHub Actions**：`.github/workflows/build-fpk.yml`，零本地环境。

## 校验链

- `SHA256SUMS.txt`：官方发布校验和（AppImage 必须匹配）。
- `latest.json`：与官方更新器同源的 sha256/size 交叉核对。
- `strata-feed.json` + `.sig`：Ed25519 验签，公钥取自 Strata 仓库对应 tag 的
  `terminal/strata_control/update_keys.json`——与运行时 `strata update` 同一信任链。
- 任何一步失败即中止，不产出包。

## 版本钉定

`pins.toml` 的 `[strata] version` 留空 = 跟踪最新；填写后固定版本。
`[fpk] rev` 为同一 Strata 版本的 fpk 修订号（模板/脚本变更时 +1）。
