"""Assemble the native x64 client and its local workers into a portable directory."""

import argparse
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import sysconfig
from importlib.metadata import distribution
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent))
from portable_release_format import PRIVATE_SUFFIXES, RUNTIME_DISTRUST_FILE, VERSION_FILE, WORKERS, version_key
from portable_settings import DEPLOYMENT_FILE, PACKAGED_UPDATE_KEY


PROJECT = Path(__file__).resolve().parent
WORKSPACE = PROJECT.parents[1]
WORKBENCH_FILES = (
    "src/engine.py", "src/input_compat.py", "src/number_categories.py", "src/original_text_formats.py",
    "src/recognition_review.py", "src/sixcount_activity.py", "src/sixcount_commands.py",
    "src/sixcount_import.py", "src/sixcount_ledger.py", "src/sixcount_policy.py", "src/sixcount_rates.py",
    "src/sixcount_report.py", "src/sixcount_scenario.py", "src/sixcount_shared_knowledge.py",
    "src/sixcount_transfer.py", "tools/listener_status.py", "tools/media_import.py", "tools/recognize.py", "tools/wechat_background.py",
    "tools/wechat_connector.py", "tools/wechat_desktop.py", "tools/wechat_source.py", "tools/wechat_tray.py",
    "tools/worker_client.py", "data/财富通38项原始设置.csv",
)
PYTHON_PACKAGES = (
    "wechatbot-api", "wechatauto-replica", "Pillow", "cryptography", "cffi", "pycparser", "pywin32",
    "psutil", "uiautomation", "comtypes", "colorama", "pyperclip", "zstandard", "tzdata",
    "winrt-runtime", "winrt-Windows.Foundation", "winrt-Windows.Foundation.Collections",
    "winrt-Windows.Globalization", "winrt-Windows.Graphics.Imaging", "winrt-Windows.Media.Ocr",
    "winrt-Windows.Storage.Streams", "typing_extensions", "imageio-ffmpeg",
)


def visual_cpp_runtime():
    vswhere = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft Visual Studio/Installer/vswhere.exe"
    result = subprocess.run([
        str(vswhere), "-latest", "-products", "*", "-utf8",
        "-find", r"VC\Redist\MSVC\*\x64\Microsoft.VC143.CRT\msvcp140.dll",
    ], check=True, capture_output=True, encoding="utf-8-sig")
    paths = [Path(line.strip()) for line in result.stdout.splitlines() if line.strip()]
    if not paths:
        raise FileNotFoundError("未找到 Visual C++ x64 运行库。")
    return max(paths, key=lambda path: tuple(int(part) for part in path.parents[2].name.split("."))).parent


def copy_distribution(name, site_packages):
    package = distribution(name)
    root = Path(package.locate_file("")).resolve()
    if not package.files:
        raise ValueError(f"Python 组件缺少已安装文件清单：{name}")
    for entry in package.files:
        relative = Path(entry)
        if relative.is_absolute() or ".." in relative.parts or "__pycache__" in relative.parts or relative.suffix == ".pyc":
            continue
        source = (root / relative).resolve()
        if not source.is_relative_to(root) or not source.is_file():
            raise FileNotFoundError(f"Python 组件文件不可用：{name}/{relative}")
        destination = site_packages / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)


def assemble(output, python_runtime, version="1.0.0", deployment=None, update_public_key=None):
    version_key(version)
    if deployment is not None and not re.fullmatch("[0-9a-f]{32}", deployment):
        raise ValueError("新部署标识须为 32 位小写十六进制字符。")
    if update_public_key is not None:
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat, load_pem_public_key
        from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey

        with update_public_key.open("rb") as source:
            key_input = source.read(8193)
        if len(key_input) > 8192:
            raise ValueError("更新公钥文件过大。")
        key = load_pem_public_key(key_input)
        if not isinstance(key, RSAPublicKey) or not 2048 <= key.key_size <= 8192:
            raise ValueError("更新公钥须为 2048 至 8192 位的 RSA PEM 公钥。")
        key_bytes = key.public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    if sysconfig.get_platform() != "win-amd64" or struct.calcsize("P") != 8:
        raise RuntimeError("请使用 Windows x64 的微信适配 Python 运行打包。")
    output = output.resolve()
    native = PROJECT / "bin/x64/Release"
    base = python_runtime.resolve()
    if output.exists() or output.is_relative_to(native) or output.is_relative_to(base):
        raise ValueError("请指定一个新的打包目录。")
    if not (native / "SixCountCppPreview.exe").is_file():
        raise FileNotFoundError("请先运行 build-preview.ps1 生成 x64 Release。")
    probe = subprocess.run([
        str(base / "python.exe"), "-I", "-B", "-c",
        "import sys, sysconfig; print(sys.implementation.cache_tag, sysconfig.get_platform())",
    ], check=True, capture_output=True, text=True)
    if probe.stdout.strip() != f"{sys.implementation.cache_tag} win-amd64":
        raise ValueError("内置 Python 的版本或架构与微信适配组件不一致。")
    crt = visual_cpp_runtime()
    python_tag = f"python{sys.version_info.major}{sys.version_info.minor}.dll"
    output.parent.mkdir(parents=True, exist_ok=True)

    # A renamed package must inherit the distribution directory's normal Windows access.
    bundle = output.parent / f"caizhanggui-package-{uuid4().hex}"
    bundle.mkdir()
    try:
        shutil.copytree(native, bundle, dirs_exist_ok=True, ignore=shutil.ignore_patterns("*.pdb", "*.lib", "*.exp"))
        runtime = bundle / "local/wechat-adapter-env/Scripts"
        runtime.mkdir(parents=True)
        for name in ("python.exe", "python3.dll", python_tag):
            shutil.copy2(base / name, runtime / name)
        for license_file in base.glob("LICENSE*"):
            if license_file.is_file():
                shutil.copy2(license_file, runtime / license_file.name)
        ignore_python = shutil.ignore_patterns("site-packages", "__pycache__", "*.pyc", "sitecustomize.py", "usercustomize.py",
                                                *("*" + suffix for suffix in PRIVATE_SUFFIXES))
        for name in ("DLLs", "Lib"):
            shutil.copytree(base / name, runtime / name, ignore=ignore_python)
        trust_policy = base / "Lib" / Path(RUNTIME_DISTRUST_FILE).name
        if trust_policy.is_file():
            shutil.copy2(trust_policy, bundle / RUNTIME_DISTRUST_FILE)
        if (base / "tcl").is_dir():
            shutil.copytree(base / "tcl", runtime / "tcl", ignore=ignore_python)
        for source in crt.glob("*.dll"):
            shutil.copy2(source, bundle / source.name)
            shutil.copy2(source, runtime / source.name)
        for name in PYTHON_PACKAGES:
            copy_distribution(name, runtime / "Lib/site-packages")
        subprocess.run([str(runtime / "python.exe"), "-I", "-B", "-c", "import ssl; ssl.create_default_context()"], check=True)

        workers = bundle / PROJECT.relative_to(WORKSPACE)
        workers.mkdir(parents=True)
        for name in WORKERS:
            shutil.copy2(PROJECT / name, workers / name)
        for name in WORKBENCH_FILES:
            destination = bundle / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(WORKSPACE / name, destination)
        (bundle / VERSION_FILE).write_text(json.dumps({"version": version}), encoding="utf-8")
        if deployment:
            (bundle / DEPLOYMENT_FILE).write_text(json.dumps({"deployment_id": deployment}), encoding="utf-8")
        if update_public_key is not None:
            (bundle / PACKAGED_UPDATE_KEY).write_bytes(key_bytes)
        bundle.rename(output)
    finally:
        if bundle.exists() and bundle.resolve() == bundle:
            shutil.rmtree(bundle)
    return output / "SixCountCppPreview.exe"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new directory for the portable client")
    parser.add_argument("--python-runtime", type=Path, required=True, help="verified standalone Windows x64 Python directory")
    parser.add_argument("--version", default="1.0.0", help="portable program version, for example 1.0.1")
    parser.add_argument("--deployment-id", help="new deployment namespace to keep across updates, 32 lowercase hex digits")
    parser.add_argument("--update-public-key", type=Path, help="optional RSA PEM public key to bundle for signed updates")
    arguments = parser.parse_args()
    print(assemble(arguments.output, arguments.python_runtime, arguments.version, arguments.deployment_id,
                   arguments.update_public_key))


if __name__ == "__main__":
    main()
