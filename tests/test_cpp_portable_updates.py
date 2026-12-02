import io
import json
import shutil
import struct
import sys
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "desktop" / "SixCount.CppPreview"))
from portable_release_format import (DEPLOYMENT_FILE, DEPLOYMENT_WORKER, PORTABLE_EXE, REQUIRED, RUNTIME,
                                     VERSION_FILE, describe, filesystem_path, unpack)


class PortableReleaseFileTests(unittest.TestCase):
    def package(self, additions=(), *, version="1.0.1", arch=b"\x64\x86"):
        x64 = bytearray(72)
        x64[:2] = b"MZ"
        struct.pack_into("<I", x64, 60, 64)
        x64[64:70] = b"PE\0\0" + arch
        encoded = io.BytesIO()
        with zipfile.ZipFile(encoded, "w") as archive:
            for name in REQUIRED:
                content = json.dumps({"version": version}).encode() if name == VERSION_FILE else b"synthetic"
                if name in (PORTABLE_EXE, f"{RUNTIME}/python.exe"):
                    content = x64
                archive.writestr(name, content)
            for name in additions:
                if isinstance(name, tuple):
                    archive.writestr(*name)
                else:
                    archive.writestr(name, b"synthetic")
        return zipfile.ZipFile(encoded)

    def test_portable_package_accepts_only_matching_x64_layout(self):
        with self.package() as archive:
            unpack(archive, None, "1.0.1")
        with self.package(version="1.0.0") as archive, self.assertRaisesRegex(ValueError, "version"):
            unpack(archive, None, "1.0.1")
        with self.package(arch=b"\x4c\x01") as archive, self.assertRaisesRegex(ValueError, "x64"):
            unpack(archive, None, "1.0.1")

    def test_portable_package_rejects_state_and_case_collisions(self):
        for entry in ("local/outbox/hold", "data/file.sqlite3-wal", "desk/wechat-adapter.json", "connection.json",
                      "PORTABLE-VERSION.JSON", "DATA/extra.dat", "src/../outside.dat"):
            with self.subTest(entry=entry), self.package([entry]) as archive, self.assertRaises(ValueError):
                unpack(archive, None, "1.0.1")

    def test_deployment_package_requires_settings_worker_and_only_public_marker(self):
        marker = (DEPLOYMENT_FILE, json.dumps({"deployment_id": "a" * 32}))
        with self.package([marker, DEPLOYMENT_WORKER]) as archive:
            unpack(archive, None, "1.0.1")
        with self.package([marker]) as archive, self.assertRaisesRegex(ValueError, "required files"):
            unpack(archive, None, "1.0.1")
        preconfigured = (DEPLOYMENT_FILE, json.dumps({"deployment_id": "a" * 32, "address": "https://localhost"}))
        with self.package([preconfigured, DEPLOYMENT_WORKER]) as archive, self.assertRaisesRegex(ValueError, "deployment"):
            unpack(archive, None, "1.0.1")

    def test_portable_manifest_rejects_legacy_kind_and_duplicate_keys(self):
        manifest = {"format": 1, "kind": "portable", "version": "1.0.1", "size": 2, "sha256": "a" * 64}
        self.assertEqual(describe(json.dumps(manifest)), manifest)
        with self.assertRaises(ValueError):
            describe(json.dumps(manifest | {"kind": "windows"}))
        with self.assertRaises(ValueError):
            describe(json.dumps(manifest)[:-1] + ', "version": "1.0.2"}')

    def test_portable_unpack_supports_long_windows_dependency_paths(self):
        entry = f"{RUNTIME}/Lib/site-packages/" + "/".join(("dependency-" + "a" * 50,) * 4) + "/data.txt"
        with TemporaryDirectory() as temporary, self.package([entry]) as archive:
            target = Path(temporary) / "program"
            try:
                unpack(archive, target, "1.0.1")
                self.assertEqual((filesystem_path(target) / entry).read_bytes(), b"synthetic")
            finally:
                shutil.rmtree(filesystem_path(target), ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
