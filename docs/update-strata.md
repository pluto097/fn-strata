# Strata 更新与快速重打包

目标：Strata 发布新版后，开发者用最短路径产出新的 fpk。

## 一条命令重打包

```bash
# 跟踪最新正式版（默认）
python tools/fpk-build/build.py
# 或钉定版本 / 修订号
python tools/fpk-build/build.py --version 0.2.40 --rev 1
```

管线自动完成：下载官方构件 → SHA-256/签名校验 → 解包 AppImage → 合成 fpk →
`fnpack build --nosign`。产物 `build/strata-<版本>-<修订>.fpk`，溯源见
`build/MANIFEST.txt`（每个构件的 SHA-256 与版本）。

无 Linux/WSL 环境时：在 fnOS 设备上直接运行（README 方式 B），或用
GitHub Actions（仓库 → Actions → Build fpk → Run workflow）。

## 哪些更新不需要重打包

| 变化 | 是否需要重打包 fpk |
| --- | --- |
| 引擎更新（cuda/hip/sycl 组件） | **否**：应用运行时经官方 feed（Ed25519 签名）在 UI 内更新 |
| 模型更新/新模型 | 否：UI 内下载 |
| Control/Terminal 更新 | 通常否（随 AppImage 内的 control 走）；大版本变化时重打包以带入新 control |
| Strata 新版本（App Host/UI/Node） | **是**：重打包 |

## 重打包后的验证（最小集）

1. 构建日志无 ERROR；`build/MANIFEST.txt` 校验链完整（AppImage sha256 与
   SHA256SUMS 一致、feed 验签 OK）。
2. 测试机升级安装：`appcenter-cli install-fpk build/strata-<新>.fpk`。
3. 抽查：UI 打开、引擎/模型可用、`/v1` 可用、停止后显存释放、聊天记录保留。
4. 若上游改了布局（extract 脚本会断言 `host/server/index.mjs`、
   `host/dist/index.html`、node、control 的存在；失败即提示），按报错调整
   `tools/fpk-build/extract_appimage.sh` 的定位逻辑。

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

可选：把 `build/strata-*.fpk` 作为 GitHub Release 附件（仓库公开时他人可直接
下载安装）。注意 `--nosign` 包仅供本地调试分发；若将来上架飞牛商店，需按
fnOS 文档申请开发者证书并改用签名打包（管线已预留：去掉 `--nosign` 即可，
证书配置见 <https://developer.fnnas.com/docs/quick-started/app-signing>）。
