"""Build a signed portable release envelope from a clean, already assembled bundle."""

import argparse
import hashlib
import json
import sys
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1])]
from portable_release_format import MAX_PACKAGE, VERSION_FILE, read_version, unpack, valid_path
from tools.online_release import release_signature


def sign(folder, private_key, output):
    folder = folder.resolve(strict=True)
    output = output.resolve()
    if output.is_relative_to(folder) or output.exists():
        raise ValueError("发布包须写到便携目录之外的新文件")
    with (folder / VERSION_FILE).open("rb") as marker:
        version = read_version(marker.read(513))
    with TemporaryDirectory(prefix="sixcount-portable-", dir=output.parent) as temporary:
        scratch = Path(temporary)
        payload = scratch / "package.zip"
        with zipfile.ZipFile(payload, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=3) as archive:
            for item in sorted(folder.rglob("*")):
                if item.is_symlink() or item.is_junction():
                    raise ValueError(f"便携包包含链接 {item.relative_to(folder)}")
                if item.is_dir():
                    continue
                name = item.relative_to(folder).as_posix()
                if not item.is_file() or not valid_path(name):
                    raise ValueError(f"便携包包含不允许的文件 {name}")
                archive.write(item, name)
        with zipfile.ZipFile(payload) as archive:
            unpack(archive, None, version)
        size = payload.stat().st_size
        if not 0 < size <= MAX_PACKAGE:
            raise ValueError("便携更新 ZIP 超过 512 MiB")
        with payload.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        raw = json.dumps({"format": 1, "kind": "portable", "version": version, "size": size, "sha256": digest},
                         separators=(",", ":")).encode()
        signature = release_signature(private_key.read_bytes(), raw)
        if len(signature) > 1024:
            raise ValueError("须使用 2048 至 8192 位的 RSA 发布密钥")
        # Give the final file the destination directory's ACL, not a temporary folder's ACL.
        envelope = output.parent / f".portable-release-{uuid4().hex}.tmp"
        try:
            with zipfile.ZipFile(envelope, "x", compression=zipfile.ZIP_STORED) as release:
                release.writestr("release.json", raw)
                release.writestr("release.sig", signature)
                release.write(payload, "package.zip")
            envelope.rename(output)
        finally:
            envelope.unlink(missing_ok=True)
    return digest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("portable_folder", type=Path)
    parser.add_argument("--private-key", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    print(sign(args.portable_folder, args.private_key, args.output))
