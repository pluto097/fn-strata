#!/usr/bin/env python3
"""Strata -> fnOS fpk build pipeline v2 (source mode).

Runs entirely on Windows/Linux/macOS — no Linux-only step any more:
the App Host (server + UI source), the Node runtime and the Control bundle
are assembled from official, checksum-verified sources instead of unpacking
the AppImage.

Stages (default: fetch, verify, build-ui, assemble, pack):

  fetch     clone the Strata source at the tag (sparse), download the
            control tarball, the pinned Node runtime and the feed metadata
  verify    Ed25519 check of strata-feed.json, SHA-256 of the control
            tarball, SHA-256 of the Node archive against the digest
            recorded in Strata's own fetch-node.sh
  build-ui  npm ci + fnOS source patches + `vite build --base=./` in app/host
            (official source; the fnOS picker patches are applied at build time)
  assemble  merge fpk-template + payload into build/fpk-root/
  pack      run ``fnpack build --nosign`` (or sign with --sign/--cert/--key on Linux)
  smoke     (optional) boot the host + gateway shim locally and probe them

Examples::

  python tools/fpk-build/build.py                    # latest Strata release
  python tools/fpk-build/build.py --version 0.2.35  # pinned version
  python tools/fpk-build/build.py --smoke           # + local smoke test
  python tools/fpk-build/build.py --sign            # Linux: use imported fnpack certificate
  python tools/fpk-build/build.py --cert developer.crt --key developer.key  # Linux signed
  python tools/fpk-build/build.py --stub-payload    # template smoke (no UI build)
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import platform
import posixpath
import re
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify_release as vr  # noqa: E402
from ui_patches import UIPatchError, apply_fnos_ui_patches  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_DIR = REPO_ROOT / "fpk-template"
BUILD_DIR = REPO_ROOT / "build"
CACHE_DIR = BUILD_DIR / "cache"
PAYLOAD_DIR = BUILD_DIR / "payload"
FPK_ROOT = BUILD_DIR / "fpk-root"
STRATA_REPO = "https://github.com/Niko1221/Strata.git"
NODE_DIST = "https://nodejs.org/dist"
USER_AGENT = "fn-strata-build/2.0 (+https://github.com/pluto097/fn-strata)"
# 注册包名 / 应用唯一标识。Linux 包用户不含点号，单独写在 config/privilege。
APPNAME = "com.pluto097.strata"
GATEWAY_PREFIX = f"/app/{APPNAME}"
FNPACK_SIGNATURE_DOMAIN = b"FNPACK-SIGNATURE-V1\n"
# fnOS 目录选择器 SDK（应用内存储面板用）：构建时 npm pack 内置进 shim，
# 失败只警告不失败（widget 退化为手工输入路径）。版本钉死保证可复现。
TRIM_SDK_PACKAGE = "@trimjs/web-app@0.7.0"
# 官方应用图标（Tauri icons/icon.png）：fnOS 包图标 / 桌面入口图标源。
OFFICIAL_ICON_NAME = "strata-app-icon.png"


class BuildError(RuntimeError):
    pass


def log(msg: str) -> None:
    print(f"[build] {msg}", flush=True)


def _write_lf(path: Path, text: str) -> None:
    """Write UTF-8 text with LF endings regardless of the host OS.

    Path.write_text on Windows turns "\\n" into "\\r\\n". A CR that leaked into
    PAYLOAD-VERSION made cmd/main export STRATA_APP_VERSION="0.2.35\\r", which
    Control rejected ("is not a version number") -> engine download list and
    the update check failed. Write these files byte-for-byte as LF.
    """
    path.write_bytes(text.encode("utf-8"))


def prepare_signing(cert: str | None = None, key: str | None = None,
                    *, imported: bool = False) -> dict:
    """Validate the selected local signing source without reading private keys."""
    if os.name == "nt":
        raise BuildError(
            "signed builds are not supported by the Windows fnpack: it drops "
            "POSIX executable bits, and repairing the package after signing would "
            "invalidate the signature; build the signed .fpk on Linux with --sign "
            "(after fnpack cert import) or explicit --cert/--key files")
    if imported:
        return {"mode": "imported"}
    if not cert or not key:
        raise BuildError("explicit signing needs both --cert and --key")
    cert_path, key_path = Path(cert).expanduser().resolve(), Path(key).expanduser().resolve()
    for flag, path in (("--cert", cert_path), ("--key", key_path)):
        if not path.is_file():
            raise BuildError(f"{flag} file does not exist or is not a regular file")
    staged = FPK_ROOT.resolve()
    for flag, path in (("--cert", cert_path), ("--key", key_path)):
        if path == staged or staged in path.parents:
            raise BuildError(f"{flag} must be kept outside the fpk staging directory")
    return {"mode": "files", "cert": str(cert_path), "key": str(key_path)}


# --------------------------------------------------------------------------
# HTTP helpers
# --------------------------------------------------------------------------


def http_get(url: str, dest: Path | None = None, timeout: int = 180) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            if dest is None:
                return resp.read()
            dest.parent.mkdir(parents=True, exist_ok=True)
            done = 0
            last_pct = -10
            with open(dest, "wb") as fh:
                while True:
                    block = resp.read(1 << 20)
                    if not block:
                        break
                    fh.write(block)
                    done += len(block)
                    if total:
                        pct = done * 100 // total
                        if pct >= last_pct + 10:
                            last_pct = pct
                            print(f"    {done / 1e6:.1f}/{total / 1e6:.1f} MB ({pct}%)",
                                  end="\r", flush=True)
            if total:
                print(f"    {done / 1e6:.1f}/{total / 1e6:.1f} MB (100%)", flush=True)
            return b""
    except urllib.error.HTTPError as exc:
        raise BuildError(f"HTTP {exc.code} for {url}") from exc
    except urllib.error.URLError as exc:
        raise BuildError(f"network error for {url}: {exc.reason}") from exc


def release_url(version: str | None, filename: str) -> str:
    repo = "https://github.com/Niko1221/Strata"
    if version:
        return f"{repo}/releases/download/v{version}/{filename}"
    return f"{repo}/releases/latest/download/{filename}"


# --------------------------------------------------------------------------
# Pins and version resolution
# --------------------------------------------------------------------------


def load_pins() -> dict:
    pins_path = Path(__file__).resolve().parent / "pins.toml"
    if pins_path.exists():
        with open(pins_path, "rb") as fh:
            return tomllib.load(fh)
    return {}


def version_meta_dir(version: str) -> Path:
    """Per-Strata-version metadata cache (feed / signature / SHA256SUMS / keys / icon).

    固定路径的 meta 缓存会在 Strata 发新版后被复用（旧的 strata-feed.json、
    旧 update_keys.json、旧图标），导致"跟随最新"拿到旧版本的数据。
    """
    return CACHE_DIR / "meta" / f"v{version}"


def resolve_version(pins: dict, args) -> str:
    if args.version:
        return args.version
    pinned = str(pins.get("strata", {}).get("version", "") or "").strip()
    if pinned:
        return pinned
    latest_path = CACHE_DIR / "meta" / "latest.json"
    raw: bytes | None = None
    if not args.no_download:
        # 每次都刷新 latest.json（很小）：否则第一次构建后缓存的版本会被永远
        # 复用，"跟随最新"就失效了。网络失败时回落到本地缓存。
        try:
            raw = http_get(release_url(None, "latest.json"))
            latest_path.parent.mkdir(parents=True, exist_ok=True)
            latest_path.write_bytes(raw)
            log("latest Strata release: read from GitHub")
        except BuildError as exc:
            raw = None
            if not latest_path.exists():
                raise BuildError(f"could not read latest.json: {exc}") from exc
            log(f"WARNING: latest.json refresh failed ({exc}); using cached copy")
    if raw is None:
        if not latest_path.exists():
            raise BuildError("latest.json cache missing (run once without --no-download)")
        raw = latest_path.read_bytes()
    try:
        data = json.loads(raw.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise BuildError(f"latest.json is malformed: {exc}") from exc
    version = str(data.get("version", "")).strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise BuildError(f"latest.json version is not x.y.z: {version!r}")
    return version


def effective_rev(pins: dict, version: str, cli_rev: int | None) -> int:
    """fpk 修订号：默认 0 → fpk 版本就是 Strata 版本（如 0.2.36，无后缀）。

    只有"同一个 Strata 版本需要重新打包"（模板/脚本改动）时才加后缀：
    pins `[fpk] rev` 只对 `rev_for` 指定的 Strata 版本生效（如 rev_for=0.2.35,
    rev=8 → 0.2.35-8）。上游发新版（如 0.2.36）时 rev_for 不匹配 → 自动回到 0。
    命令行 --rev 始终优先。
    """
    if cli_rev is not None:
        return int(cli_rev)
    fpk = pins.get("fpk", {}) or {}
    try:
        rev = int(fpk.get("rev", 0) or 0)
    except (TypeError, ValueError):
        rev = 0
    rev_for = str(fpk.get("rev_for", "") or "").strip()
    if rev > 0 and (not rev_for or rev_for == version):
        return rev
    return 0


# --------------------------------------------------------------------------
# Stage: fetch
# --------------------------------------------------------------------------


def _git(args: list[str], cwd: Path | None = None) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True,
                          text=True, errors="replace")
    if proc.returncode != 0:
        raise BuildError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout.strip()


def fetch_source(version: str, force: bool) -> Path:
    """Sparse-clone the Strata source at tag v<version> (app/host + scripts)."""
    src = CACHE_DIR / "src"
    tag = f"v{version}"
    marker = src / ".fn-strata-tag"
    if (not force and marker.exists()
            and marker.read_text(encoding="utf-8").strip() == tag
            and (src / "app" / "host" / "package.json").exists()):
        log(f"source cached: {tag}")
        return src
    if src.exists():
        shutil.rmtree(src, ignore_errors=True)
    if not shutil.which("git"):
        raise BuildError("git is required to fetch the Strata source")
    log(f"cloning Strata source ({tag}, sparse: app/host + scripts)")
    _git(["clone", "--quiet", "--depth", "1", "--branch", tag,
          "--filter=blob:none", "--sparse", STRATA_REPO, str(src)])
    _git(["sparse-checkout", "set", "app/host", "app/desktop/scripts"], cwd=src)
    marker.write_text(tag, encoding="utf-8")
    return src


def parse_fetch_node(script: Path) -> tuple[str, str]:
    """Parse the Node version and the linux-x64 digest from fetch-node.sh."""
    text = script.read_text(encoding="utf-8", errors="replace")
    m = re.search(r'NODE_VERSION="\$\{STRATA_NODE_VERSION:-([^}]+)\}"', text)
    if not m:
        raise BuildError(f"could not parse NODE_VERSION from {script}")
    node_version = m.group(1)
    m = re.search(r'linux-x64\)\s*echo\s+"([0-9a-f]{64})"', text)
    if not m:
        raise BuildError(f"could not parse the linux-x64 digest from {script}")
    return node_version, m.group(1)


def stage_fetch(ctx: dict) -> None:
    version = ctx["version"]
    meta = CACHE_DIR / "meta"
    meta.mkdir(parents=True, exist_ok=True)
    vmeta = version_meta_dir(version)
    vmeta.mkdir(parents=True, exist_ok=True)
    ctx["meta_dir"] = vmeta

    # 1) Feed + checksums + feed key (verification chain). 按 Strata 版本分目录
    #    缓存：固定路径会被上一个版本的 strata-feed.json 命中复用。
    feed_path = vmeta / "strata-feed.json"
    plan = [
        ("strata-feed.json", release_url(version, "strata-feed.json"), feed_path),
        ("strata-feed.json.sig", release_url(version, "strata-feed.json.sig"),
         vmeta / "strata-feed.json.sig"),
        ("SHA256SUMS.txt", release_url(version, "SHA256SUMS.txt"),
         vmeta / "SHA256SUMS.txt"),
        ("update_keys.json",
         f"https://raw.githubusercontent.com/Niko1221/Strata/refs/tags/v{version}"
         f"/terminal/strata_control/update_keys.json",
         vmeta / "update_keys.json"),
    ]
    for name, url, dest in plan:
        if dest.exists() and not ctx["force_download"]:
            log(f"cached: {dest.relative_to(REPO_ROOT)}")
            continue
        log(f"download {name}")
        http_get(url, dest)

    # 2) Source (host server + UI).
    src = fetch_source(version, ctx["force_download"])
    ctx["source_dir"] = src
    ctx["source_commit"] = _git(["rev-parse", "HEAD"], cwd=src)
    log(f"source commit: {ctx['source_commit'][:12]}")

    # 3) Control bundle (from the signed feed: linux-x86_64 entry).
    feed = json.loads(feed_path.read_text(encoding="utf-8"))
    control = feed.get("control", {})
    ctrl_pkg = next((p for p in control.get("packages", [])
                     if p.get("platform") == "linux-x86_64"), None)
    if not ctrl_pkg:
        raise BuildError("feed lists no linux-x86_64 control package")
    ctrl_name = ctrl_pkg["url"]
    ctx["control_version"] = str(control.get("version", "unknown"))
    ctx["control_sha256"] = ctrl_pkg["sha256"]
    ctrl_path = CACHE_DIR / ctrl_name
    if not ctrl_path.exists() or ctx["force_download"]:
        log(f"download {ctrl_name} (control {ctx['control_version']})")
        http_get(release_url(version, ctrl_name), ctrl_path)
    else:
        log(f"cached: {ctrl_path.relative_to(REPO_ROOT)}")
    ctx["control_path"] = ctrl_path

    # 4) Node runtime (version + digest from Strata's own fetch-node.sh).
    fetch_node = src / "app" / "desktop" / "scripts" / "fetch-node.sh"
    if not fetch_node.exists():
        raise BuildError(f"fetch-node.sh not found at {fetch_node}")
    node_version, node_digest = parse_fetch_node(fetch_node)
    node_name = f"node-v{node_version}-linux-x64.tar.gz"
    node_path = CACHE_DIR / node_name
    ctx["node_version"] = node_version
    ctx["node_digest"] = node_digest
    if not node_path.exists() or ctx["force_download"]:
        log(f"download {node_name} (official nodejs.org build)")
        http_get(f"{NODE_DIST}/v{node_version}/{node_name}", node_path)
    else:
        log(f"cached: {node_path.relative_to(REPO_ROOT)}")
    ctx["node_path"] = node_path

    # 5) 官方应用图标（Tauri icons/icon.png，同一 tag）：fnOS 包图标/入口图标源。
    icon_path = vmeta / OFFICIAL_ICON_NAME
    if not icon_path.exists() or ctx["force_download"]:
        log("download official app icon (app/desktop/src-tauri/icons/icon.png)")
        http_get(f"https://raw.githubusercontent.com/Niko1221/Strata/refs/tags/"
                 f"v{version}/app/desktop/src-tauri/icons/icon.png", icon_path)
    else:
        log(f"cached: {icon_path.relative_to(REPO_ROOT)}")
    ctx["icon_path"] = icon_path


# --------------------------------------------------------------------------
# Stage: verify
# --------------------------------------------------------------------------


def stage_verify(ctx: dict) -> None:
    meta = version_meta_dir(ctx["version"])

    # Feed signature (same trust chain as the runtime `strata update`).
    if ctx.get("no_feed_verify"):
        log("feed signature check skipped (--no-feed-verify)")
    else:
        log("verifying strata-feed.json Ed25519 signature")
        try:
            ok = vr.verify_feed_signature(meta / "strata-feed.json",
                                          meta / "strata-feed.json.sig",
                                          meta / "update_keys.json")
        except (ValueError, json.JSONDecodeError, KeyError) as exc:
            raise BuildError(f"feed signature verification error: {exc}") from exc
        if not ok:
            raise BuildError("strata-feed.json signature is INVALID — aborting")
        log("  OK")

    # SHA256SUMS cross-check for the control tarball.
    sums_path = meta / "SHA256SUMS.txt"
    if sums_path.exists():
        sums = vr.parse_sha256sums(sums_path.read_text(encoding="utf-8",
                                                       errors="replace"))
        name = ctx["control_path"].name
        if name in sums and sums[name] != ctx["control_sha256"]:
            raise BuildError(f"control sha256 disagrees between feed and SHA256SUMS.txt")
    log(f"control {ctx['control_version']}: verifying {ctx['control_path'].name}")
    if not vr.verify_sha256(ctx["control_path"], ctx["control_sha256"]):
        raise BuildError(f"control tarball SHA-256 mismatch "
                         f"(expected {ctx['control_sha256']})")
    log("  OK (feed sha256)")

    log(f"node {ctx['node_version']}: verifying against the fetch-node.sh digest")
    if not vr.verify_sha256(ctx["node_path"], ctx["node_digest"]):
        raise BuildError(f"node archive SHA-256 mismatch "
                         f"(expected {ctx['node_digest']})")
    log("  OK (recorded digest)")

    icon = ctx.get("icon_path") or (meta / OFFICIAL_ICON_NAME)
    if not Path(icon).exists():
        raise BuildError("official app icon missing (run fetch)")
    log(f"official app icon: sha256={vr.sha256_file(Path(icon))[:16]}…")


# --------------------------------------------------------------------------
# Stage: build-ui
# --------------------------------------------------------------------------


# dist 里硬编码的根绝对资源路径家族：它们在 DOM 里加载（<use href>、<img>、
# Audio…），不经过 window.fetch，所以网关前缀下的 fetch 补丁覆盖不到。
_ROOT_ABS_ASSET = re.compile(
    r"""(["'`(])/(icons/|brand/|examples/|strata-done-sound\.wav)""")


def _rewrite_root_absolute_assets(dist: Path) -> int:
    """把 dist 里硬编码的根绝对资源 URL 改写为相对路径（./xxx）。

    `vite build --base=./` 只改写 Vite 生成的引用；源码中字面量写死的
    /icons/sprite.svg、/brand/*.svg、/examples/*.svg、/strata-done-sound.wav
    仍从站点根加载。fnOS 网关只转发 /app/<appname>/* 前缀，这些请求会 404：
    图标不显示、按钮只剩错位文字。改写为相对路径后按文档 URL
    (/app/<appname>/) 解析，全部落在网关前缀内，且与 prefix 无关。
    不触碰 /api/、/v1 等接口路径。
    """
    changed = 0
    for p in sorted(dist.rglob("*")):
        if not p.is_file() or p.suffix not in (".js", ".css", ".html", ".json", ".svg"):
            continue
        old = p.read_text(encoding="utf-8", errors="surrogateescape")
        new = _ROOT_ABS_ASSET.sub(lambda m: m.group(1) + "./" + m.group(2), old)
        if new != old:
            p.write_text(new, encoding="utf-8", errors="surrogateescape")
            changed += 1
    # 断言：不再有任何根绝对资源引用（允许 /api/、/v1 这类接口路径）
    residual = []
    for p in dist.rglob("*"):
        if p.is_file() and p.suffix in (".js", ".css", ".html"):
            text = p.read_text(encoding="utf-8", errors="replace")
            if _ROOT_ABS_ASSET.search(text):
                residual.append(str(p.relative_to(dist)))
    if residual:
        raise BuildError("root-absolute asset URLs remain in dist: "
                         + ", ".join(residual[:10]))
    return changed


def _install_official_icons(meta: Path) -> None:
    """fnOS 包图标（ICON.PNG 64×64 / ICON_256.PNG 256×256）与桌面入口图标，
    全部来自官方 app/desktop/src-tauri/icons/icon.png（圆角透明底）。"""
    from PIL import Image
    src = meta / OFFICIAL_ICON_NAME
    if not src.exists():
        raise BuildError(f"official app icon missing: {src}")
    img = Image.open(src).convert("RGBA")
    if img.size != (512, 512):
        raise BuildError(f"official app icon unexpected size {img.size}")
    for size, rels in ((64, ("ICON.PNG", "app/ui/images/icon_64.png")),
                       (256, ("ICON_256.PNG", "app/ui/images/icon_256.png"))):
        im = img.resize((size, size), Image.LANCZOS)
        for rel in rels:
            p = FPK_ROOT / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            im.save(p, "PNG")
    for rel, size in (("ICON.PNG", 64), ("ICON_256.PNG", 256),
                      ("app/ui/images/icon_64.png", 64),
                      ("app/ui/images/icon_256.png", 256)):
        p = FPK_ROOT / rel
        with Image.open(p) as got:
            if got.size != (size, size):
                raise BuildError(f"icon {rel}: expected {size}x{size}, "
                                 f"got {got.size}")
        if p.stat().st_size > 1024 * 1024:
            raise BuildError(f"icon {rel} exceeds 1024 KB")
    log("official app icon installed (ICON.PNG 64x64, ICON_256.PNG 256x256, "
        "ui/images icon_64/icon_256)")


# --------------------------------------------------------------------------
# fnOS UI patches (build-time; the official source in git stays pristine)
# --------------------------------------------------------------------------

def _patch_ui_for_fnos(work: Path) -> None:
    """Apply the fnOS UI bridge to a pristine checkout of the pinned source."""
    root = work.parents[1]
    if not (root / ".git").exists():
        raise BuildError("fnOS UI patches require the pinned Strata git checkout")
    # Earlier builds patch this checkout in place. Restore it first so a failed
    # run cannot leave an old half-patch behind and be mistaken for success.
    _git(["reset", "--hard", "--quiet", "HEAD"], cwd=root)
    marker = work / "src" / ".fnos-ui-patch"
    marker.unlink(missing_ok=True)
    try:
        applied = apply_fnos_ui_patches(work)
    except UIPatchError as exc:
        raise BuildError(str(exc)) from exc
    _write_lf(marker, f"{applied} patches applied this run\n")
    log(f"fnOS UI patches: {applied} applied to app/host/src")


def stage_build_ui(ctx: dict) -> None:
    work = ctx["source_dir"] / "app" / "host"
    if not (work / "package.json").exists():
        raise BuildError(f"app/host not found under {ctx['source_dir']}")
    npm = shutil.which("npm") or shutil.which("npm.cmd")
    node = shutil.which("node") or shutil.which("node.exe")
    if not npm or not node:
        raise BuildError("npm/node are required to build the UI "
                         "(install Node.js >= 24.12)")

    # esbuild 在 Windows 上清理 %TEMP% 临时文件时偶发 “Access is denied”
    # （ Defender 实时扫描/句柄占用），把 TMP 重定向到项目内目录可显著降低
    # 共享 %TEMP% 的竞争；失败时也可一键重跑。
    tmp_dir = BUILD_DIR / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["TMPDIR"] = env["TMP"] = env["TEMP"] = str(tmp_dir)

    lock = work / "package-lock.json"
    lock_sha = vr.sha256_file(lock)[:16] if lock.exists() else "none"
    marker = work / "node_modules" / ".fn-strata-lock"
    if (not ctx["force_download"] and marker.exists()
            and marker.read_text(encoding="utf-8").strip() == lock_sha):
        log("npm dependencies cached (package-lock unchanged)")
    else:
        log("npm ci (first build takes a few minutes)")
        proc = subprocess.run([npm, "ci", "--no-audit", "--no-fund"], cwd=work,
                              capture_output=True, text=True, errors="replace",
                              env=env)
        if proc.returncode != 0:
            sys.stderr.write(proc.stdout[-4000:] + proc.stderr[-4000:])
            raise BuildError("npm ci failed (see output above)")
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(lock_sha, encoding="utf-8")

    _patch_ui_for_fnos(work)
    log("typechecking fnOS-patched UI (tsc --noEmit)")
    proc = subprocess.run([npm, "run", "typecheck"], cwd=work,
                          capture_output=True, text=True, errors="replace",
                          env=env)
    if proc.returncode != 0:
        sys.stderr.write(proc.stdout[-4000:] + proc.stderr[-4000:])
        raise BuildError("UI typecheck failed after fnOS patches (see output above)")
    log("vite build --base=./ (official source + build-time fnOS patches)")
    proc = subprocess.run([npm, "run", "build", "--", "--base=./"], cwd=work,
                          capture_output=True, text=True, errors="replace",
                          env=env)
    if proc.returncode != 0:
        sys.stderr.write(proc.stdout[-4000:] + proc.stderr[-4000:])
        raise BuildError("vite build failed (see output above)")

    dist = work / "dist"
    index = dist / "index.html"
    if not index.exists():
        raise BuildError("vite build produced no dist/index.html")
    html = index.read_text(encoding="utf-8", errors="replace")
    if re.search(r'(?:src|href)="/assets/', html):
        raise BuildError("dist/index.html still has root-absolute /assets/ URLs — "
                         "the --base=./ flag did not take effect")
    # 硬编码在源码里的 /icons/*、/brand/*、/examples/*、音频等：经 DOM 加载，
    # 不走 fetch 补丁，网关前缀下必 404（图标不显示、按钮排版错乱）→ 相对化。
    nfix = _rewrite_root_absolute_assets(dist)
    log(f"UI assets: root-absolute asset URLs made relative in {nfix} file(s)")
    log(f"UI built: {dist} (relative asset URLs verified)")
    ctx["dist_dir"] = dist


# --------------------------------------------------------------------------
# Stage: assemble
# --------------------------------------------------------------------------


def _extract_node_binary(tar_path: Path, version: str, dest: Path) -> None:
    import tarfile
    member = f"node-v{version}-linux-x64/bin/node"
    with tarfile.open(tar_path, "r:gz") as tar:
        try:
            fh = tar.extractfile(member)
        except KeyError:
            raise BuildError(f"node archive has no {member}")
        if fh is None:
            raise BuildError(f"cannot read {member} from the node archive")
        dest.mkdir(parents=True, exist_ok=True)
        out = dest / "node"
        with open(out, "wb") as fh_out:
            shutil.copyfileobj(fh, fh_out)
    try:
        os.chmod(out, 0o755)  # Linux 构建路径直接生效；Windows 上由 pack 后的权限修正兜底
    except OSError:
        pass


def _extract_control(tar_path: Path, dest: Path) -> None:
    import tarfile
    tmp = dest.parent / "_control_tmp"
    if tmp.exists():
        shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    with tarfile.open(tar_path, "r:gz") as tar:
        tar.extractall(tmp, filter="data")
    # The archive root is the control directory (possibly wrapped in one folder).
    entries = [p for p in tmp.iterdir()]
    root = tmp
    if len(entries) == 1 and entries[0].is_dir():
        inner = entries[0]
        if (inner / "BUNDLE.json").exists() or (inner / "strata.py").exists():
            root = inner
    if not (root / "BUNDLE.json").exists() and not (root / "strata.py").exists():
        raise BuildError("control archive layout unexpected (no BUNDLE.json/strata.py)")
    if dest.exists():
        shutil.rmtree(dest)
    shutil.move(str(root), str(dest))
    shutil.rmtree(tmp, ignore_errors=True)


def _stub_payload() -> None:
    """Minimal fake payload for template/pack smoke tests (no UI build)."""
    host = PAYLOAD_DIR / "host"
    (host / "server").mkdir(parents=True, exist_ok=True)
    (host / "server" / "index.mjs").write_text(
        "// stub host for template/pack smoke testing\n", encoding="utf-8")
    (host / "dist").mkdir(parents=True, exist_ok=True)
    (host / "dist" / "index.html").write_text("<!doctype html><title>stub</title>",
                                              encoding="utf-8")
    (host / "package.json").write_text('{"name":"strata","version":"0.0.0"}',
                                       encoding="utf-8")
    node = PAYLOAD_DIR / "node"
    node.mkdir(parents=True, exist_ok=True)
    (node / "node").write_text("#!/bin/sh\necho stub-node\n", encoding="utf-8")
    control = PAYLOAD_DIR / "control"
    control.mkdir(parents=True, exist_ok=True)
    (control / "BUNDLE.json").write_text('{"version":"0.0.0"}', encoding="utf-8")
    (PAYLOAD_DIR / "payload-info.json").write_text(json.dumps({
        "strata_version": "0.0.0", "node_version": "stub",
        "control_version": "0.0.0", "stub": True}), encoding="utf-8")




def _vendor_trim_sdk() -> None:
    """把 @trimjs/web-app（fnOS 目录选择器 SDK）内置到 app/shim/vendor/。

    gateway 的 GET __fnos/sdk.js 把它包成经典脚本喂给面板；npm 不可用或
    下载失败时只警告——存储面板会退化为手工输入绝对路径。"""
    dest = FPK_ROOT / "app" / "shim" / "vendor" / "trim-sdk.js"
    try:
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            npm = "npm.cmd" if os.name == "nt" else "npm"  # Windows 上 npm 是 .cmd
            subprocess.run(
                [npm, "pack", TRIM_SDK_PACKAGE, "--pack-destination", str(tdp)],
                check=True, capture_output=True, timeout=300)
            tgz = next(tdp.glob("*.tgz"))
            with tarfile.open(tgz) as tf:
                member = tf.extractfile("package/dist/index.cjs")
                if member is None:
                    raise BuildError(f"{TRIM_SDK_PACKAGE} missing dist/index.cjs")
                body = member.read().decode("utf-8")
            dest.parent.mkdir(parents=True, exist_ok=True)
            _write_lf(dest, body)
        log(f"vendored trim sdk ({TRIM_SDK_PACKAGE}) -> "
            f"{dest.relative_to(REPO_ROOT)}")
    except Exception as e:  # noqa: BLE001 — SDK 缺失不阻断构建
        log(f"WARNING: trim sdk vendoring failed ({e}); "
            "storage panel will fall back to manual path input")


def stage_assemble(ctx: dict) -> None:
    if ctx.get("stub"):
        _stub_payload()
    elif not (ctx.get("source_dir") and ctx.get("dist_dir")):
        # 只有"重新组装 payload 所需的上游产物不在"时才要求旧 payload 已存在
        # （例如单独 --stage assemble 依赖之前跑过 fetch/build-ui）。
        if not PAYLOAD_DIR.exists() or not any(PAYLOAD_DIR.iterdir()):
            raise BuildError("payload missing; run fetch/verify/build-ui first")

    # Real payload assembly (skip in stub mode).
    if not ctx.get("stub"):
        # 全新 clone / CI 首次构建时 build/（含 payload/）还不存在：payload 正是
        # 下面这段从 source_dir/dist_dir 组装的，不能再要求它预先存在。
        PAYLOAD_DIR.mkdir(parents=True, exist_ok=True)
        host_src = ctx["source_dir"] / "app" / "host"
        for part in ("host", "node", "control"):
            target = PAYLOAD_DIR / part
            if target.exists():
                shutil.rmtree(target)
        # host: official server source + freshly built dist + package.json
        (PAYLOAD_DIR / "host").mkdir(parents=True)
        shutil.copytree(host_src / "server", PAYLOAD_DIR / "host" / "server")
        shutil.copytree(ctx["dist_dir"], PAYLOAD_DIR / "host" / "dist")
        shutil.copy2(host_src / "package.json", PAYLOAD_DIR / "host" / "package.json")
        log("payload: host (official server source + rebuilt dist)")
        # node: official linux-x64 binary
        _extract_node_binary(ctx["node_path"], ctx["node_version"],
                             PAYLOAD_DIR / "node")
        log(f"payload: node {ctx['node_version']} (linux-x64)")
        # control: official tarball
        _extract_control(ctx["control_path"], PAYLOAD_DIR / "control")
        log(f"payload: control {ctx['control_version']}")
        log("payload: harness (not included — agent sessions fall back "
            "to the direct path with a notice, by official design)")
        info = {
            "strata_version": ctx["version"],
            "node_version": ctx["node_version"],
            "control_version": ctx["control_version"],
            "source_commit": ctx.get("source_commit", "unknown"),
            "node_digest": ctx.get("node_digest", ""),
            "control_sha256": ctx.get("control_sha256", ""),
        }
        (PAYLOAD_DIR / "payload-info.json").write_text(
            json.dumps(info, indent=2), encoding="utf-8")

    info = ctx.get("payload_info") or json.loads(
        (PAYLOAD_DIR / "payload-info.json").read_text(encoding="utf-8"))
    ctx["payload_info"] = info

    if FPK_ROOT.exists():
        shutil.rmtree(FPK_ROOT)
    FPK_ROOT.mkdir(parents=True)
    shutil.copytree(TEMPLATE_DIR, FPK_ROOT, dirs_exist_ok=True)
    if not ctx.get("stub"):
        _install_official_icons(version_meta_dir(
            str(info.get("strata_version") or ctx.get("version") or "0.0.0")))
        _vendor_trim_sdk()

    strata_dir = FPK_ROOT / "app" / APPNAME
    strata_dir.mkdir(parents=True, exist_ok=True)
    for part in ("host", "node", "control"):
        src = PAYLOAD_DIR / part
        if src.exists():
            shutil.copytree(src, strata_dir / part, symlinks=True)
        else:
            raise BuildError(f"payload incomplete: missing {part}/")
    for required in ("host/server/index.mjs", "host/dist/index.html"):
        if not (strata_dir / required).exists():
            raise BuildError(f"payload incomplete: missing {required}")

    # Version: fnpack requires x.y.z[-r] with integer r.
    strata_version = str(info.get("strata_version") or ctx.get("version") or "0.0.0")
    rev = ctx["rev"]
    if re.fullmatch(r"\d+\.\d+\.\d+", strata_version):
        fpk_version = f"{strata_version}-{rev}" if rev > 0 else strata_version
    else:
        fpk_version = strata_version
        if rev != 1:
            log(f"WARNING: non-standard Strata version {strata_version!r}; "
                f"fpk revision {rev} not encoded (fnpack version rules)")
    manifest_path = FPK_ROOT / "manifest"
    text = manifest_path.read_text(encoding="utf-8").replace("\r\n", "\n")
    text = re.sub(r"(?m)^version=.*$", f"version={fpk_version}", text, count=1)
    changelog = ctx.get("changelog")
    if changelog:
        # manifest 是行式 kv：changelog 压成一行注入（模板里预置空 changelog=）。
        flat = " ".join(str(changelog).split())
        if re.search(r"(?m)^changelog=", text):
            text = re.sub(r"(?m)^changelog=.*$", f"changelog={flat}", text, count=1)
        else:
            text = text.rstrip("\n") + f"\nchangelog={flat}\n"
        ctx["fpk_changelog"] = flat
    _write_lf(manifest_path, text)
    ctx["fpk_version"] = fpk_version
    log(f"manifest version = {fpk_version}")

    provenance = [
        f"strata_version={strata_version}",
        f"control_version={info.get('control_version', 'unknown')}",
        f"node_version={info.get('node_version', 'unknown')}",
        f"source_commit={info.get('source_commit', 'unknown')}",
        f"control_sha256={info.get('control_sha256', 'unknown')}",
        f"node_sha256={info.get('node_digest', 'unknown')}",
        f"app_icon_sha256={vr.sha256_file(version_meta_dir(strata_version) / OFFICIAL_ICON_NAME)}",
        f"fpk_version={fpk_version}",
        f"built_at={time.strftime('%Y-%m-%d %H:%M:%S %z')}",
    ]
    _write_lf(strata_dir / "PAYLOAD-VERSION", "\n".join(provenance) + "\n")

    lines = ["# fn-strata build manifest", ""]
    for name, path in (("feed", version_meta_dir(strata_version) / "strata-feed.json"),
                       ("sha256sums", version_meta_dir(strata_version) / "SHA256SUMS.txt"),
                       ("control", ctx.get("control_path")),
                       ("node", ctx.get("node_path"))):
        if path and Path(path).exists():
            lines.append(f"{name}\t{Path(path).name}\tsha256={vr.sha256_file(path)}")
    lines += [""] + provenance
    _write_lf(BUILD_DIR / "MANIFEST.txt", "\n".join(lines) + "\n")
    log(f"assembled -> {FPK_ROOT.relative_to(REPO_ROOT)}")


# --------------------------------------------------------------------------
# Stage: pack (fnpack)
# --------------------------------------------------------------------------


def _fnpack_platform_key() -> str:
    system = platform.system().lower()
    machine = platform.machine().lower()
    if system == "windows":
        return "windows-amd64" if machine in ("amd64", "x86_64", "x64") else ""
    if system == "linux":
        return "linux-amd64" if machine in ("amd64", "x86_64") else (
            "linux-arm" if machine in ("aarch64", "arm64") else "")
    if system == "darwin":
        return "darwin-arm64" if machine == "arm64" else "darwin-amd64"
    return ""


def _fnpack_pin(ctx: dict) -> tuple[str, str]:
    fp = (ctx.get("pins", {}) or {}).get("fnpack", {}) or {}
    return (
        str(fp.get("version", "1.3.4")),
        str(fp.get("base_url", "https://static2.fnnas.com/fnpack")),
    )


def _managed_fnpack_path() -> Path:
    """Project-managed fnpack binary (never the host's possibly-old fnpack)."""
    name = "fnpack.exe" if os.name == "nt" else "fnpack"
    return Path(__file__).resolve().parent / "bin" / name


def _fnpack_help(fnpack: str) -> str:
    try:
        proc = subprocess.run([fnpack, "--help"], capture_output=True,
                              text=True, errors="replace")
    except OSError as exc:
        raise BuildError(f"cannot execute fnpack {fnpack}: {exc}") from exc
    if proc.returncode != 0:
        raise BuildError(f"cannot determine fnpack version: {fnpack} --help "
                         f"failed: {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout


def _parse_fnpack_version(help_text: str, fnpack: str) -> str:
    match = re.search(r"(?m)^Version\s+(\d+(?:\.\d+)+)\s*$", help_text)
    if not match:
        raise BuildError(f"cannot determine fnpack version from {fnpack} --help")
    return match.group(1)


def find_or_get_fnpack(ctx: dict) -> str:
    if ctx.get("fnpack"):
        return ctx["fnpack"]
    version, base = _fnpack_pin(ctx)
    local = _managed_fnpack_path()

    if ctx.get("signing"):
        # A host-installed fnpack may be older than pins.toml. Signed builds
        # must never silently use it: fnpack 1.3.3 signatures have been reported
        # rejected by fnOS 1.2.1202 even when hashes and RSA verify.
        if local.exists():
            try:
                installed = _parse_fnpack_version(_fnpack_help(str(local)), str(local))
            except BuildError:
                installed = None
            if installed == version:
                log(f"signed build: using managed fnpack {version}: {local}")
                return str(local)
            if ctx.get("no_download"):
                raise BuildError(
                    f"signed builds require fnpack {version} at {local}, but "
                    f"{'it is unreadable' if installed is None else 'the installed version is ' + installed}"
                    " and --no-download was given")
            log(f"signed build: replacing managed fnpack "
                f"{installed or 'unreadable'} with pinned {version}")
        if ctx.get("no_download"):
            raise BuildError(
                f"signed builds require managed fnpack {version} at {local}, "
                "but it is missing and --no-download was given; refusing to "
                "fall back to an unversioned fnpack from PATH")
        key = _fnpack_platform_key()
        if not key:
            raise BuildError(f"no fnpack build known for {platform.system()}/{platform.machine()}")
        url = f"{base}/fnpack-{version}-{key}"
        local.parent.mkdir(parents=True, exist_ok=True)
        log(f"signed build: downloading pinned fnpack {version}: {url}")
        http_get(url, local)
        if os.name != "nt":
            local.chmod(0o755)
        return str(local)

    on_path = shutil.which("fnpack") or shutil.which("fnpack.exe")
    if on_path:
        return on_path
    for candidate in (local.parent / "fnpack.exe", local.parent / "fnpack"):
        if candidate.exists():
            return str(candidate)
    key = _fnpack_platform_key()
    if not key:
        raise BuildError(f"no fnpack build known for {platform.system()}/{platform.machine()}")
    url = f"{base}/fnpack-{version}-{key}"
    local.parent.mkdir(parents=True, exist_ok=True)
    dest = local
    if not dest.exists():
        log(f"fnpack not found; downloading {url}")
        http_get(url, dest)
    if os.name != "nt":
        dest.chmod(0o755)
    log(f"using fnpack: {dest}")
    return str(dest)


def _control_source_modes(tar_path: Path | None) -> dict[str, int]:
    """Map control-archive member paths (relative to the control root) to modes."""
    if tar_path is None or not Path(tar_path).exists():
        return {}
    import tarfile
    modes: dict[str, int] = {}
    with tarfile.open(tar_path, "r:gz") as tar:
        members = tar.getmembers()
        # 与 _extract_control 相同的根探测：唯一顶层目录且含 BUNDLE.json/strata.py
        roots = {m.name.split("/")[0] for m in members if m.name}
        prefix = ""
        if len(roots) == 1:
            top = next(iter(roots))
            if any(m.name == f"{top}/BUNDLE.json" or m.name == f"{top}/strata.py"
                   for m in members):
                prefix = f"{top}/"
        for m in members:
            if not m.name.startswith(prefix) or m.name == prefix:
                continue
            rel = m.name[len(prefix):]
            modes[rel] = m.mode
    return modes


def _prepare_signed_staged_modes(control_src: Path | None) -> None:
    """Give fnpack correct POSIX modes so the signed archive never needs repair."""
    if os.name == "nt":
        raise BuildError("signed staging requires a POSIX filesystem")
    if control_src is None:
        raise BuildError("signed build needs the official Control archive to preserve executable modes")
    ctrl_modes = _control_source_modes(control_src)
    control_prefix = f"app/{APPNAME}/control/"
    for dirpath, _dirnames, filenames in os.walk(FPK_ROOT):
        os.chmod(dirpath, 0o755)
        for name in filenames:
            path = Path(dirpath) / name
            rel = path.relative_to(FPK_ROOT).as_posix()
            mode = 0o644
            if rel.startswith(("cmd/", "wizard/")) or rel == f"app/{APPNAME}/node/node":
                mode = 0o755
            elif rel.startswith(control_prefix):
                src_mode = ctrl_modes.get(rel[len(control_prefix):])
                if src_mode is not None and src_mode & 0o111:
                    mode = 0o755
            os.chmod(path, mode)


def _fix_fpk_permissions(fpk_path: Path, control_src: Path | None) -> None:
    """fnpack on Windows writes every file as 0666 (no exec bits). Rewrite the
    fpk's tar entries with correct modes: lifecycle scripts and the node binary
    become executable; control executables keep the modes from the official
    tarball; everything else is a plain 0644 file / 0755 directory.

    实现要点：复用原始 TarInfo 对象、只改 mode（保留 size/type/mtime/uid 等
    全部元数据），并沿用原包的 tar 格式——手工重建 TarInfo 极易丢字段
    （历史上就因漏掉 size 产出过空文件包）。"""
    import io
    import tarfile

    ctrl_modes = _control_source_modes(control_src)

    def inner_mode(name: str, member) -> int:
        if member.isdir():
            return 0o755
        if name == f"{APPNAME}/node/node":
            return 0o755
        if name.startswith(f"{APPNAME}/control/"):
            rel = name[len(f"{APPNAME}/control/"):]
            src = ctrl_modes.get(rel)
            if src is not None and (src & 0o111):
                return 0o755
            return 0o644
        return 0o644

    def outer_mode(name: str, member) -> int:
        if member.isdir():
            return 0o755
        if name.startswith(("cmd/", "wizard/")):
            return 0o755  # 生命周期脚本必须可执行
        return 0o644

    # 1) 读入整个 fpk（条目 + 数据），记录原 tar 格式。
    with tarfile.open(fpk_path, "r:gz") as outer:
        fmt = outer.format
        outer_entries = []
        app_bytes = None
        for m in outer.getmembers():
            data = None
            if m.isfile():
                fh = outer.extractfile(m)
                data = fh.read() if fh is not None else b""
            outer_entries.append((m, data))
            if m.name == "app.tgz" and data:
                app_bytes = data

    if app_bytes is None:
        raise BuildError("fpk contains no app.tgz — refusing to rewrite")

    # 2) 重写内层 app.tgz：复用成员 TarInfo，仅改 mode。
    new_app = io.BytesIO()
    with tarfile.open(fileobj=io.BytesIO(app_bytes), mode="r:gz") as inner_in:
        inner_fmt = inner_in.format
        with tarfile.open(fileobj=new_app, mode="w:gz", format=inner_fmt) as inner_out:
            for m in inner_in.getmembers():
                m.mode = inner_mode(m.name, m)
                if m.isfile():
                    fh = inner_in.extractfile(m)
                    if fh is None:
                        raise BuildError(f"cannot read app.tgz member {m.name}")
                    inner_out.addfile(m, fh)
                else:
                    inner_out.addfile(m)
    app_bytes = new_app.getvalue()

    # 3) fnpack 在 manifest 里写入 checksum = md5(app.tgz)，fnOS 安装时校验。
    #    app.tgz 被重写后必须同步更新 checksum，否则安装报“不是有效的 fpk”。
    import hashlib
    import re as _re
    new_checksum = hashlib.md5(app_bytes).hexdigest().encode()
    patched_manifest = False
    for i, (m, data) in enumerate(outer_entries):
        if m.name == "manifest" and data:
            patched, n = _re.subn(
                rb'(checksum\s*=\s*)([0-9a-f]{32})',
                rb'\g<1>' + new_checksum, data, count=1)
            if n != 1:
                raise BuildError("fpk manifest has no checksum field to update — "
                                 "unexpected fnpack output")
            outer_entries[i] = (m, patched)
            patched_manifest = True
    if not patched_manifest:
        raise BuildError("fpk has no manifest member — unexpected")

    # 4) 重写外层 fpk：复用条目 TarInfo，仅改 mode；app.tgz 用新字节。
    tmp_path = fpk_path.with_suffix(".fpk.fixtmp")
    with tarfile.open(tmp_path, "w:gz", format=fmt) as outer_out:
        for m, data in outer_entries:
            m.mode = outer_mode(m.name, m)
            if m.name == "app.tgz":
                data = app_bytes
                m.size = len(data)  # 重新压缩后字节数会变，必须同步 size
            if m.isfile():
                if data is None:
                    raise BuildError(f"fpk member {m.name} has no data")
                outer_out.addfile(m, io.BytesIO(data))
            else:
                outer_out.addfile(m)
    os.replace(tmp_path, fpk_path)
    log(f"permissions fixed: {fpk_path.name} "
        f"(cmd/wizard 0755, node+control execs 0755, files 0644, dirs 0755)")


def _verify_fpk(fpk_path: Path) -> None:
    """打包后完整性自检：防止“空文件包”一类回归（曾致 fnOS 报
    “不是有效的 fpk 安装包”）。"""
    import re as _re
    import tarfile
    with tarfile.open(fpk_path, "r:gz") as t:
        members = {m.name: m for m in t.getmembers()}
        for required in ("manifest", "cmd/main", "app.tgz", "config/privilege",
                         "config/resource", "ICON.PNG", "ICON_256.PNG"):
            if required not in members:
                raise BuildError(f"fpk integrity: missing {required}")
        for name in ("manifest", "cmd/main", "config/privilege"):
            if members[name].size <= 0:
                raise BuildError(f"fpk integrity: {name} is empty (size=0)")
        if members["cmd/main"].mode & 0o111 == 0:
            raise BuildError("fpk integrity: cmd/main is not executable")
        if members["app.tgz"].size < 50 * 1024 * 1024:
            raise BuildError(f"fpk integrity: app.tgz suspiciously small "
                             f"({members['app.tgz'].size} bytes)")
        fh = t.extractfile(members["app.tgz"])
        if fh is None:
            raise BuildError("fpk integrity: cannot read app.tgz")
        with tarfile.open(fileobj=fh, mode="r:gz") as inner:
            imembers = {m.name: m for m in inner.getmembers()}
            for required in (f"{APPNAME}/host/server/index.mjs",
                             f"{APPNAME}/host/dist/index.html",
                             f"{APPNAME}/node/node", "shim/gateway.mjs", "ui/config",
                             "config/strata.env.example", f"{APPNAME}/PAYLOAD-VERSION"):
                if required not in imembers:
                    raise BuildError(f"fpk integrity: app.tgz missing {required}")
            node = imembers[f"{APPNAME}/node/node"]
            if node.size < 40 * 1024 * 1024:
                raise BuildError(f"fpk integrity: node binary too small ({node.size})")
            if node.mode & 0o111 == 0:
                raise BuildError("fpk integrity: node binary is not executable")
            # PAYLOAD-VERSION 必须 LF（CR 会传染 STRATA_APP_VERSION → Control
            # 报 "'0.2.35\r' is not a version number"，下载列表/检查更新全废）。
            pv = inner.extractfile(imembers[f"{APPNAME}/PAYLOAD-VERSION"]).read()
            if b"\r" in pv:
                raise BuildError("fpk integrity: PAYLOAD-VERSION contains CR "
                                 "(CRLF) — cmd/main would export "
                                 "STRATA_APP_VERSION with a trailing \\r")
            if not _re.search(rb"(?m)^strata_version=\d+\.\d+\.\d+$", pv):
                raise BuildError("fpk integrity: PAYLOAD-VERSION strata_version "
                                 "missing or invalid")
    # 抽查真实内容：manifest 可解析 + checksum 与 app.tgz 一致（fnOS 安装校验）
    import hashlib
    import re as _re
    with tarfile.open(fpk_path, "r:gz") as t:
        fh = t.extractfile(t.getmember("manifest"))
        manifest_bytes = fh.read() if fh else b""
        app_md5 = hashlib.md5()
        fh2 = t.extractfile(t.getmember("app.tgz"))
        while True:
            chunk = fh2.read(1 << 20)
            if not chunk:
                break
            app_md5.update(chunk)
    if b"appname" not in manifest_bytes or APPNAME.encode() not in manifest_bytes:
        raise BuildError("fpk integrity: manifest content unexpected "
                         f"(appname {APPNAME} missing)")
    m = _re.search(rb'checksum\s*=\s*([0-9a-f]{32})', manifest_bytes)
    if not m:
        raise BuildError("fpk integrity: manifest has no checksum field")
    if m.group(1).decode() != app_md5.hexdigest():
        raise BuildError(f"fpk integrity: manifest checksum "
                         f"{m.group(1).decode()} != md5(app.tgz) {app_md5.hexdigest()} "
                         f"— fnOS would reject this package")
    log("fpk integrity check: OK (entries, sizes, exec bits, app.tgz members, "
        "checksum==md5(app.tgz))")


_NODE_VERIFY_SCRIPT = r"""
const fs = require("fs");
const crypto = require("crypto");
try {
  const input = JSON.parse(fs.readFileSync(0, "utf8"));
  const cert = new crypto.X509Certificate(
    Buffer.from(input.cert, "base64").toString("utf8"));
  let valid = false;
  try {
    valid = crypto.verify(
      "sha256",
      Buffer.from(input.message, "base64"),
      cert.publicKey,
      Buffer.from(input.signature, "base64"));
  } catch (_) {}
  process.stdout.write(JSON.stringify({
    fingerprint: cert.fingerprint256.replace(/:/g, "").toLowerCase(),
    valid,
  }));
} catch (err) {
  console.error(err && err.message ? err.message : String(err));
  process.exit(2);
}
"""


def _canonical_member_name(name: str) -> str:
    if (not name or name.startswith("/") or "\\" in name
            or posixpath.normpath(name) != name
            or name == ".." or name.startswith("../")):
        raise BuildError(f"signed fpk: unsafe or non-canonical member path {name!r}")
    return name


def _verify_rsa_sha256(cert_pem: bytes, expected_fingerprint: str,
                       message: bytes, signature: bytes) -> None:
    """Verify PKCS#1 v1.5 RSA-SHA256 with the public cert via Node's crypto."""
    node = shutil.which("node") or shutil.which("node.exe")
    if not node:
        raise BuildError("signed fpk: cannot verify RSA signature because node is not on PATH")
    payload = json.dumps({
        "cert": base64.b64encode(cert_pem).decode("ascii"),
        "message": base64.b64encode(message).decode("ascii"),
        "signature": base64.b64encode(signature).decode("ascii"),
    })
    proc = subprocess.run([node, "-e", _NODE_VERIFY_SCRIPT], input=payload,
                          capture_output=True, text=True, errors="replace")
    if proc.returncode != 0:
        raise BuildError("signed fpk: cannot verify RSA signature: "
                         + (proc.stderr.strip() or proc.stdout.strip()))
    try:
        result = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise BuildError("signed fpk: signature verifier returned invalid output") from exc
    if result.get("fingerprint") != expected_fingerprint:
        raise BuildError(
            "signed fpk: certificate DER SHA-256 does not match signature.json: "
            f"{result.get('fingerprint')} != {expected_fingerprint}")
    if result.get("valid") is not True:
        raise BuildError("signed fpk: RSA-SHA256 signature is INVALID")


def _verify_signed_fpk(fpk_path: Path, control_src: Path | None) -> None:
    """Read-only cryptographic and complete-coverage checks; never rewrite a signed fpk."""
    members: dict[str, tarfile.TarInfo]
    with tarfile.open(fpk_path, "r:gz") as outer:
        members = {}
        for member in outer.getmembers():
            name = _canonical_member_name(member.name)
            if name in members:
                raise BuildError(f"signed fpk: duplicate member {name!r}")
            if not (member.isfile() or member.isdir()):
                raise BuildError(f"signed fpk: unsupported member type for {name!r}")
            members[name] = member
        required = ("META-INF/signature.json", "META-INF/checksums.json", "META-INF/developer.crt")
        missing = [name for name in required if name not in members or members[name].size <= 0]
        if missing:
            raise BuildError("signed fpk is missing signing metadata: " + ", ".join(missing))
        meta_files = {name for name, member in members.items()
                      if member.isfile() and name.startswith("META-INF/")}
        unexpected_meta = sorted(meta_files - set(required))
        if unexpected_meta:
            raise BuildError("signed fpk has unexpected unsigned metadata: "
                             + ", ".join(unexpected_meta))
        for name, member in members.items():
            if name.startswith(("cmd/", "wizard/")) and member.isfile() and not member.mode & 0o111:
                raise BuildError(f"signed fpk: lifecycle script {name} is not executable")
        checksums_fh = outer.extractfile(members["META-INF/checksums.json"])
        checksums_raw = checksums_fh.read() if checksums_fh else b""
        try:
            checksums = json.loads(checksums_raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BuildError("signed fpk: META-INF/checksums.json is malformed") from exc
        if (not isinstance(checksums, dict)
                or type(checksums.get("version")) is not int
                or checksums.get("version") != 1
                or checksums.get("hash") != "sha256"):
            raise BuildError("signed fpk: unsupported checksums.json format")
        entries = checksums.get("files")
        if not isinstance(entries, list) or not entries:
            raise BuildError("signed fpk: META-INF/checksums.json has no files list")
        seen: set[str] = set()
        for entry in entries:
            if not isinstance(entry, dict):
                raise BuildError("signed fpk: unexpected checksum entry")
            raw_path = entry.get("path")
            expected = entry.get("sha256")
            if not isinstance(raw_path, str) or not isinstance(expected, str):
                raise BuildError("signed fpk: checksum entry lacks path or sha256")
            name = _canonical_member_name(raw_path.removeprefix("./"))
            if name in seen:
                raise BuildError(f"signed fpk: duplicate checksum entry for {name!r}")
            seen.add(name)
            if name.startswith("META-INF/"):
                raise BuildError(f"signed fpk: signing metadata must not be checksum-covered: {name}")
            member = members.get(name)
            if member is None or not member.isfile():
                raise BuildError(f"signed fpk: checksum entry points to missing file {raw_path}")
            fh = outer.extractfile(member)
            digest = hashlib.sha256()
            while True:
                block = fh.read(1 << 20) if fh is not None else b""
                if not block:
                    break
                digest.update(block)
            if digest.hexdigest().lower() != expected.lower():
                raise BuildError(f"signed fpk: checksum mismatch for {raw_path}")
        payload_files = {name for name, member in members.items()
                         if member.isfile() and not name.startswith("META-INF/")}
        missing_entries = sorted(payload_files - seen)
        extra_entries = sorted(seen - payload_files)
        if missing_entries or extra_entries:
            raise BuildError(
                "signed fpk: checksums.json must cover every payload file exactly once "
                f"(missing={missing_entries}, extra={extra_entries})")

        sig_fh = outer.extractfile(members["META-INF/signature.json"])
        try:
            sig = json.loads((sig_fh.read() if sig_fh else b"").decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BuildError("signed fpk: META-INF/signature.json is malformed") from exc
        if (not isinstance(sig, dict)
                or type(sig.get("version")) is not int
                or sig.get("version") != 1
                or sig.get("algorithm") != "RSA-SHA256"):
            raise BuildError("signed fpk: unsupported signature.json format")
        fingerprint = sig.get("certificate_sha256")
        signature_text = sig.get("signature")
        if (not isinstance(fingerprint, str)
                or not re.fullmatch(r"[0-9a-f]{64}", fingerprint)
                or not isinstance(signature_text, str)):
            raise BuildError("signed fpk: signature.json lacks a valid fingerprint or signature")
        try:
            signature = base64.b64decode(signature_text, validate=True)
        except ValueError as exc:
            raise BuildError("signed fpk: signature.json signature is not valid base64") from exc
        cert_fh = outer.extractfile(members["META-INF/developer.crt"])
        cert_pem = cert_fh.read() if cert_fh else b""
        signing_input = (FNPACK_SIGNATURE_DOMAIN
                         + fingerprint.encode("ascii") + b"\n" + checksums_raw)
        _verify_rsa_sha256(cert_pem, fingerprint, signing_input, signature)

        app_fh = outer.extractfile(members["app.tgz"])
        if app_fh is None:
            raise BuildError("signed fpk: cannot read app.tgz for mode checks")
        ctrl_modes = _control_source_modes(control_src)
        with tarfile.open(fileobj=app_fh, mode="r:gz") as inner:
            imembers = {m.name: m for m in inner.getmembers()}
            node = imembers.get(f"{APPNAME}/node/node")
            if node is None or not node.mode & 0o111:
                raise BuildError("signed fpk: packaged Node runtime is not executable")
            for name, member in imembers.items():
                if not name.startswith(f"{APPNAME}/control/") or not member.isfile():
                    continue
                src_mode = ctrl_modes.get(name[len(f"{APPNAME}/control/"):])
                if src_mode is not None and src_mode & 0o111 and not member.mode & 0o111:
                    raise BuildError(f"signed fpk: Control executable {name} lost its executable bit")
    log("signed fpk check: OK (certificate fingerprint, RSA-SHA256 signature, "
        "complete checksum coverage, executable modes)")


def _scan_fpk_files() -> dict[Path, tuple[float, int]]:
    """Snapshot every *.fpk under build/ and the repo root (mtime, size)."""
    out: dict[Path, tuple[float, int]] = {}
    for pattern_dir in (BUILD_DIR, REPO_ROOT):
        if not pattern_dir.exists():
            continue
        for p in pattern_dir.glob("*.fpk"):
            try:
                st = p.stat()
                out[p.resolve()] = (st.st_mtime, st.st_size)
            except OSError:
                pass
    return out


def _require_signed_fnpack(fnpack: str, expected_version: str) -> str:
    help_text = _fnpack_help(fnpack)
    version = _parse_fnpack_version(help_text, fnpack)
    if version != expected_version:
        raise BuildError(
            f"signed builds require fnpack {expected_version}, but {fnpack} "
            f"is version {version}; refusing to sign with an unpinned tool")
    proc = subprocess.run([fnpack, "build", "--help"], capture_output=True,
                          text=True, errors="replace")
    if proc.returncode != 0 or "--cert" not in proc.stdout or "--key" not in proc.stdout:
        raise BuildError("this fnpack does not support signing; install a version with --cert/--key")
    return version


def _record_signed_fnpack(fnpack: str, version: str) -> None:
    """Record the real signing tool outside the signed package."""
    binary = Path(fnpack).resolve()
    if not binary.is_file():
        raise BuildError(f"cannot record fnpack binary: {binary} is not a file")
    digest = vr.sha256_file(binary)
    manifest_path = BUILD_DIR / "MANIFEST.txt"
    lines = (manifest_path.read_text(encoding="utf-8").splitlines()
             if manifest_path.exists() else ["# fn-strata build manifest", ""])
    lines = [line for line in lines
             if not line.startswith(("fnpack_version=", "fnpack_sha256=", "fnpack_path="))]
    while lines and not lines[-1].strip():
        lines.pop()
    lines.extend([
        "",
        f"fnpack_version={version}",
        f"fnpack_sha256={digest}",
        f"fnpack_path={binary}",
    ])
    _write_lf(manifest_path, "\n".join(lines) + "\n")
    log(f"signing tool: fnpack {version} (sha256 {digest[:16]}...) at {binary}")


def stage_pack(ctx: dict) -> None:
    fnpack = find_or_get_fnpack(ctx)
    # fpk_version 通常由 assemble 设置；单独跑 --stage pack 时从 manifest 读取。
    if "fpk_version" not in ctx:
        manifest_path = FPK_ROOT / "manifest"
        m = re.search(r"(?m)^version=(\S+)\s*$",
                      manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else None
        if not m:
            raise BuildError("cannot determine fpk version (run assemble first)")
        ctx["fpk_version"] = m.group(1)

    signing = ctx.get("signing")
    if signing and os.name == "nt":
        raise BuildError("signed builds require Linux/POSIX; Windows keeps the unsigned --nosign path")
    fnpack_version = None
    if signing:
        expected, _base = _fnpack_pin(ctx)
        fnpack_version = _require_signed_fnpack(fnpack, expected)

    tmp_dir = BUILD_DIR / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["TMPDIR"] = env["TMP"] = env["TEMP"] = str(tmp_dir)
    control_src = ctx.get("control_path")
    if not control_src:
        matches = sorted(CACHE_DIR.glob("strata-control-*-linux-x86_64.tar.gz"))
        control_src = matches[-1] if matches else None
    control_src = Path(control_src) if control_src else None

    canonical = BUILD_DIR / f"{APPNAME}-{ctx['fpk_version']}.fpk"
    final = BUILD_DIR / (
        f"{APPNAME}-{ctx['fpk_version']}-signed.fpk" if signing else canonical.name)
    backup = canonical.with_name(canonical.name + ".unsigned-backup")
    if backup.exists():
        if canonical.exists():
            backup.unlink()
        else:
            os.replace(backup, canonical)

    if signing:
        _prepare_signed_staged_modes(control_src)
        final.unlink(missing_ok=True)

    saved_unsigned = False
    signed_ok = False
    try:
        if signing and canonical.exists():
            os.replace(canonical, backup)
            saved_unsigned = True
        before = _scan_fpk_files()
        if signing:
            if signing.get("mode") == "imported":
                log("running fnpack build with the imported developer certificate (signed)")
                cmd = [fnpack, "build", "--directory", str(FPK_ROOT)]
            else:
                log("running fnpack build with explicit certificate files (signed)")
                cmd = [fnpack, "build", "--key", signing["key"], "--cert", signing["cert"],
                       "--directory", str(FPK_ROOT)]
        else:
            log(f"running fnpack build --nosign --directory {FPK_ROOT}")
            cmd = [fnpack, "build", "--nosign", "--directory", str(FPK_ROOT)]
        proc = subprocess.run(
            cmd, cwd=str(REPO_ROOT), capture_output=True, text=True, errors="replace",
            env=env)
        sys.stdout.write(proc.stdout)
        sys.stderr.write(proc.stderr)
        if proc.returncode != 0:
            raise BuildError("fnpack build failed (see output above)")

        # 只认 fnpack 本次新建/改写的文件（避免被历史残留包遮蔽或误删）。
        after = _scan_fpk_files()
        fresh = {p: meta for p, meta in after.items() if before.get(p) != meta}
        if not fresh:
            raise BuildError("fnpack reported success but produced no new/changed .fpk")
        produced = max(fresh, key=lambda p: after[p][0])
        if produced.resolve() != final.resolve():
            final.unlink(missing_ok=True)
            shutil.move(str(produced), str(final))
        # 清理 fnpack 本次产生的其他重复文件（不动历史文件）。
        for p in fresh:
            if p.resolve() != final.resolve() and p.exists():
                p.unlink(missing_ok=True)
        size_mb = final.stat().st_size / 1e6
        log(f"built: {final.relative_to(REPO_ROOT)} ({size_mb:.1f} MB)")

        if signing:
            # 签名后只读检查。任何 tar/manifest 改写都会破坏签名，绝不调用权限修正。
            _verify_fpk(final)
            _verify_signed_fpk(final, control_src)
            _record_signed_fnpack(fnpack, fnpack_version)
            signed_ok = True
        else:
            # fnpack（尤其 Windows 版）把所有文件写成 0666、无可执行位：node 二进制、
            # 生命周期脚本、control 可执行文件会因此无法运行。打包后重写 tar 权限。
            _fix_fpk_permissions(final, control_src)
            _verify_fpk(final)
    finally:
        if signing and not signed_ok:
            final.unlink(missing_ok=True)
        if saved_unsigned and backup.exists():
            os.replace(backup, canonical)


# --------------------------------------------------------------------------
# Stage: smoke (local, optional)
# --------------------------------------------------------------------------


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _http_probe(url: str, timeout: int = 10) -> tuple[int, str]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except Exception:
        return 0, ""


def stage_smoke(ctx: dict) -> None:
    if ctx.get("stub"):
        log("smoke: skipped in stub mode (no real host)")
        return
    node = shutil.which("node") or shutil.which("node.exe")
    if not node:
        raise BuildError("node is required for the smoke test")
    host_root = FPK_ROOT / "app" / APPNAME / "host"
    shim = FPK_ROOT / "app" / "shim" / "gateway.mjs"
    if not (host_root / "server" / "index.mjs").exists() or not shim.exists():
        raise BuildError("smoke needs the assembled fpk-root (run after assemble)")

    # PAYLOAD-VERSION 必须 LF，否则 cmd/main 的 STRATA_APP_VERSION 带 \r，
    # Control 会把 "0.2.35\r" 判成非法版本（update --check 全挂）。
    pv_path = host_root.parent / "PAYLOAD-VERSION"
    if not pv_path.exists():
        raise BuildError("smoke: PAYLOAD-VERSION missing")
    pv = pv_path.read_bytes()
    if b"\r" in pv:
        raise BuildError("smoke: PAYLOAD-VERSION has CR (CRLF) — cmd/main would "
                         "export STRATA_APP_VERSION with a trailing \\r")
    m = re.search(rb"(?m)^strata_version=([0-9]+\.[0-9]+\.[0-9]+)$", pv)
    if not m:
        raise BuildError("smoke: PAYLOAD-VERSION strata_version missing/invalid")
    log(f"  PAYLOAD-VERSION clean: strata_version={m.group(1).decode()} (LF)")

    smoke_home = CACHE_DIR / "smoke-home"
    if smoke_home.exists():
        shutil.rmtree(smoke_home, ignore_errors=True)
    smoke_home.mkdir(parents=True)
    smoke_etc = smoke_home / "etc"
    smoke_var = smoke_home / "var"
    smoke_tmp = smoke_home / "tmp"
    for _d in (smoke_etc, smoke_var, smoke_tmp):
        _d.mkdir(parents=True, exist_ok=True)
    port = _free_port()
    shim_port = _free_port()

    env = dict(os.environ)
    env.update({
        "HOME": str(smoke_home),
        "XDG_STATE_HOME": str(smoke_home / "state"),
        "XDG_CACHE_HOME": str(smoke_home / "cache"),
        "XDG_DATA_HOME": str(smoke_home / "data"),
        "STRATA_WORKSPACE": str(smoke_home / "workspace"),
        "STRATA_PORT": str(port),
        "STRATA_BIND": "127.0.0.1",
        "STRATA_CONTROL_DIR": str(host_root.parent / "control"),
        # 隔离网关的配置/状态目录，避免 smoke 写到系统临时目录残留或读到旧状态
        "TRIM_PKGETC": str(smoke_etc),
        "TRIM_PKGVAR": str(smoke_var),
        "TRIM_PKGTMP": str(smoke_tmp),
        # 避免宿主环境里设置的更新源影响 smoke 的默认值断言
        "STRATA_FNOS_UPDATE_FEED": "",
    })
    log(f"smoke: booting host on 127.0.0.1:{port} (no engine; UI/API surface only)")
    host_proc = subprocess.Popen(
        [node, str(host_root / "server" / "index.mjs"),
         "--dist", str(host_root / "dist")],
        cwd=str(host_root), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    failures: list[str] = []
    try:
        ready = False
        for _ in range(30):
            time.sleep(1)
            status, body = _http_probe(f"http://127.0.0.1:{port}/")
            if status == 200:
                ready = True
                break
            if host_proc.poll() is not None:
                break
        if not ready:
            out = ""
            if host_proc.stdout:
                try:
                    out = host_proc.stdout.read()
                except Exception:
                    pass
            failures.append(f"host did not serve / on :{port} (exit={host_proc.poll()})\n{out[-2000:]}")
        else:
            log("  host serves / (200)")
            if './assets/' not in body and 'href="/assets/' in body:
                failures.append("served index.html has root-absolute asset URLs")
            status, body2 = _http_probe(f"http://127.0.0.1:{port}/api/native")
            log(f"  GET /api/native -> {status}")
            if status not in (200, 401):
                failures.append(f"/api/native returned {status}")

        log(f"smoke: booting gateway shim (tcp :{shim_port} -> :{port})")
        shim_proc = subprocess.Popen(
            [node, str(shim), "--tcp", str(shim_port),
             "--target", f"127.0.0.1:{port}", "--prefix", GATEWAY_PREFIX],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            shim_ready = False
            for _ in range(15):
                time.sleep(0.5)
                try:
                    with socket.create_connection(("127.0.0.1", shim_port), timeout=1):
                        shim_ready = True
                        break
                except OSError:
                    pass
            if not shim_ready:
                failures.append("shim did not listen")
            else:
                # 无尾斜杠的精确前缀必须 302 到目录形式（否则相对资源 404 → 黑屏）
                import http.client
                conn = http.client.HTTPConnection("127.0.0.1", shim_port, timeout=5)
                conn.request("GET", GATEWAY_PREFIX)
                r = conn.getresponse()
                loc = r.getheader("location", "")
                r.read()
                conn.close()
                if not (r.status == 302 and loc == GATEWAY_PREFIX + "/"):
                    failures.append(f"prefix without trailing slash: expected 302 -> "
                                    f"{GATEWAY_PREFIX}/, got {r.status} location={loc!r}")
                else:
                    log(f"  GET {GATEWAY_PREFIX} (no slash) -> 302 {loc} OK")
                status, body = _http_probe(
                    f"http://127.0.0.1:{shim_port}{GATEWAY_PREFIX}/")
                log(f"  GET {GATEWAY_PREFIX}/ via shim -> {status}")
                if status != 200:
                    failures.append(f"shim proxy of {GATEWAY_PREFIX}/ returned {status}")
                else:
                    if "__STRATA_HOST__" not in body:
                        failures.append("shim did not inject the __STRATA_HOST__ adapter")
                    if 'name="strata-token"' not in body:
                        failures.append("host token meta missing from served page "
                                        "(mayHaveToken injection broken)")
                    if "x-strata-token" not in body:
                        failures.append("adapter token logic missing from served page")
                status, body = _http_probe(
                    f"http://127.0.0.1:{shim_port}{GATEWAY_PREFIX}/api/native")
                log(f"  GET {GATEWAY_PREFIX}/api/native via shim -> {status}")
                if status not in (200, 401):
                    failures.append(f"shim proxy of /api/native returned {status}")

                # --- token 链路回归（用户故障：网关下 /api 变更一律 403 bad-token）---
                import http.client
                import re as _re

                def _raw(method, path, headers=None, body=None):
                    c = http.client.HTTPConnection("127.0.0.1", shim_port, timeout=5)
                    c.request(method, path, body=body, headers=headers or {})
                    r = c.getresponse()
                    b = r.read().decode("utf-8", "replace")
                    st = r.status
                    c.close()
                    return st, b

                # 1) 带 Sec-Fetch-Site: cross-site（无 Origin）的导航：shim 必须剥掉它，
                #    否则 host mayHaveToken=false、不注入 token meta（UI 读不到 token）。
                st, b = _raw("GET", GATEWAY_PREFIX + "/",
                             {"Sec-Fetch-Site": "cross-site", "Accept": "text/html"})
                if 'name="strata-token"' not in b:
                    failures.append("navigation with Sec-Fetch-Site:cross-site lost the "
                                    "token meta (shim did not strip sec-fetch-site)")
                else:
                    log("  GET (Sec-Fetch-Site:cross-site) -> token meta present OK")

                # 2) 提取 token 验证守卫：带正确 token 的 /api 变更不再 403 bad-token，
                #    缺 token 的仍 403。用不存在的路径避免副作用（404 vs 403 区分）。
                m = _re.search(r'name="strata-token" content="([0-9a-f]{64})"', b)
                if not m:
                    failures.append("could not extract token meta for guard test")
                else:
                    tok = m.group(1)
                    probe_path = GATEWAY_PREFIX + "/api/__smoke_guard_probe"
                    st_ok, _ = _raw("POST", probe_path,
                                    {"Origin": "http://127.0.0.1", "x-strata-token": tok})
                    st_no, _ = _raw("POST", probe_path, {"Origin": "http://127.0.0.1"})
                    if st_ok == 403:
                        failures.append("valid token still rejected with 403 "
                                        "(guard/shim token path broken)")
                    if st_no != 403:
                        failures.append(f"missing token expected 403 bad-token, got {st_no}")
                    if st_ok != 403 and st_no == 403:
                        log(f"  guard: valid token -> {st_ok} (passed), missing -> 403 OK")

                # --- fnOS 面板路由（__fnos）：更新检查 / 存储信息 / widget / SDK ---
                GITHUB_FEED = ("https://github.com/pluto097/fn-strata/releases/"
                               "latest/download/fn-strata-update.json")
                st, b = _raw("GET", GATEWAY_PREFIX + "/__fnos/update")
                if st != 200:
                    failures.append(f"GET __fnos/update -> {st}")
                else:
                    try:
                        jd = json.loads(b)
                    except ValueError:
                        jd = {}
                        failures.append("__fnos/update did not return JSON")
                    if "current" not in jd and "feedError" not in jd:
                        failures.append("__fnos/update payload missing current/feedError")
                    if (not isinstance(jd.get("source"), dict)
                            or jd.get("defaultFeedUrl") != GITHUB_FEED):
                        failures.append("__fnos/update payload missing source/defaultFeedUrl")
                    log(f"  GET __fnos/update -> 200 (latest={jd.get('latest')}, "
                        f"feedError={jd.get('feedError')})")
                # --- 自定义更新源：非法拒绝 / 镜像 / 恢复默认 ---
                def _post_json(path, obj):
                    return _raw("POST", path,
                                {"content-type": "application/json"},
                                json.dumps(obj))
                st, b = _post_json(GATEWAY_PREFIX + "/__fnos/update/source",
                                   {"source": "javascript:alert(1)"})
                if st != 400:
                    failures.append(f"update/source invalid url expected 400, got {st}")
                else:
                    log("  POST __fnos/update/source (invalid) -> 400 OK")
                mirror = "http://127.0.0.1:1"
                want = mirror + "/pluto097/fn-strata/releases/latest/download/fn-strata-update.json"
                st, b = _post_json(GATEWAY_PREFIX + "/__fnos/update/source",
                                   {"source": mirror})
                if st != 200:
                    failures.append(f"update/source set mirror -> {st}")
                else:
                    sj = {}
                    try:
                        sj = json.loads(b)
                    except ValueError:
                        pass
                    if not sj.get("ok") or sj.get("feedUrl") != want:
                        failures.append(f"update/source mirror feedUrl wrong: {sj.get('feedUrl')!r}")
                    else:
                        log("  POST __fnos/update/source (mirror) -> feedUrl OK")
                st, b = _raw("GET", GATEWAY_PREFIX + "/__fnos/update")
                uj = {}
                try:
                    uj = json.loads(b)
                except ValueError:
                    pass
                if st != 200 or uj.get("feedUrl") != want:
                    failures.append(f"GET __fnos/update did not use custom feedUrl: {uj.get('feedUrl')!r}")
                else:
                    log("  GET __fnos/update uses custom mirror feedUrl OK")
                st, b = _post_json(GATEWAY_PREFIX + "/__fnos/update/source", {"source": ""})
                sj = {}
                try:
                    sj = json.loads(b)
                except ValueError:
                    pass
                if st != 200 or sj.get("feedUrl") != GITHUB_FEED:
                    failures.append(f"update/source reset did not return default feedUrl: {sj.get('feedUrl')!r}")
                else:
                    log("  POST __fnos/update/source (reset) -> default GitHub feedUrl OK")
                st, _ = _raw("GET", GATEWAY_PREFIX + "/__fnos/storage")
                if st != 200:
                    failures.append(f"GET __fnos/storage -> {st}")
                else:
                    log("  GET __fnos/storage -> 200 OK")

                # --- 回归：只带 restart 的 POST storage 不能被「没有要写入的目录」400 挡 ---
                st, b = _post_json(GATEWAY_PREFIX + "/__fnos/storage", {"restart": True})
                if st != 200:
                    failures.append(f"storage restart-only expected 200, got {st}: {b[:160]}")
                else:
                    log("  POST __fnos/storage {restart:true} -> 200 OK (restart-only)")

                # --- 下载目录：未设置时拒绝下载 / 设置 / 读出 / 非法拒绝 / 清空 ---
                st, b = _post_json(GATEWAY_PREFIX + "/__fnos/update/download",
                                   {"url": "http://127.0.0.1:1/x.fpk"})
                if st != 409 or "no_download_dir" not in b:
                    failures.append(f"update/download without downloadDir expected 409 no_download_dir, got {st}")
                else:
                    log("  POST __fnos/update/download (no dir) -> 409 no_download_dir OK")
                dl_dir = str(smoke_tmp / "downloads")
                st, b = _post_json(GATEWAY_PREFIX + "/__fnos/update/download-dir", {"dir": dl_dir})
                if st != 200:
                    failures.append(f"update/download-dir set -> {st}: {b[:160]}")
                else:
                    log("  POST __fnos/update/download-dir -> 200 OK")
                st, b = _raw("GET", GATEWAY_PREFIX + "/__fnos/storage")
                try:
                    stj = json.loads(b)
                except ValueError:
                    stj = {}
                if st != 200 or stj.get("downloadDir") != dl_dir:
                    failures.append(f"storage did not show configured downloadDir: {stj.get('downloadDir')!r}")
                else:
                    log("  GET __fnos/storage shows downloadDir OK")
                st, b = _post_json(GATEWAY_PREFIX + "/__fnos/update/download-dir",
                                   {"dir": "relative/path"})
                if st != 400:
                    failures.append(f"update/download-dir relative expected 400, got {st}")
                else:
                    log("  POST __fnos/update/download-dir (relative) -> 400 OK")
                st, b = _post_json(GATEWAY_PREFIX + "/__fnos/update/download-dir", {"dir": ""})
                try:
                    dj = json.loads(b)
                except ValueError:
                    dj = {}
                if st != 200 or dj.get("downloadDir") != "":
                    failures.append(f"update/download-dir clear -> {st}")
                else:
                    log("  POST __fnos/update/download-dir (clear) -> 200 OK")

                st, b = _raw("GET", GATEWAY_PREFIX + "/__fnos/update")
                try:
                    uj = json.loads(b)
                except ValueError:
                    uj = {}
                if uj.get("releasesUrl") != "https://github.com/pluto097/fn-strata/releases":
                    failures.append(f"update releasesUrl missing: {uj.get('releasesUrl')!r}")
                else:
                    log("  GET __fnos/update releasesUrl OK")
                st, b = _post_json(GATEWAY_PREFIX + "/__fnos/update/install", {})
                if st == 404:
                    failures.append("legacy POST __fnos/update/install should stay reachable")
                else:
                    log(f"  POST __fnos/update/install (legacy) -> {st} (reachable)")
                st, b = _raw("GET", GATEWAY_PREFIX + "/__fnos/widget.js")
                if st != 200 or "data-fnos-menu-item" not in b or "nav__more" not in b:
                    failures.append(f"GET __fnos/widget.js -> {st} (widget missing menu integration?)")
                elif "fnos-legacy-hidden" in b:
                    failures.append("widget still hides the official Update panel (v9 restore incomplete)")
                else:
                    log("  GET __fnos/widget.js -> 200 OK")
                st, _ = _raw("GET", GATEWAY_PREFIX + "/__fnos/sdk.js")
                if st not in (200, 404):
                    failures.append(f"GET __fnos/sdk.js -> {st}")
                else:
                    log(f"  GET __fnos/sdk.js -> {st} "
                        f"({'vendored' if st == 200 else 'not vendored (ok)'})")
                st, b = _raw("GET", GATEWAY_PREFIX + "/__fnos/pick.js")
                if st != 200 or "__FNOS_PICK_DIR__" not in b or "pickUserFile" not in b:
                    failures.append(f"GET __fnos/pick.js -> {st} (picker bridge missing?)")
                else:
                    log("  GET __fnos/pick.js -> 200 OK (__FNOS_PICK_DIR__ present)")
                # NAS ls/read 往返（聊天「添加文件夹」）：建已知文件、列目录、读回内容。
                fnos_ls_dir = smoke_tmp / "fnos-ls"
                fnos_ls_dir.mkdir(parents=True, exist_ok=True)
                (fnos_ls_dir / "hello.txt").write_bytes(b"strata smoke\n")
                ls_q = str(fnos_ls_dir).replace("\\", "/")
                st, b = _raw("GET", GATEWAY_PREFIX + f"/__fnos/ls?dir={ls_q}")
                try:
                    lsj = json.loads(b)
                except ValueError:
                    lsj = {}
                names = [e.get("name") for e in lsj.get("entries", [])]
                if st != 200 or "hello.txt" not in names:
                    failures.append(f"GET __fnos/ls -> {st} entries={names}")
                else:
                    log("  GET __fnos/ls -> 200, hello.txt listed OK")
                st, b = _raw("GET", GATEWAY_PREFIX + f"/__fnos/read?file={ls_q}/hello.txt")
                if st != 200 or b != "strata smoke\n":
                    failures.append(f"GET __fnos/read -> {st} body={b!r}")
                else:
                    log("  GET __fnos/read -> 200, content OK")
                st, _ = _raw("GET", GATEWAY_PREFIX + "/__fnos/ls?dir=relative")
                if st != 400:
                    failures.append(f"ls relative expected 400, got {st}")
                else:
                    log("  GET __fnos/ls (relative) -> 400 OK")
                st, _ = _raw("GET", GATEWAY_PREFIX + "/__fnos/ls?dir=/nonexistent-smoke-dir")
                if st != 404:
                    failures.append(f"ls missing expected 404, got {st}")
                else:
                    log("  GET __fnos/ls (missing) -> 404 OK")
                st, _ = _raw("GET", GATEWAY_PREFIX + "/__fnos/read?file=/nonexistent-smoke-file")
                if st != 404:
                    failures.append(f"read missing expected 404, got {st}")
                else:
                    log("  GET __fnos/read (missing) -> 404 OK")
                st, b = _raw("GET", GATEWAY_PREFIX + "/")
                if "__fnos/widget.js" not in b or "__FNOS_PREFIX__" not in b or "__fnos/pick.js" not in b:
                    failures.append("served page missing widget/pick tag / __FNOS_PREFIX__")
                else:
                    log("  page injection: widget + pick tag + __FNOS_PREFIX__ OK")
        finally:
            if shim_proc.poll() is None:
                shim_proc.terminate()
                try:
                    shim_proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    shim_proc.kill()
    finally:
        if host_proc.poll() is None:
            host_proc.terminate()
            try:
                host_proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                host_proc.kill()

    if failures:
        for f in failures:
            print(f"[smoke] FAIL: {f}", file=sys.stderr)
        raise BuildError("smoke test failed")
    log("smoke: all checks passed")


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    global args
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", help="Strata version to build "
                        "(default: pins.toml or latest)")
    parser.add_argument("--rev", type=int, help="fpk revision (fpk version = "
                        "<strata>-<rev>; default: pins.toml fpk.rev or 1)")
    parser.add_argument("--stage", action="append",
                        choices=["fetch", "verify", "build-ui", "assemble",
                                 "pack", "smoke"],
                        help="stage to run (repeatable; default: all but smoke)")
    parser.add_argument("--smoke", action="store_true",
                        help="also run the local smoke test (host + shim)")
    parser.add_argument("--cache", help=f"download cache dir (default: {CACHE_DIR})")
    parser.add_argument("--fnpack", help="path to the fnpack executable")
    parser.add_argument("--sign", action="store_true",
                        help="sign with the certificate imported by 'fnpack cert import' "
                             "(Linux/POSIX only; default and cloud builds stay unsigned)")
    parser.add_argument("--cert", metavar="CRT",
                        help="explicit fnOS developer certificate (.crt); requires --key and Linux")
    parser.add_argument("--key", metavar="KEY",
                        help="private key matching --cert (.key); never uploaded")
    parser.add_argument("--no-feed-verify", action="store_true",
                        help="skip the strata-feed.json Ed25519 check (not recommended)")
    parser.add_argument("--force-download", action="store_true",
                        help="re-download / re-clone even when cached")
    parser.add_argument("--no-download", action="store_true",
                        help="never download; fail if something is missing")
    parser.add_argument("--stub-payload", action="store_true",
                        help="TEST ONLY: fake payload to smoke-test the template "
                        "and fnpack steps without building the UI")
    parser.add_argument("--changelog",
                        help="path to a changelog file (markdown/plain); flattened "
                        "to one line and injected into the manifest changelog= field")
    args = parser.parse_args(argv)
    if args.sign and (args.cert or args.key):
        parser.error("--sign uses the imported certificate; do not combine it with --cert/--key")
    if bool(args.cert) != bool(args.key):
        parser.error("--cert and --key must be provided together")
    signing = None
    if args.sign or args.cert:
        try:
            signing = (prepare_signing(imported=True) if args.sign
                       else prepare_signing(args.cert, args.key))
        except BuildError as exc:
            print(f"\nERROR: {exc}", file=sys.stderr)
            return 1

    pins = load_pins()
    ctx: dict = {
        "pins": pins,
        "fnpack": args.fnpack,
        "signing": signing,
        "no_feed_verify": args.no_feed_verify,
        "force_download": args.force_download,
        "no_download": args.no_download,
        "stub": args.stub_payload,
        "changelog": (Path(args.changelog).read_text(encoding="utf-8")
                      if args.changelog else ""),
    }

    if args.stub_payload:
        stages = ["assemble", "pack"]
        ctx["version"] = "0.0.0"
        ctx["rev"] = effective_rev(pins, ctx["version"], args.rev)
    else:
        stages = args.stage or ["fetch", "verify", "build-ui", "assemble", "pack"]
        ctx["version"] = resolve_version(pins, args)
        ctx["rev"] = effective_rev(pins, ctx["version"], args.rev)
        log(f"Strata version: {ctx['version']}")
        log("fpk version: " + (f"{ctx['version']}-{ctx['rev']}"
                               if ctx["rev"] > 0 else ctx["version"]))

    try:
        if "fetch" in stages:
            if args.no_download:
                raise BuildError("--no-download given but the fetch stage needs downloads")
            stage_fetch(ctx)
        if "verify" in stages:
            stage_verify(ctx)
        if "build-ui" in stages:
            stage_build_ui(ctx)
        if "assemble" in stages:
            stage_assemble(ctx)
        if "pack" in stages:
            stage_pack(ctx)
        if "smoke" in stages or args.smoke:
            stage_smoke(ctx)
    except BuildError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        return 1
    log("done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
