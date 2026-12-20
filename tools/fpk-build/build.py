#!/usr/bin/env python3
"""Strata -> fnOS fpk build pipeline (Python stdlib only).

Stages (run in order with ``--stage all``, the default):

  fetch     download official release artifacts (AppImage, feed, sums, keys)
  verify    SHA-256 against SHA256SUMS.txt + Ed25519 check of strata-feed.json
  extract   unpack the AppImage (Linux/WSL) into build/payload/
  assemble  merge fpk-template + payload into build/fpk-root/
  pack      run ``fnpack build --nosign`` and collect the .fpk

Examples::

  python tools/fpk-build/build.py                    # latest Strata release
  python tools/fpk-build/build.py --version 0.2.35  # pinned version
  python tools/fpk-build/build.py --stage fetch --stage verify
  python tools/fpk-build/build.py --stub-payload    # template/pack smoke test
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import tomllib
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify_release as vr  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_DIR = REPO_ROOT / "fpk-template"
BUILD_DIR = REPO_ROOT / "build"
CACHE_DIR = BUILD_DIR / "cache"
PAYLOAD_DIR = BUILD_DIR / "payload"
FPK_ROOT = BUILD_DIR / "fpk-root"
FPX_ROOT = FPK_ROOT  # alias (historical name)
USER_AGENT = "fn-strata-build/1.0 (+https://github.com/pluto097/fn-strata)"


class BuildError(RuntimeError):
    pass


def log(msg: str) -> None:
    print(f"[build] {msg}", flush=True)


# --------------------------------------------------------------------------
# HTTP helpers
# --------------------------------------------------------------------------


def http_get(url: str, dest: Path | None = None, timeout: int = 120) -> bytes:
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


# --------------------------------------------------------------------------
# Pins and version resolution
# --------------------------------------------------------------------------


def load_pins() -> dict:
    pins_path = Path(__file__).resolve().parent / "pins.toml"
    if pins_path.exists():
        with open(pins_path, "rb") as fh:
            return tomllib.load(fh)
    return {}


def release_url(version: str | None, filename: str) -> str:
    repo = "https://github.com/Niko1221/Strata"
    if version:
        return f"{repo}/releases/download/v{version}/{filename}"
    return f"{repo}/releases/latest/download/{filename}"


def resolve_version(pins: dict, args) -> tuple[str | None, dict]:
    """Return (version_or_None, latest_json_dict). version None means 'latest'."""
    if args.version:
        return args.version, {}
    pinned = str(pins.get("strata", {}).get("version", "") or "").strip()
    if pinned:
        return pinned, {}
    # Track latest: read the official latest.json (no GitHub API needed).
    latest_path = CACHE_DIR / "meta" / "latest.json"
    if latest_path.exists() and not args.no_download:
        try:
            latest_path.unlink()
        except OSError:
            pass
    if latest_path.exists():
        data = json.loads(latest_path.read_text(encoding="utf-8"))
    else:
        raw = http_get(release_url(None, "latest.json"))
        latest_path.parent.mkdir(parents=True, exist_ok=True)
        latest_path.write_bytes(raw)
        data = json.loads(raw.decode("utf-8"))
    version = str(data.get("version", "")).strip()
    if not version:
        raise BuildError("could not resolve the latest Strata version from latest.json")
    return version, data


# --------------------------------------------------------------------------
# Stage: fetch
# --------------------------------------------------------------------------


def stage_fetch(ctx: dict) -> None:
    version = ctx["version"]
    meta = CACHE_DIR / "meta"
    meta.mkdir(parents=True, exist_ok=True)

    plan: list[tuple[str, str, Path]] = []  # (name, url, dest)
    plan.append(("SHA256SUMS.txt", release_url(version, "SHA256SUMS.txt"),
                 meta / "SHA256SUMS.txt"))
    plan.append(("strata-feed.json", release_url(version, "strata-feed.json"),
                 meta / "strata-feed.json"))
    plan.append(("strata-feed.json.sig", release_url(version, "strata-feed.json.sig"),
                 meta / "strata-feed.json.sig"))
    keys_url = (f"https://raw.githubusercontent.com/Niko1221/Strata/"
                f"refs/tags/v{version}/terminal/strata_control/update_keys.json")
    plan.append(("update_keys.json", keys_url, meta / "update_keys.json"))

    appimage_name = ctx.get("appimage_name") or f"Strata-{version}-linux-x86_64.AppImage"
    appimage_url = ctx.get("appimage_url") or release_url(version, appimage_name)
    plan.append((appimage_name, appimage_url, CACHE_DIR / appimage_name))

    for name, url, dest in plan:
        if dest.exists() and not args.force_download:
            log(f"cached: {dest.relative_to(REPO_ROOT)}")
            continue
        log(f"download {name}")
        t0 = time.time()
        http_get(url, dest)
        log(f"  done in {time.time() - t0:.1f}s -> {dest.relative_to(REPO_ROOT)}")
    ctx["appimage_path"] = CACHE_DIR / appimage_name
    ctx["appimage_name"] = appimage_name


# --------------------------------------------------------------------------
# Stage: verify
# --------------------------------------------------------------------------


def stage_verify(ctx: dict) -> None:
    meta = CACHE_DIR / "meta"
    sums_path = meta / "SHA256SUMS.txt"
    if not sums_path.exists():
        raise BuildError("SHA256SUMS.txt missing; run the fetch stage first")
    sums = vr.parse_sha256sums(sums_path.read_text(encoding="utf-8", errors="replace"))

    appimage = ctx["appimage_path"]
    name = ctx["appimage_name"]
    if name not in sums:
        raise BuildError(f"{name} not listed in SHA256SUMS.txt")
    expected = sums[name]
    log(f"sha256 {name}")
    if not vr.verify_sha256(appimage, expected):
        actual = vr.sha256_file(appimage)
        raise BuildError(f"SHA-256 mismatch for {name}: expected {expected}, got {actual}")
    log(f"  OK ({expected})")

    # Cross-check against latest.json when we have it (tracks the updater feed).
    latest_path = meta / "latest.json"
    if latest_path.exists():
        try:
            data = json.loads(latest_path.read_text(encoding="utf-8"))
            plat = data.get("platforms", {}).get("linux-x86_64", {})
            if plat.get("sha256") and plat["sha256"] != expected:
                raise BuildError("latest.json sha256 disagrees with SHA256SUMS.txt")
            if plat.get("size"):
                actual_size = appimage.stat().st_size
                if actual_size != plat["size"]:
                    raise BuildError(
                        f"size mismatch for {name}: latest.json says {plat['size']}, "
                        f"file is {actual_size}")
            log("  latest.json cross-check OK")
        except BuildError:
            raise
        except Exception as exc:  # malformed cached latest.json: warn, continue
            log(f"  WARNING: could not cross-check latest.json ({exc})")

    if ctx.get("no_feed_verify"):
        log("feed signature check skipped (--no-feed-verify)")
        return
    feed, sig, keys = meta / "strata-feed.json", meta / "strata-feed.json.sig", meta / "update_keys.json"
    if not (feed.exists() and sig.exists() and keys.exists()):
        raise BuildError("feed files missing; run the fetch stage first")
    log("verifying strata-feed.json Ed25519 signature")
    try:
        ok = vr.verify_feed_signature(feed, sig, keys)
    except (ValueError, json.JSONDecodeError, KeyError) as exc:
        raise BuildError(f"feed signature verification error: {exc}") from exc
    if not ok:
        raise BuildError("strata-feed.json signature is INVALID — aborting")
    log("  OK")


# --------------------------------------------------------------------------
# Stage: extract (Linux/WSL)
# --------------------------------------------------------------------------


def _windows_to_wsl(path: Path) -> str:
    s = str(path.resolve())
    m = re.match(r"^([A-Za-z]):[\\/](.*)$", s)
    if not m:
        raise BuildError(f"cannot convert Windows path to WSL path: {s}")
    drive, rest = m.group(1).lower(), m.group(2).replace("\\", "/")
    return f"/mnt/{drive}/{rest}"


def _wsl_available() -> bool:
    if shutil.which("wsl.exe") is None:
        return False
    try:
        proc = subprocess.run(
            ["wsl.exe", "-l", "-q"], capture_output=True, text=True, timeout=30)
        # No distro installed -> non-zero exit or empty output (UTF-16 output tolerated).
        out = (proc.stdout or "") + (proc.stderr or "")
        return proc.returncode == 0 and bool(out.strip())
    except Exception:
        return False


def stage_extract(ctx: dict) -> None:
    script = Path(__file__).resolve().parent / "extract_appimage.sh"
    appimage = ctx["appimage_path"]
    if not appimage.exists():
        raise BuildError(f"AppImage missing: {appimage}; run the fetch stage first")

    PAYLOAD_DIR.mkdir(parents=True, exist_ok=True)
    # Clean previous payload
    for child in PAYLOAD_DIR.iterdir():
        shutil.rmtree(child, ignore_errors=True) if child.is_dir() else child.unlink(missing_ok=True)

    if os.name == "posix":
        cmd = ["bash", str(script), str(appimage), str(PAYLOAD_DIR)]
    elif os.name == "nt":
        if not _wsl_available():
            raise BuildError(
                "AppImage extraction needs Linux. Options:\n"
                "  1) install WSL (wsl --install, then reboot) and re-run;\n"
                "  2) build directly on the fnOS device (see README, method B);\n"
                "  3) use the GitHub Actions workflow (method C).")
        cmd = ["wsl.exe", "bash", _windows_to_wsl(script),
               _windows_to_wsl(appimage), _windows_to_wsl(PAYLOAD_DIR)]
    else:
        raise BuildError(f"unsupported OS for extraction: {platform.system()}")

    log("extracting AppImage (this unpacks ~700 MB, be patient)")
    proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    sys.stderr.write(proc.stderr)
    if proc.returncode != 0:
        raise BuildError("AppImage extraction failed (see output above)")
    info_path = PAYLOAD_DIR / "payload-info.json"
    if not info_path.exists():
        raise BuildError("extraction produced no payload-info.json")
    ctx["payload_info"] = json.loads(info_path.read_text(encoding="utf-8"))
    log(f"payload OK: {ctx['payload_info']}")


# --------------------------------------------------------------------------
# Stage: assemble
# --------------------------------------------------------------------------


def _stub_payload() -> None:
    """Create a minimal fake payload so template/pack can be tested without Linux."""
    host = PAYLOAD_DIR / "host"
    (host / "server").mkdir(parents=True, exist_ok=True)
    (host / "server" / "index.mjs").write_text(
        "// stub for template/pack smoke testing\nconsole.log('stub host');\n",
        encoding="utf-8")
    (host / "dist").mkdir(parents=True, exist_ok=True)
    (host / "dist" / "index.html").write_text("<!doctype html><title>stub</title>",
                                              encoding="utf-8")
    (host / "package.json").write_text('{"name":"strata","version":"0.0.0-stub"}',
                                       encoding="utf-8")
    node = PAYLOAD_DIR / "node"
    node.mkdir(parents=True, exist_ok=True)
    (node / "node").write_text("#!/bin/sh\necho stub-node\n", encoding="utf-8")
    control = PAYLOAD_DIR / "control"
    control.mkdir(parents=True, exist_ok=True)
    (control / "BUNDLE.json").write_text('{"version":"0.0.0-stub"}', encoding="utf-8")
    (PAYLOAD_DIR / "payload-info.json").write_text(json.dumps({
        "strata_version": "0.0.0", "node_version": "stub",
        "control_version": "0.0.0-stub", "stub": True}), encoding="utf-8")


def stage_assemble(ctx: dict) -> None:
    if not PAYLOAD_DIR.exists() or not any(PAYLOAD_DIR.iterdir()):
        raise BuildError("payload missing; run the extract stage first "
                         "(or use --stub-payload for a smoke test)")
    info = ctx.get("payload_info") or json.loads(
        (PAYLOAD_DIR / "payload-info.json").read_text(encoding="utf-8"))
    ctx["payload_info"] = info

    if FPX_ROOT.exists():
        shutil.rmtree(FPX_ROOT)
    FPX_ROOT.mkdir(parents=True)
    shutil.copytree(TEMPLATE_DIR, FPX_ROOT, dirs_exist_ok=True)

    # Payload -> app/strata/{host,node,control,harness?,engine-bundle?}
    strata_dir = FPX_ROOT / "app" / "strata"
    strata_dir.mkdir(parents=True, exist_ok=True)
    for part in ("host", "node", "control", "harness", "engine-bundle"):
        src = PAYLOAD_DIR / part
        if src.exists():
            shutil.copytree(src, strata_dir / part, symlinks=True)
            log(f"payload: {part}")
        else:
            log(f"payload: {part} (not present, skipped)")
    for required in ("host/server/index.mjs", "host/dist/index.html"):
        if not (strata_dir / required).exists():
            raise BuildError(f"payload incomplete: missing {required}")

    # Version: fnpack requires x.y.z[-r] with integer r. Strata releases are
    # x.y.z, so the fpk version becomes <strata>-<rev> (e.g. 0.2.35-1).
    strata_version = str(info.get("strata_version") or ctx["version"] or "0.0.0")
    rev = ctx["rev"]
    if re.fullmatch(r"\d+\.\d+\.\d+", strata_version):
        fpk_version = f"{strata_version}-{rev}" if rev > 0 else strata_version
    else:
        fpk_version = strata_version
        if rev != 1:
            log(f"WARNING: non-standard Strata version {strata_version!r}; "
                f"fpk revision {rev} not encoded (fnpack version rules)")
    manifest_path = FPX_ROOT / "manifest"
    text = manifest_path.read_text(encoding="utf-8")
    text = re.sub(r"(?m)^version=.*$", f"version={fpk_version}", text, count=1)
    manifest_path.write_text(text, encoding="utf-8")
    ctx["fpk_version"] = fpk_version
    log(f"manifest version = {fpk_version}")

    # Payload provenance
    provenance = [
        f"strata_version={strata_version}",
        f"control_version={info.get('control_version', 'unknown')}",
        f"node_version={info.get('node_version', 'unknown')}",
        f"appimage_sha256={ctx.get('appimage_sha256', 'unknown')}",
        f"fpk_version={fpk_version}",
        f"built_at={time.strftime('%Y-%m-%d %H:%M:%S %z')}",
    ]
    (strata_dir / "PAYLOAD-VERSION").write_text("\n".join(provenance) + "\n",
                                                encoding="utf-8")

    # Build manifest (provenance of every downloaded artifact)
    lines = ["# fn-strata build manifest", ""]
    for name, path in (("appimage", ctx["appimage_path"]),
                       ("sha256sums", CACHE_DIR / "meta" / "SHA256SUMS.txt"),
                       ("feed", CACHE_DIR / "meta" / "strata-feed.json"),
                       ("feed_sig", CACHE_DIR / "meta" / "strata-feed.json.sig")):
        if path.exists():
            lines.append(f"{name}\t{path.name}\tsha256={vr.sha256_file(path)}")
    lines += [""] + provenance
    (BUILD_DIR / "MANIFEST.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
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


def find_or_get_fnpack(ctx: dict) -> str:
    if ctx.get("fnpack"):
        return ctx["fnpack"]
    on_path = shutil.which("fnpack") or shutil.which("fnpack.exe")
    if on_path:
        return on_path
    local = Path(__file__).resolve().parent / "bin"
    for candidate in (local / "fnpack.exe", local / "fnpack"):
        if candidate.exists():
            return str(candidate)
    # Auto-download the official fnpack for this platform.
    pins = ctx.get("pins", {})
    fp = pins.get("fnpack", {})
    version = str(fp.get("version", "1.3.4"))
    base = str(fp.get("base_url", "https://static2.fnnas.com/fnpack"))
    key = _fnpack_platform_key()
    if not key:
        raise BuildError(f"no fnpack build known for {platform.system()}/{platform.machine()}")
    url = f"{base}/fnpack-{version}-{key}"
    local.mkdir(parents=True, exist_ok=True)
    dest = local / ("fnpack.exe" if os.name == "nt" else "fnpack")
    if not dest.exists():
        log(f"fnpack not found; downloading {url}")
        http_get(url, dest)
    if os.name != "nt":
        dest.chmod(0o755)
    log(f"using fnpack: {dest}")
    return str(dest)


def stage_pack(ctx: dict) -> None:
    fnpack = find_or_get_fnpack(ctx)
    log(f"running fnpack build --nosign --directory {FPK_ROOT}")
    # Keep fnpack's scratch inside the build dir (hermetic builds; also works
    # in sandboxes that deny writes to the system temp area).
    tmp_dir = BUILD_DIR / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["TMPDIR"] = env["TMP"] = env["TEMP"] = str(tmp_dir)
    proc = subprocess.run(
        [fnpack, "build", "--nosign", "--directory", str(FPK_ROOT)],
        cwd=str(REPO_ROOT), capture_output=True, text=True, errors="replace",
        env=env)
    sys.stdout.write(proc.stdout)
    sys.stderr.write(proc.stderr)
    if proc.returncode != 0:
        raise BuildError("fnpack build failed (see output above)")

    # Locate the produced .fpk (fnpack may place it in cwd or the directory).
    candidates = sorted(BUILD_DIR.glob("*.fpk"), key=lambda p: p.stat().st_mtime,
                        reverse=True) + sorted(REPO_ROOT.glob("*.fpk"),
                                               key=lambda p: p.stat().st_mtime,
                                               reverse=True)
    if not candidates:
        raise BuildError("fnpack reported success but no .fpk file was found")
    produced = candidates[0]
    final = BUILD_DIR / f"strata-{ctx['fpk_version']}.fpk"
    if produced.resolve() != final.resolve():
        shutil.move(str(produced), str(final))
    size_mb = final.stat().st_size / 1e6
    log(f"built: {final.relative_to(REPO_ROOT)} ({size_mb:.1f} MB)")
    # Keep stray fpk files out of the repo root.
    for stray in REPO_ROOT.glob("*.fpk"):
        if stray.resolve() != final.resolve():
            stray.unlink(missing_ok=True)


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    global args
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", help="Strata version to build (default: pins.toml or latest)")
    parser.add_argument("--rev", type=int, help="fpk revision appended to the version "
                        "(default: pins.toml fpk.rev or 1)")
    parser.add_argument("--stage", action="append", choices=[
        "fetch", "verify", "extract", "assemble", "pack"],
        help="stage to run (repeatable; default: all)")
    parser.add_argument("--cache", help=f"download cache dir (default: {CACHE_DIR})")
    parser.add_argument("--fnpack", help="path to the fnpack executable")
    parser.add_argument("--no-feed-verify", action="store_true",
                        help="skip the strata-feed.json Ed25519 check (not recommended)")
    parser.add_argument("--force-download", action="store_true",
                        help="re-download even when cached files exist")
    parser.add_argument("--no-download", action="store_true",
                        help="never download; fail if something is missing")
    parser.add_argument("--stub-payload", action="store_true",
                        help="TEST ONLY: use a fake payload to smoke-test the template "
                        "and fnpack steps without Linux")
    args = parser.parse_args(argv)

    pins = load_pins()
    ctx: dict = {
        "pins": pins,
        "fnpack": args.fnpack,
        "no_feed_verify": args.no_feed_verify,
        "force_download": args.force_download,
        "no_download": args.no_download,
        "rev": args.rev if args.rev is not None else int(
            pins.get("fpk", {}).get("rev", 1)),
    }

    stages = args.stage or ["fetch", "verify", "extract", "assemble", "pack"]
    if args.stub_payload:
        # Stub mode skips download/verify/extract; assemble+pack only.
        stages = [s for s in stages if s in ("assemble", "pack")] or ["assemble", "pack"]
        ctx["version"] = "0.0.0"
        ctx["appimage_path"] = CACHE_DIR / "stub.AppImage"
        ctx["appimage_name"] = "stub"

    if "fetch" in stages or "verify" in stages:
        version, latest = resolve_version(pins, args)
        ctx["version"] = version
        plat = latest.get("platforms", {}).get("linux-x86_64", {})
        if plat.get("url"):
            ctx["appimage_url"] = plat["url"]
            ctx["appimage_name"] = plat["url"].rsplit("/", 1)[-1]
        log(f"Strata version: {version}" + (" (latest)" if not ctx.get("version_pinned") else ""))

    try:
        if "fetch" in stages:
            if args.no_download:
                raise BuildError("--no-download given but the fetch stage needs downloads")
            stage_fetch(ctx)
        if "verify" in stages:
            stage_verify(ctx)
            appimage = ctx["appimage_path"]
            if appimage.exists():
                ctx["appimage_sha256"] = vr.sha256_file(appimage)
        if args.stub_payload and ("assemble" in stages or "pack" in stages):
            _stub_payload()
        if "extract" in stages and not args.stub_payload:
            stage_extract(ctx)
        if "assemble" in stages:
            stage_assemble(ctx)
        if "pack" in stages:
            stage_pack(ctx)
    except BuildError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        return 1
    log("done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
