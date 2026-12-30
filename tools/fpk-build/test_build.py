"""Focused regression tests for the pack/sign boundary (no certificate needed)."""

from __future__ import annotations

import base64
import json
import subprocess
import shutil
import unittest
from pathlib import Path
from unittest import mock

import build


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
        self.canonical = self.build_dir / "com.pluto097.strata-0.2.45.fpk"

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
                mock.patch.object(build, "_require_signed_fnpack", return_value="1.3.4"), \
                mock.patch.object(build, "_record_signed_fnpack"), \
                mock.patch.object(build, "_prepare_signed_staged_modes") as modes, \
                mock.patch.object(build, "_fix_fpk_permissions") as fix, \
                mock.patch.object(build, "_verify_fpk") as verify, \
                mock.patch.object(build, "_verify_signed_fpk") as verify_signed, \
                mock.patch.object(build.subprocess, "run", side_effect=fake_run):
            build.stage_pack(self._ctx())

        signed = self.build_dir / "com.pluto097.strata-0.2.45-signed.fpk"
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
                mock.patch.object(build, "_require_signed_fnpack", return_value="1.3.4"), \
                mock.patch.object(build, "_record_signed_fnpack"), \
                mock.patch.object(build, "_prepare_signed_staged_modes") as modes, \
                mock.patch.object(build, "_fix_fpk_permissions") as fix, \
                mock.patch.object(build, "_verify_fpk"), \
                mock.patch.object(build, "_verify_signed_fpk") as verify_signed, \
                mock.patch.object(build.subprocess, "run", side_effect=fake_run):
            build.stage_pack(ctx)

        signed = self.build_dir / "com.pluto097.strata-0.2.45-signed.fpk"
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
        signed = self.build_dir / "com.pluto097.strata-0.2.45-signed.fpk"
        signed.write_bytes(b"stale signed package")

        def fake_run(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 2, "", "signing failed\n")

        with mock.patch.object(build.os, "name", "posix"), \
                mock.patch.object(build, "REPO_ROOT", self.root), \
                mock.patch.object(build, "BUILD_DIR", self.build_dir), \
                mock.patch.object(build, "FPK_ROOT", self.stage), \
                mock.patch.object(build, "CACHE_DIR", self.root / "cache"), \
                mock.patch.object(build, "find_or_get_fnpack", return_value="fnpack-test"), \
                mock.patch.object(build, "_require_signed_fnpack", return_value="1.3.4"), \
                mock.patch.object(build, "_record_signed_fnpack"), \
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
                mock.patch.object(build, "_require_signed_fnpack", return_value="1.3.4"), \
                mock.patch.object(build, "_record_signed_fnpack"), \
                mock.patch.object(build, "_prepare_signed_staged_modes"), \
                mock.patch.object(build, "_verify_fpk"), \
                mock.patch.object(build, "_verify_signed_fpk", side_effect=build.BuildError("bad checksum")), \
                mock.patch.object(build.subprocess, "run", side_effect=fake_run):
            with self.assertRaisesRegex(build.BuildError, "bad checksum"):
                build.stage_pack(self._ctx())

        self.assertFalse((self.build_dir / "com.pluto097.strata-0.2.45-signed.fpk").exists())
        self.assertEqual(self.canonical.read_bytes(), b"previous unsigned package")


class FnpackSelectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(__file__).resolve().parents[2] / "build" / "tmp" / "test-fnpack-selection"
        shutil.rmtree(self.root, ignore_errors=True)
        self.root.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.managed = self.root / "bin" / "fnpack"

    def _signed_ctx(self):
        return {"signing": {"mode": "imported"},
                "pins": {"fnpack": {"version": "1.3.4"}}}

    def test_signed_build_ignores_older_fnpack_on_path(self):
        self.managed.parent.mkdir(parents=True)
        self.managed.write_bytes(b"managed fnpack")
        with mock.patch.object(build, "_managed_fnpack_path", return_value=self.managed), \
                mock.patch.object(build, "_fnpack_help", return_value="Version 1.3.4\n"), \
                mock.patch.object(build.shutil, "which", return_value="/usr/bin/old-fnpack"):
            self.assertEqual(build.find_or_get_fnpack(self._signed_ctx()), str(self.managed))

    def test_stale_managed_tool_is_replaced_even_if_path_has_fnpack(self):
        self.managed.parent.mkdir(parents=True)
        self.managed.write_bytes(b"stale 1.3.3")
        downloaded = {}

        def fake_get(url, dest):
            downloaded["url"] = url
            dest.write_bytes(b"fresh pinned fnpack")

        with mock.patch.object(build, "_managed_fnpack_path", return_value=self.managed), \
                mock.patch.object(build, "_fnpack_help", return_value="Version 1.3.3\n"), \
                mock.patch.object(build, "_fnpack_platform_key", return_value="linux-amd64"), \
                mock.patch.object(build.shutil, "which", return_value="/usr/bin/old-fnpack"), \
                mock.patch.object(build, "http_get", side_effect=fake_get):
            result = build.find_or_get_fnpack(self._signed_ctx())
        self.assertEqual(result, str(self.managed))
        self.assertEqual(self.managed.read_bytes(), b"fresh pinned fnpack")
        self.assertIn("fnpack-1.3.4-linux-amd64", downloaded["url"])

    def test_signed_build_never_falls_back_when_pin_missing_offline(self):
        ctx = self._signed_ctx()
        ctx["no_download"] = True
        with mock.patch.object(build, "_managed_fnpack_path", return_value=self.managed), \
                mock.patch.object(build.shutil, "which", return_value="/usr/bin/old-fnpack"):
            with self.assertRaisesRegex(build.BuildError, "refusing to fall back"):
                build.find_or_get_fnpack(ctx)

    def test_explicit_fnpack_is_still_validated_by_pack(self):
        ctx = self._signed_ctx()
        ctx["fnpack"] = "/custom/fnpack"
        self.assertEqual(build.find_or_get_fnpack(ctx), "/custom/fnpack")

    def test_unsigned_build_keeps_path_preference(self):
        with mock.patch.object(build.shutil, "which", return_value="/usr/bin/system-fnpack"):
            self.assertEqual(build.find_or_get_fnpack({}), "/usr/bin/system-fnpack")

    def test_signing_rejects_unpinned_version(self):
        help_text = "Version 1.3.3\nFlags:\n  --cert\n  --key\n"
        proc = subprocess.CompletedProcess([], 0, help_text, "")
        with mock.patch.object(build.subprocess, "run", return_value=proc):
            with self.assertRaisesRegex(build.BuildError, "require fnpack 1.3.4"):
                build._require_signed_fnpack("/usr/bin/fnpack", "1.3.4")

    def test_record_contains_real_version_and_binary_digest(self):
        binary = self.root / "fnpack-1.3.4"
        binary.write_bytes(b"official test bytes")
        manifest = self.root / "MANIFEST.txt"
        manifest.write_text("# fn-strata build manifest\n\nold=value\n", encoding="utf-8")
        with mock.patch.object(build, "BUILD_DIR", self.root):
            build._record_signed_fnpack(str(binary), "1.3.4")
        text = manifest.read_text(encoding="utf-8")
        self.assertIn("old=value", text)
        self.assertIn("fnpack_version=1.3.4", text)
        self.assertIn("fnpack_sha256=", text)
        self.assertIn(f"fnpack_path={binary.resolve()}", text)


class SignatureVerificationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture = (Path(__file__).resolve().parent / "testdata"
                   / "fnpack-1.3.4-signature.json")
        cls.data = json.loads(fixture.read_text(encoding="utf-8"))
        cls.cert = cls.data["certificate"].encode("ascii")
        cls.checksums = cls.data["checksums"].encode("utf-8")
        cls.signature = base64.b64decode(cls.data["signature"])
        cls.message = (build.FNPACK_SIGNATURE_DOMAIN
                       + cls.data["certificate_sha256"].encode("ascii")
                       + b"\n" + cls.checksums)

    def test_real_fnpack_signature_verifies(self):
        build._verify_rsa_sha256(self.cert, self.data["certificate_sha256"],
                                 self.message, self.signature)

    def test_tampered_signing_input_is_rejected(self):
        with self.assertRaisesRegex(build.BuildError, "RSA-SHA256 signature is INVALID"):
            build._verify_rsa_sha256(self.cert, self.data["certificate_sha256"],
                                     self.message + b" ", self.signature)

    def test_certificate_fingerprint_mismatch_is_rejected(self):
        with self.assertRaisesRegex(build.BuildError, "certificate DER SHA-256"):
            build._verify_rsa_sha256(self.cert, "0" * 64,
                                     self.message, self.signature)

    def test_noncanonical_archive_paths_are_rejected(self):
        for name in ("../manifest", "/manifest", "cmd/../manifest", "cmd//main"):
            with self.subTest(name=name):
                with self.assertRaisesRegex(build.BuildError, "non-canonical"):
                    build._canonical_member_name(name)


class ApplicationIdentityTests(unittest.TestCase):
    APPNAME = "com.pluto097.strata"
    PACKAGE_USER = "com_pluto097_strata"

    @classmethod
    def setUpClass(cls):
        cls.root = Path(__file__).resolve().parents[2]
        cls.template = cls.root / "fpk-template"

    def read(self, relative: str) -> str:
        return (self.template / relative).read_text(encoding="utf-8")

    def test_template_manifest_config_and_entry_share_one_identity(self):
        manifest = {}
        for line in self.read("manifest").splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                manifest[key.strip()] = value.strip()
        self.assertEqual(build.APPNAME, self.APPNAME)
        self.assertEqual(build.GATEWAY_PREFIX, f"/app/{self.APPNAME}")
        self.assertEqual(manifest["appname"], self.APPNAME)
        self.assertEqual(manifest["desktop_applaunchname"], f"{self.APPNAME}.main")

        ui = json.loads(self.read("app/ui/config"))
        entry = ui[".url"][f"{self.APPNAME}.main"]
        self.assertEqual(entry["gatewayPrefix"], f"/app/{self.APPNAME}")
        self.assertEqual(entry["url"], f"/app/{self.APPNAME}")

        privilege = json.loads(self.read("config/privilege"))
        self.assertEqual(privilege["username"], self.PACKAGE_USER)
        self.assertEqual(privilege["groupname"], self.PACKAGE_USER)
        self.assertNotIn(".", privilege["username"])
        resource = json.loads(self.read("config/resource"))
        self.assertEqual(resource["data-share"]["shares"][0]["name"],
                         f"{self.APPNAME}/data")

    def test_runtime_scripts_use_registered_package_name(self):
        main = self.read("cmd/main")
        self.assertIn(f'APP_NAME="{self.APPNAME}"', main)
        self.assertIn(f'STRATA_DIR="${{TRIM_APPDEST}}/{self.APPNAME}"', main)
        self.assertIn(f'GATEWAY_PREFIX="/app/{self.APPNAME}"', main)

        for script in ("cmd/install_callback", "cmd/upgrade_callback"):
            text = self.read(script)
            self.assertIn(f"stop {self.APPNAME}", text)
            self.assertIn(f"start {self.APPNAME}", text)
            self.assertIn(f"restart {self.APPNAME}", text)
            self.assertIn(f"${{TRIM_APPDEST}}/{self.APPNAME}/PAYLOAD-VERSION", text)
            self.assertNotIn("stop fn-strata", text)
            self.assertNotIn("/fn-strata/PAYLOAD-VERSION", text)

        gateway = self.read("app/shim/gateway.mjs")
        self.assertIn(f"'/app/{self.APPNAME}'", gateway)
        self.assertIn(f"stop {self.APPNAME}", gateway)
        self.assertIn(f"start {self.APPNAME}", gateway)
        self.assertNotIn("/app/fn-strata", gateway)
        self.assertNotIn("stop fn-strata", gateway)
        self.assertIn("appName: 'com.pluto097.strata'", self.read("app/shim/pick.js"))
        self.assertIn("appName: 'com.pluto097.strata'", self.read("app/shim/widget.js"))


if __name__ == "__main__":
    unittest.main()
