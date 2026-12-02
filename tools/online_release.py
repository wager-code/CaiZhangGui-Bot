"""Signed packages and the shared state for supervised online releases."""

import argparse
import base64
import hashlib
import json
import os
import re
import sqlite3
import zipfile
from contextlib import contextmanager, closing
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

MIB = 1024 * 1024
MAX_PACKAGE = 512 * MIB
MAX_EXPANDED = 2 * 1024 * MIB
KINDS = ("server", "windows")
HASH = re.compile(r"[0-9a-f]{64}\Z")
VERSION = re.compile(r"(?:0|[1-9][0-9]{0,4})(?:\.(?:0|[1-9][0-9]{0,4})){2}\Z")
REQUIRED = {"server": {"tools/serve.py", "tools/portal.py", "tools/worker_server.py", "tools/online_release.py"},
            "windows": {"SixCountDesktop.exe", "SixCountDesktop.dll", "SixCountConnector.exe",
                        "SixCountWeChatAdapter/SixCountWeChatAdapter.exe"}}
SERVER_ENTRIES = {"src", "tools", "web", "knowledge", "data"}


def version_key(value):
    if not isinstance(value, str) or not VERSION.fullmatch(value):
        raise ValueError("版本号须采用 1.2.3 格式")
    result = tuple(map(int, value.split(".")))
    if any(part > 65534 for part in result):
        raise ValueError("版本号各段不能超过 65534")
    return result


def release_root():
    value = os.getenv("SIXCOUNT_RELEASE_ROOT")
    return Path(value) if value else None


def maintenance():
    root = release_root()
    return root is not None and (root / "maintenance").exists()


def ready(service):
    folder = os.getenv("SIXCOUNT_RELEASE_READY")
    if folder:
        (Path(folder) / service).touch()


def copy_bounded(source, output, length):
    digest = hashlib.sha256()
    left = length
    while left:
        block = source.read(min(left, MIB))
        if not block:
            raise ValueError("更新包传输中断")
        output.write(block)
        digest.update(block)
        left -= len(block)
    return digest.hexdigest()


def release_signature(key, message, signature=None):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa

    if signature is None:
        private = serialization.load_pem_private_key(key, password=None)
        if not isinstance(private, rsa.RSAPrivateKey) or private.key_size < 2048:
            raise ValueError("请使用至少 2048 位的 RSA 发布私钥")
        return private.sign(message, padding.PKCS1v15(), hashes.SHA256())
    public = serialization.load_pem_public_key(key)
    if not isinstance(public, rsa.RSAPublicKey) or public.key_size < 2048:
        raise ValueError("发布公钥无效")
    try:
        public.verify(signature, message, padding.PKCS1v15(), hashes.SHA256())
    except InvalidSignature as exc:
        raise ValueError("更新包签名无效") from exc


def describe(raw):
    info = json.loads(raw)
    if (not isinstance(info, dict) or info.keys() != {"format", "kind", "version", "size", "sha256"}
            or type(info["format"]) is not int or info["format"] != 1 or info["kind"] not in KINDS
            or type(info["size"]) is not int or not 0 < info["size"] <= MAX_PACKAGE
            or not isinstance(info["sha256"], str) or not HASH.fullmatch(info["sha256"])):
        raise ValueError("更新包清单无效")
    version_key(info["version"])
    return info


def unpack(payload, target, kind):
    """Extract regular files only into a new, private program directory."""
    with zipfile.ZipFile(payload) as archive:
        entries = archive.infolist()
        if len(entries) > 30000 or sum(item.file_size for item in entries) > MAX_EXPANDED:
            raise ValueError("更新包解压后过大")
        paths, files = set(), set()
        for item in entries:
            name = item.filename.rstrip("/")
            parts = name.split("/")
            top = parts[0]
            if (item.orig_filename != item.filename or not name or "\\" in name or "\x00" in name
                    or any(part in ("", ".", "..") or part[-1] in " ." or re.search(r'[<>:"|?*\x00-\x1f]', part)
                           or re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])", part.split(".")[0])
                           for part in parts)
                    or (item.external_attr >> 28) not in (0, 4, 8)
                    or (kind == "server" and top not in SERVER_ENTRIES)
                    or any(part.casefold() in ("local", ".git", ".env", "__pycache__", "server-data", "user-data") for part in parts)
                    or (kind == "server" and Path(name).suffix.lower() in (".db", ".sqlite", ".sqlite3", ".pem", ".key", ".pfx"))):
                raise ValueError("更新包含无效文件路径或数据文件")
            key = name.casefold()
            if key in paths:
                raise ValueError("更新包有重名文件")
            paths.add(key)
            if item.is_dir():
                continue
            files.add(name)
            if target is not None:
                path = target.joinpath(*PurePosixPath(name).parts)
                path.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(item) as source, path.open("xb") as output:
                    copy_bounded(source, output, item.file_size)
                    if source.read(1):
                        raise ValueError("更新包文件大小无效")
        file_keys = {name.casefold() for name in files}
        if any(any(parent.as_posix().casefold() in file_keys for parent in PurePosixPath(name).parents) for name in files):
            raise ValueError("更新包路径与文件重叠")
        if not REQUIRED[kind] <= files:
            raise ValueError("更新包缺少运行组件")


class ReleaseStore:
    def __init__(self, root):
        self.root = Path(root)

    @contextmanager
    def edit(self):
        with closing(sqlite3.connect(self.root / "releases.sqlite3")) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS state (slot INTEGER PRIMARY KEY, body TEXT NOT NULL)")
            row = db.execute("SELECT body FROM state WHERE slot=1").fetchone()
            state = json.loads(row[0]) if row else {"phase": "idle"}
            yield state
            body = json.dumps(state, ensure_ascii=False)
            if row is None or body != row[0]:
                db.execute("INSERT INTO state VALUES (1, ?) ON CONFLICT(slot) DO UPDATE SET body=excluded.body", (body,))

    def state(self):
        with self.edit() as state:
            return state.copy()

    def artifact(self, digest):
        if not isinstance(digest, str) or not HASH.fullmatch(digest):
            raise ValueError("发布标识无效")
        return self.root / "packages" / digest

    def public_key(self):
        path = Path(os.getenv("SIXCOUNT_RELEASE_PUBLIC_KEY") or self.root / "public.pem")
        try:
            return path.read_bytes()
        except FileNotFoundError as error:
            raise ValueError("请先配置可信的发布公钥") from error

    def stage(self, kind, source, length):
        if kind not in KINDS or not 0 < length <= MAX_PACKAGE + MIB:
            raise ValueError("更新包大小无效")
        with TemporaryDirectory(prefix="upload-", dir=self.root) as temp:
            folder = Path(temp)
            envelope = folder / "upload.zip"
            with envelope.open("xb") as output:
                copy_bounded(source, output, length)
            with zipfile.ZipFile(envelope) as package:
                if sorted(package.namelist()) != ["package.zip", "release.json", "release.sig"]:
                    raise ValueError("请选择 SixCount 签名发布包")
                if package.getinfo("release.json").file_size > 4096 or package.getinfo("release.sig").file_size > 1024:
                    raise ValueError("更新包签名或清单过大")
                raw, signature = package.read("release.json"), package.read("release.sig")
                release_signature(self.public_key(), raw, signature)
                info = describe(raw)
                if info["kind"] != kind or package.getinfo("package.zip").file_size != info["size"]:
                    raise ValueError("发布类型或包大小不符")
                candidate = folder / "validated"
                candidate.mkdir()
                payload = candidate / "package.zip"
                with package.open("package.zip") as content, payload.open("xb") as output:
                    value = copy_bounded(content, output, info["size"])
                if value != info["sha256"]:
                    raise ValueError("更新包内容校验失败")
                unpack(payload, None, kind)
            (candidate / "release.json").write_bytes(raw)
            (candidate / "release.sig").write_bytes(signature)
            artifact = self.artifact(info["sha256"])
            with self.edit() as state:
                if kind == "server" and state["phase"] in ("requested", "updating", "rollback"):
                    raise ValueError("服务器升级正在进行")
                active = state.get(kind + "_active")
                if active and version_key(info["version"]) <= version_key(active["version"]):
                    raise ValueError("只可发布高于当前版本的更新包")
                artifact.parent.mkdir(exist_ok=True)
                if artifact.exists():
                    if (artifact / "release.json").read_bytes() != raw or (artifact / "release.sig").read_bytes() != signature:
                        raise ValueError("发布包版本或内容需要重新构建")
                else:
                    candidate.rename(artifact)
                state[kind + "_staged"] = info
        return info

    def apply(self, kind, digest):
        with self.edit() as state:
            staged, active = state.get(kind + "_staged"), state.get(kind + "_active")
            if not staged or staged["sha256"] != digest:
                raise ValueError("候选版本已变更，请重新查看")
            if active and version_key(staged["version"]) <= version_key(active["version"]):
                if staged == active:
                    return state
                raise ValueError("候选版本低于当前版本")
            if kind == "windows":
                state["windows_active"] = staged
            elif state["phase"] not in ("requested", "updating", "rollback"):
                state.update(phase="requested", detail="正在准备服务器升级")
            return state

    def report(self):
        keys = {"phase", "detail", "server_active", "server_staged", "windows_active", "windows_staged"}
        return {key: value for key, value in self.state().items() if key in keys}

    def catalog(self):
        active = self.state().get("windows_active")
        if not active:
            return {"release": None}
        artifact = self.artifact(active["sha256"])
        return {"release": base64.b64encode((artifact / "release.json").read_bytes()).decode("ascii"),
                "signature": base64.b64encode((artifact / "release.sig").read_bytes()).decode("ascii")}


def make_release(kind, version, folder, private, destination):
    version_key(version)
    folder = folder.resolve(strict=True)
    destination = destination.resolve()
    with TemporaryDirectory(prefix="sixcount-release-") as temp:
        payload = Path(temp) / "package.zip"
        with zipfile.ZipFile(payload, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=3) as archive:
            roots = [folder / name for name in sorted(SERVER_ENTRIES)] if kind == "server" else [folder]
            for source in roots:
                if source.is_symlink():
                    continue
                for directory, child_dirs, filenames in os.walk(source):
                    child_dirs[:] = [name for name in sorted(child_dirs) if name not in ("__pycache__", "local")]
                    for name in sorted(filenames):
                        item = Path(directory) / name
                        if not item.is_symlink() and item.is_file():
                            archive.write(item, item.relative_to(folder).as_posix())
        unpack(payload, None, kind)
        size = payload.stat().st_size
        with payload.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        raw = json.dumps({"format": 1, "kind": kind, "version": version, "sha256": digest, "size": size},
                         separators=(",", ":")).encode()
        describe(raw)
        signature = release_signature(private.read_bytes(), raw)
        with zipfile.ZipFile(destination, "x", compression=zipfile.ZIP_STORED) as envelope:
            envelope.writestr("release.json", raw)
            envelope.writestr("release.sig", signature)
            envelope.write(payload, "package.zip")
        return digest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="制作 SixCount 签名发布包")
    parser.add_argument("kind", choices=KINDS)
    parser.add_argument("version")
    for argument in ("folder", "private", "destination"):
        parser.add_argument(argument, type=Path)
    args = parser.parse_args()
    try:
        print(make_release(args.kind, args.version, args.folder, args.private, args.destination))
    except (OSError, ValueError, zipfile.BadZipFile) as error:
        parser.exit(2, f"{error}\n")
