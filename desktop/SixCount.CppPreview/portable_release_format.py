"""Portable release manifest and the ZIP rules shared by the signer and desktop updater."""

import json
import os
import re
import shutil
import struct
from pathlib import Path, PurePosixPath


MAX_PACKAGE = 512 * 1024**2
MAX_EXPANDED = 2 * 1024**3
MAX_MEMBERS = 30_000
VERSION_FILE = "portable-version.json"
DEPLOYMENT_FILE = "portable-deployment.json"
PORTABLE_EXE = "SixCountCppPreview.exe"
RUNTIME = "local/wechat-adapter-env/Scripts"
RUNTIME_DISTRUST_FILE = f"{RUNTIME}/Lib/codex-rejected-cas.pem"
WORKERS = (
    "desktop_cloud.py", "local_order_formats.py", "local_settlement.py", "local_wechat.py", "local_workbench.py",
    "portable_release_format.py", "portable_settings.py", "portable_update.py", "robot_image_orders.py", "robot_outbox.py",
    "robot_replies.py", "robot_server.py", "robot_capture_rules.py",
)
REQUIRED = frozenset((
    PORTABLE_EXE, "App.xbf", "MainWindow.xbf", "Microsoft.ui.xaml.dll", "Microsoft.UI.pri",
    "Microsoft.WindowsAppRuntime.Bootstrap.dll", "msvcp140.dll", "vcruntime140.dll", VERSION_FILE,
    f"{RUNTIME}/python.exe", f"{RUNTIME}/python3.dll", f"{RUNTIME}/Lib/encodings/__init__.py",
    f"{RUNTIME}/Lib/site-packages/cryptography/__init__.py", f"{RUNTIME}/Lib/site-packages/wechatbot_api/__init__.py",
    f"{RUNTIME}/Lib/site-packages/wechatauto/__init__.py",
    "src/engine.py", "src/sixcount_ledger.py", "tools/recognize.py", "data/财富通38项原始设置.csv",
    *(f"desktop/SixCount.CppPreview/{worker}" for worker in WORKERS
      if worker not in ("portable_settings.py", "robot_capture_rules.py")),
))
PRIVATE_SUFFIXES = frozenset((".db", ".sqlite", ".sqlite3", ".pem", ".key", ".pfx", ".p12", ".cer", ".crt", ".dpapi",
                              ".sqlite-wal", ".sqlite-shm", ".sqlite3-wal", ".sqlite3-shm"))
FORBIDDEN_PARTS = frozenset((".git", ".env", "__pycache__", "server-data", "user-data", "outbox", "portable-versions"))
CONFIG_FILES = frozenset(("wechat-adapter.json", "desktop-selection.json", "connection.json", "desktop-connection.json",
                          "capture-connection.json", "credentials.json", "secrets.json"))
DEPLOYMENT_WORKER = "desktop/SixCount.CppPreview/portable_settings.py"
INVALID_NAME = re.compile(r'[<>:"|?*\x00-\x1f]')
DEVICE_NAME = re.compile(r"(?i:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])")


def version_key(version):
    if not isinstance(version, str) or not re.fullmatch(r"(0|[1-9][0-9]{0,4})(\.(0|[1-9][0-9]{0,4})){2}", version):
        raise ValueError("invalid portable version")
    result = tuple(map(int, version.split(".")))
    if any(part > 65534 for part in result):
        raise ValueError("portable version component out of range")
    return result


def unique_json(raw):
    def object_pairs(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate JSON member")
        return result
    return json.loads(raw, object_pairs_hook=object_pairs)


def describe(raw):
    info = unique_json(raw)
    if (not isinstance(info, dict) or info.keys() != {"format", "kind", "version", "size", "sha256"}
            or type(info["format"]) is not int or info["format"] != 1 or info["kind"] != "portable"
            or type(info["size"]) is not int or not 0 < info["size"] <= MAX_PACKAGE
            or not isinstance(info["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", info["sha256"])):
        raise ValueError("invalid portable release manifest")
    version_key(info["version"])
    return info


def read_version(raw):
    if len(raw) > 512:
        raise ValueError("oversized portable version file")
    content = unique_json(raw)
    if not isinstance(content, dict) or content.keys() != {"version"}:
        raise ValueError("invalid installed portable version")
    version_key(content["version"])
    return content["version"]


def valid_path(name):
    parts = name.split("/")
    folded = [part.casefold() for part in parts]
    return (all(part and part not in (".", "..") and part[-1] not in " ." and not INVALID_NAME.search(part)
                and not DEVICE_NAME.fullmatch(part.split(".")[0]) for part in parts)
            and "\\" not in name and not any(part in FORBIDDEN_PARTS or part.startswith(".env.") for part in folded)
            and ("local" not in folded or (folded[:3] == RUNTIME.casefold().split("/") and "local" not in folded[3:]))
            and folded[-1] not in CONFIG_FILES
            and (PurePosixPath(name).suffix.casefold() not in PRIVATE_SUFFIXES or name == RUNTIME_DISTRUST_FILE))


def filesystem_path(path):
    """Use native absolute Windows paths for archives whose members exceed MAX_PATH."""
    if os.name != "nt":
        return path
    name = os.path.abspath(path)
    if name.startswith("\\\\?\\"):
        return Path(name)
    if name.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + name[2:])
    return Path("\\\\?\\" + name)


def unpack(archive, destination, version):
    entries = archive.infolist()
    if len(entries) > MAX_MEMBERS or sum(entry.file_size for entry in entries) > MAX_EXPANDED:
        raise ValueError("portable archive exceeds its limits")
    paths, files = {}, set()
    for entry in entries:
        name = entry.filename.rstrip("/")
        if (entry.orig_filename != entry.filename or not valid_path(name) or entry.flag_bits & 1
                or (entry.external_attr >> 28) not in (0, 4, 8) or entry.external_attr & 0x0400):
            raise ValueError("invalid portable archive entry")
        if name.casefold() in paths:
            raise ValueError("duplicate portable archive entry")
        paths[name.casefold()] = name
        if not entry.is_dir():
            files.add(name)
    file_names = {name.casefold() for name in files}
    for name in tuple(paths.values()):
        for parent in PurePosixPath(name).parents:
            ancestor = parent.as_posix()
            folded = ancestor.casefold()
            if ancestor != "." and (folded in file_names or paths.get(folded, ancestor) != ancestor):
                raise ValueError("portable archive path overlaps a file or differently cased directory")
            if ancestor != ".":
                paths.setdefault(folded, ancestor)
    deployment_entry = paths.get(DEPLOYMENT_FILE.casefold())
    if not REQUIRED <= files or (deployment_entry is not None
                                 and (deployment_entry != DEPLOYMENT_FILE or DEPLOYMENT_WORKER not in files)):
        raise ValueError("portable archive is missing required files")
    with archive.open(VERSION_FILE) as marker:
        if read_version(marker.read(513)) != version:
            raise ValueError("embedded portable version does not match the signed release")
    if deployment_entry is not None:
        with archive.open(DEPLOYMENT_FILE) as marker:
            raw = marker.read(513)
        if len(raw) > 512:
            raise ValueError("oversized portable deployment file")
        deployment = unique_json(raw)
        if (not isinstance(deployment, dict) or deployment.keys() != {"deployment_id"}
                or not isinstance(deployment["deployment_id"], str)
                or not re.fullmatch("[0-9a-f]{32}", deployment["deployment_id"])):
            raise ValueError("invalid portable deployment file")
    if RUNTIME_DISTRUST_FILE in files:
        with archive.open(RUNTIME_DISTRUST_FILE) as file:
            trust_policy = file.read(65537)
        if len(trust_policy) > 65536 or not re.fullmatch(
                rb"(?:-----BEGIN TRUSTED CERTIFICATE-----\r?\n[A-Za-z0-9+/=\r\n]+-----END TRUSTED CERTIFICATE-----\s*)+",
                trust_policy.strip()):
            raise ValueError("invalid bundled Python distrust certificate file")
    for executable in (PORTABLE_EXE, f"{RUNTIME}/python.exe"):
        with archive.open(executable) as file:
            head = file.read(4096)
        offset = struct.unpack_from("<I", head, 0x3C)[0] if len(head) >= 64 else 0
        if head[:2] != b"MZ" or offset < 64 or head[offset:offset + 6] != b"PE\0\0\x64\x86":
            raise ValueError("portable startup component is not a Windows x64 executable")
    if destination is not None:
        destination = filesystem_path(destination)
        for name in sorted(files):
            target = destination.joinpath(*PurePosixPath(name).parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(name) as source, target.open("xb") as output:
                shutil.copyfileobj(source, output, 1024 * 1024)
