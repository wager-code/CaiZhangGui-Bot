import os
from importlib.util import find_spec
from pathlib import Path
from sysconfig import get_path

from PyInstaller.utils.hooks import collect_all, collect_dynamic_libs, collect_submodules

if os.environ.get("SIXCOUNT_DEV_BUILD") != "1":
    raise SystemExit("此配置会包含 SixCount 核心算法。仅用于明确指定的本机开发验收。")

root = Path(SPECPATH).resolve().parent
sdk_data, sdk_binaries, sdk_imports = collect_all("wechatauto")
background_data, background_binaries, background_imports = (
    collect_all("wechatbot_api") if find_spec("wechatbot_api") else ([], [], [])
)
voice_data, voice_binaries, voice_imports = collect_all("vosk") if find_spec("vosk") else ([], [], [])
silk_dir = root / "local" / "silk-codec"
silk_exe = silk_dir / "silk.exe"
silk_licenses = list(silk_dir.glob("LICENSE*"))
silk_binaries = [(str(silk_exe), "silk-codec")] if silk_exe.is_file() else []
runtime_policy = Path(get_path("stdlib")) / "codex-rejected-cas.pem"
runtime_data = [(str(runtime_policy), ".")] if runtime_policy.is_file() else []
analysis = Analysis(
    [str(root / "tools" / "start_sixcount.py")],
    pathex=[str(root), str(root / "src")],
    binaries=[*sdk_binaries, *background_binaries, *voice_binaries, *silk_binaries, *collect_dynamic_libs("uiautomation")],
    datas=[(str(root / "web"), "web"), (str(root / "data"), "data"), *sdk_data, *background_data, *voice_data,
           *((str(file), "silk-codec") for file in silk_licenses), *runtime_data],
    hiddenimports=[*sdk_imports, *background_imports, *voice_imports, *collect_submodules("winrt"), "win32timezone"],
)
pyz = PYZ(analysis.pure)
exe = EXE(pyz, analysis.scripts, [], exclude_binaries=True, name="SixCount", console=True, upx=False)
bundle = COLLECT(exe, analysis.binaries, analysis.datas, name="SixCount", upx=False)
