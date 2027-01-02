"""Focused regression tests for the pack/sign boundary (no certificate needed)."""

from __future__ import annotations

import json
import subprocess
import shutil
import unittest
from pathlib import Path
from unittest import mock

import build
import server_patches
import ui_patches


class SignedPackTests(unittest.TestCase):
    def setUp(self) -> None:
        # The DSH Windows sandbox can deny tempfile's restricted temp directories.
        self.root = Path(__file__).resolve().parents[2] / "build" / "tmp" / "test-fpk-signing"
        shutil.rmtree(self.root, ignore_errors=True)
        self.root.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.build_dir = self.root / "build"
        self.build_dir.mkdir()
        self.stage = self.root / "fpk-root"
        self.stage.mkdir()
        self.canonical = self.build_dir / "fn-strata-0.2.45.fpk"

    def _ctx(self):
        return {
            "fnpack": "fnpack-test",
            "fpk_version": "0.2.45",
            "signing": {"mode": "files",
                        "cert": str(self.root / "developer.crt"),
                        "key": str(self.root / "developer.key")},
        }

    def test_signed_pack_signs_last_and_preserves_unsigned(self):
        self.canonical.write_bytes(b"previous unsigned package")
        calls = {}

        def fake_run(cmd, **kwargs):
            calls["cmd"] = cmd
            self.canonical.write_bytes(b"new signed package")
            return subprocess.CompletedProcess(cmd, 0, "signed ok\n", "")

        with mock.patch.object(build.os, "name", "posix"), \
                mock.patch.object(build, "REPO_ROOT", self.root), \
                mock.patch.object(build, "BUILD_DIR", self.build_dir), \
                mock.patch.object(build, "FPK_ROOT", self.stage), \
                mock.patch.object(build, "CACHE_DIR", self.root / "cache"), \
                mock.patch.object(build, "find_or_get_fnpack", return_value="fnpack-test"), \
                mock.patch.object(build, "_require_signed_fnpack"), \
                mock.patch.object(build, "_prepare_signed_staged_modes") as modes, \
                mock.patch.object(build, "_fix_fpk_permissions") as fix, \
                mock.patch.object(build, "_verify_fpk") as verify, \
                mock.patch.object(build, "_verify_signed_fpk") as verify_signed, \
                mock.patch.object(build.subprocess, "run", side_effect=fake_run):
            build.stage_pack(self._ctx())

        signed = self.build_dir / "fn-strata-0.2.45-signed.fpk"
        self.assertEqual(signed.read_bytes(), b"new signed package")
        self.assertEqual(self.canonical.read_bytes(), b"previous unsigned package")
        self.assertIn("--key", calls["cmd"])
        self.assertIn("--cert", calls["cmd"])
        self.assertNotIn("--nosign", calls["cmd"])
        modes.assert_called_once()
        fix.assert_not_called()
        verify.assert_called_once()
        verify_signed.assert_called_once()

    def test_imported_certificate_signs_without_paths_or_nosign(self):
        calls = {}

        def fake_run(cmd, **kwargs):
            calls["cmd"] = cmd
            self.canonical.write_bytes(b"new imported-cert signed package")
            return subprocess.CompletedProcess(cmd, 0, "signed ok\n", "")

        ctx = {"fnpack": "fnpack-test", "fpk_version": "0.2.45",
               "signing": {"mode": "imported"}}
        with mock.patch.object(build.os, "name", "posix"), \
                mock.patch.object(build, "REPO_ROOT", self.root), \
                mock.patch.object(build, "BUILD_DIR", self.build_dir), \
                mock.patch.object(build, "FPK_ROOT", self.stage), \
                mock.patch.object(build, "CACHE_DIR", self.root / "cache"), \
                mock.patch.object(build, "find_or_get_fnpack", return_value="fnpack-test"), \
                mock.patch.object(build, "_require_signed_fnpack"), \
                mock.patch.object(build, "_prepare_signed_staged_modes") as modes, \
                mock.patch.object(build, "_fix_fpk_permissions") as fix, \
                mock.patch.object(build, "_verify_fpk"), \
                mock.patch.object(build, "_verify_signed_fpk") as verify_signed, \
                mock.patch.object(build.subprocess, "run", side_effect=fake_run):
            build.stage_pack(ctx)

        signed = self.build_dir / "fn-strata-0.2.45-signed.fpk"
        self.assertEqual(signed.read_bytes(), b"new imported-cert signed package")
        self.assertEqual(calls["cmd"][:3], ["fnpack-test", "build", "--directory"])
        self.assertNotIn("--nosign", calls["cmd"])
        self.assertNotIn("--key", calls["cmd"])
        self.assertNotIn("--cert", calls["cmd"])
        modes.assert_called_once()
        fix.assert_not_called()
        verify_signed.assert_called_once()

    def test_failed_signed_pack_leaves_no_signed_artifact_and_restores_unsigned(self):
        self.canonical.write_bytes(b"previous unsigned package")
        signed = self.build_dir / "fn-strata-0.2.45-signed.fpk"
        signed.write_bytes(b"stale signed package")

        def fake_run(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 2, "", "signing failed\n")

        with mock.patch.object(build.os, "name", "posix"), \
                mock.patch.object(build, "REPO_ROOT", self.root), \
                mock.patch.object(build, "BUILD_DIR", self.build_dir), \
                mock.patch.object(build, "FPK_ROOT", self.stage), \
                mock.patch.object(build, "CACHE_DIR", self.root / "cache"), \
                mock.patch.object(build, "find_or_get_fnpack", return_value="fnpack-test"), \
                mock.patch.object(build, "_require_signed_fnpack"), \
                mock.patch.object(build, "_prepare_signed_staged_modes"), \
                mock.patch.object(build, "_fix_fpk_permissions") as fix, \
                mock.patch.object(build, "_verify_fpk"), \
                mock.patch.object(build, "_verify_signed_fpk") as verify_signed, \
                mock.patch.object(build.subprocess, "run", side_effect=fake_run):
            with self.assertRaisesRegex(build.BuildError, "fnpack build failed"):
                build.stage_pack(self._ctx())

        self.assertFalse(signed.exists())
        self.assertEqual(self.canonical.read_bytes(), b"previous unsigned package")
        fix.assert_not_called()
        verify_signed.assert_not_called()

    def test_unsigned_pack_keeps_existing_repair_path(self):
        calls = {}

        def fake_run(cmd, **kwargs):
            calls["cmd"] = cmd
            self.canonical.write_bytes(b"new unsigned package")
            return subprocess.CompletedProcess(cmd, 0, "ok\n", "")

        ctx = {"fnpack": "fnpack-test", "fpk_version": "0.2.45"}
        with mock.patch.object(build.os, "name", "nt"), \
                mock.patch.object(build, "REPO_ROOT", self.root), \
                mock.patch.object(build, "BUILD_DIR", self.build_dir), \
                mock.patch.object(build, "FPK_ROOT", self.stage), \
                mock.patch.object(build, "CACHE_DIR", self.root / "cache"), \
                mock.patch.object(build, "find_or_get_fnpack", return_value="fnpack-test"), \
                mock.patch.object(build, "_fix_fpk_permissions") as fix, \
                mock.patch.object(build, "_verify_fpk"), \
                mock.patch.object(build, "_verify_signed_fpk") as verify_signed, \
                mock.patch.object(build.subprocess, "run", side_effect=fake_run):
            build.stage_pack(ctx)

        self.assertIn("--nosign", calls["cmd"])
        self.assertNotIn("--key", calls["cmd"])
        self.assertEqual(self.canonical.read_bytes(), b"new unsigned package")
        fix.assert_called_once()
        verify_signed.assert_not_called()

    def test_signed_pack_failing_readonly_verification_is_removed(self):
        self.canonical.write_bytes(b"previous unsigned package")

        def fake_run(cmd, **kwargs):
            self.canonical.write_bytes(b"package with a bad checksum")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch.object(build.os, "name", "posix"), \
                mock.patch.object(build, "REPO_ROOT", self.root), \
                mock.patch.object(build, "BUILD_DIR", self.build_dir), \
                mock.patch.object(build, "FPK_ROOT", self.stage), \
                mock.patch.object(build, "CACHE_DIR", self.root / "cache"), \
                mock.patch.object(build, "find_or_get_fnpack", return_value="fnpack-test"), \
                mock.patch.object(build, "_require_signed_fnpack"), \
                mock.patch.object(build, "_prepare_signed_staged_modes"), \
                mock.patch.object(build, "_verify_fpk"), \
                mock.patch.object(build, "_verify_signed_fpk", side_effect=build.BuildError("bad checksum")), \
                mock.patch.object(build.subprocess, "run", side_effect=fake_run):
            with self.assertRaisesRegex(build.BuildError, "bad checksum"):
                build.stage_pack(self._ctx())

        self.assertFalse((self.build_dir / "fn-strata-0.2.45-signed.fpk").exists())
        self.assertEqual(self.canonical.read_bytes(), b"previous unsigned package")


class FnosPatchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(__file__).resolve().parents[2] / "build" / "tmp" / "test-fnos-patches"
        shutil.rmtree(self.root, ignore_errors=True)
        self.root.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def test_uuid_fallback_is_v4_and_preserves_native(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        module = self.root / "fnos-uuid.ts"
        module.write_text(ui_patches._FNOS_UUID_MODULE, encoding="utf-8")
        runner = self.root / "uuid-test.mjs"
        runner.write_text("""\
import { pathToFileURL } from 'node:url';
import assert from 'node:assert/strict';
const bytes = Uint8Array.from({ length: 16 }, (_, i) => i);
Object.defineProperty(globalThis, 'crypto', {
  configurable: true,
  value: { getRandomValues(a) { a.set(bytes); return a; } },
});
const mod = await import(pathToFileURL(process.argv[2]).href);
mod.installFnOsUuidFallback();
assert.equal(globalThis.crypto.randomUUID(), '00010203-0405-4607-8809-0a0b0c0d0e0f');
const installed = globalThis.crypto.randomUUID;
mod.installFnOsUuidFallback();
assert.equal(globalThis.crypto.randomUUID, installed, 'fallback must be idempotent');
const native = () => 'native-id';
globalThis.crypto.randomUUID = native;
mod.installFnOsUuidFallback();
assert.equal(globalThis.crypto.randomUUID, native, 'native implementation must win');
""", encoding="utf-8")
        proc = subprocess.run([node, str(runner), str(module)], capture_output=True,
                              text=True, errors="replace")
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

    def test_server_patch_keeps_lan_base_and_separates_loopback(self):
        server = self.root / "server"
        server.mkdir()
        source = """\
export function baseUrl() {
  const host = isLocal() ? '127.0.0.1' : localIp();
  return `http://${host}:${port}/v1`;
}

export function state() {
  return {
    baseUrl: sharing.active ? sharing.url : baseUrl(),
    localUrl: baseUrl(),
  };
}
"""
        (server / "serving.mjs").write_text(source, encoding="utf-8")
        self.assertEqual(server_patches.apply_fnos_server_patches(self.root), 2)
        patched = (server / "serving.mjs").read_text(encoding="utf-8")
        self.assertIn("baseUrl: sharing.active ? sharing.url : baseUrl()", patched)
        self.assertIn("localUrl: localBaseUrl()", patched)
        self.assertRegex(patched, r"const host = isLocal\(\) \|\| \['0\.0\.0\.0'.*127\.0\.0\.1' : localIp\(\)")

    def test_ui_patch_loads_uuid_before_requests_and_prefixes_monitor(self):
        self.assertEqual(set(ui_patches.ADDED_FILES), {"lib/fnos-uuid.ts"})
        changes = {(rel, new) for _label, rel, _old, new in ui_patches.TEXT_PATCHES}
        self.assertTrue(any(rel == "main.tsx" and "installFnOsUuidFallback();" in new
                            and "installHostToken();" in new for rel, new in changes))
        self.assertTrue(any(rel == "screens/Monitor.tsx"
                            and "window.open(`${prefix}/?monitorWindow=1`" in new
                            for rel, new in changes))

    def test_engine_flags_patch_wraps_long_text_inside_the_sheet(self):
        patch = next(p for p in ui_patches.TEXT_PATCHES
                     if p[0] == "engine flags: wrap long text inside the settings sheet")
        _label, rel, anchor, replacement = patch
        self.assertEqual(rel, "styles/native-engine-editor.css")
        self.assertEqual(replacement, anchor + ui_patches._ENGINE_FLAGS_WRAP_CSS)

        css = ui_patches._ENGINE_FLAGS_WRAP_CSS
        for rule in (
            ".native-engine-editor .native-flags-pane {\n"
            "  grid-template-columns: minmax(0, 1fr);\n"
            "}",
            ".native-engine-editor .native-setting-row > span {\n"
            "  overflow-wrap: anywhere;\n"
            "}",
            ".native-engine-editor .native-setting-row strong,\n"
            ".native-engine-editor .native-flag-code {",
            ".native-engine-editor .native-arg-row {\n"
            "  flex-wrap: wrap;",
            ".native-engine-editor .native-arg-val {\n"
            "  flex: 1 1 14ch;\n"
            "  min-width: 0;\n"
            "  max-width: 100%;\n"
            "  overflow: visible;",
        ):
            self.assertIn(rule, css)
        self.assertNotIn("overflow-x: hidden", css)

    def test_folder_pick_patch_inserts_before_upstream_flow_without_touching_signature(self):
        patch = next(p for p in ui_patches.TEXT_PATCHES
                     if p[0] == "folder-pick: fnOS picker before the upstream chooser")
        _label, rel, anchor, replacement = patch
        self.assertEqual(rel, "lib/folder-pick.ts")
        # v0.2.49 upstream hook: the function takes browse and opens with `let message`.
        self.assertIn("browse?: FolderPrompt['browse']", anchor)
        self.assertTrue(anchor.endswith("  let message = '';\n"))
        # The fnOS branch must not add its own parameter (nothing passes one).
        self.assertNotIn("title?: string", replacement)
        # Insert-only patch: upstream declaration line first, upstream body start last.
        lines = anchor.splitlines(keepends=True)
        self.assertTrue(replacement.startswith(lines[0]))
        self.assertTrue(replacement.endswith(lines[-1]))
        inserted = replacement[len(lines[0]): -len(lines[-1])]
        for fragment in ("hasFnosPicker()", "fnosPick(", "{ path: picked }", "{ cancelled: true }"):
            self.assertIn(fragment, inserted)

    def test_previous_added_files_are_removed_before_reapplying(self):
        added = self.root / "src" / "lib" / "fnos-uuid.ts"
        added.parent.mkdir(parents=True)
        added.write_text("stale", encoding="utf-8")
        ui_patches.remove_fnos_added_files(self.root)
        self.assertFalse(added.exists())

    def test_pack_permission_repair_keeps_card_helper_executable(self):
        import hashlib
        import io
        import tarfile

        def add_bytes(tar, name: str, data: bytes) -> None:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(data))

        inner_buf = io.BytesIO()
        with tarfile.open(fileobj=inner_buf, mode="w:gz") as inner:
            add_bytes(inner, "fn-strata/cards/strata-cards", b"card helper")
            add_bytes(inner, "fn-strata/node/node", b"node")
        app_bytes = inner_buf.getvalue()
        fpk = self.root / "permissions.fpk"
        with tarfile.open(fpk, mode="w:gz") as outer:
            add_bytes(outer, "manifest", f"checksum = {hashlib.md5(app_bytes).hexdigest()}\n".encode())
            add_bytes(outer, "app.tgz", app_bytes)

        build._fix_fpk_permissions(fpk, None)

        with tarfile.open(fpk, mode="r:gz") as outer:
            manifest = outer.extractfile("manifest").read().decode()
            inner_fh = outer.extractfile("app.tgz")
            with tarfile.open(fileobj=inner_fh, mode="r:gz") as inner:
                modes = {m.name: m.mode for m in inner.getmembers()}
        self.assertEqual(modes["fn-strata/cards/strata-cards"], 0o755)
        self.assertEqual(modes["fn-strata/node/node"], 0o755)
        self.assertIn(hashlib.md5(outer_extract_app(fpk)).hexdigest(), manifest)

    def test_previous_strata_version_picks_highest_official_release_below_target(self):
        # The v0.2.49 AppImage ships an empty cards/ directory (upstream
        # packaging regression); the build falls back to the previous release's
        # AppImage. This picker must skip drafts, prereleases and malformed tags.
        releases = json.dumps([
            {"tag_name": "v0.2.50", "draft": False, "prerelease": False},
            {"tag_name": "v0.3.0-rc1", "draft": False, "prerelease": True},
            {"tag_name": "nightly", "draft": False, "prerelease": False},
            {"tag_name": "v0.2.49", "draft": False, "prerelease": False},
            {"tag_name": "v0.2.48", "draft": False, "prerelease": False},
            {"tag_name": "v0.1.9", "draft": True, "prerelease": False},
        ]).encode("utf-8")
        with mock.patch.object(build, "http_get", return_value=releases):
            self.assertEqual(build._previous_strata_version("0.2.49"), "0.2.48")
            self.assertEqual(build._previous_strata_version("0.2.50"), "0.2.49")
            # v0.1.9 is a draft and nothing else sorts below it → unknown.
            self.assertIsNone(build._previous_strata_version("0.1.9"))
        with mock.patch.object(build, "http_get", side_effect=build.BuildError("HTTP 403")):
            self.assertIsNone(build._previous_strata_version("0.2.49"))
        with mock.patch.object(build, "http_get", return_value=b"not json"):
            self.assertIsNone(build._previous_strata_version("0.2.49"))

    def test_benchmark_reliability_patch_targets_stage_wait_retry_and_rerun(self):
        patch = build.PATCH_DIR / "benchmark-reliability.patch"
        self.assertTrue(patch.is_file())
        text = patch.read_text(encoding="utf-8")
        for target in ("app/host/server/benchmark.mjs",
                       "app/host/server/native-control.mjs",
                       "app/host/src/components/BenchmarkDialog.tsx"):
            self.assertIn(f"diff --git a/{target} b/{target}", text)
        self.assertIn("waitForBenchmarkIdle", text)
        self.assertIn("STAGE_BUSY", text)
        self.assertIn("setPhase('starting')", text)
        self.assertIn("cancelStart", text)


def outer_extract_app(fpk: Path) -> bytes:
    import tarfile

    with tarfile.open(fpk, mode="r:gz") as outer:
        return outer.extractfile("app.tgz").read()


if __name__ == "__main__":
    unittest.main()
