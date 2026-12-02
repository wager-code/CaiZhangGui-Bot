from importlib.metadata import distribution
from importlib.util import find_spec
from pathlib import Path
from sysconfig import get_path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

root = Path(SPECPATH).resolve().parent
required = ("wechatauto", "wechatbot_api", "psutil", "zstandard")
missing = [module for module in required if find_spec(module) is None]
if missing:
    raise SystemExit("微信适配器缺少本机运行组件：" + ", ".join(missing))

data = []
binaries = []
for module in ("wechatauto", "wechatbot_api"):
    data.extend(collect_data_files(module))
    binaries.extend(collect_dynamic_libs(module))
for package in ("wechatauto-replica", "wechatbot_api", "zstandard"):
    metadata = distribution(package)
    notices = [file for file in metadata.files or ()
               if len(file.parts) >= 3 and file.parts[0].endswith(".dist-info") and file.parts[1] == "licenses"]
    if not notices:
        raise SystemExit(f"微信适配器缺少 {package} 的许可声明")
    data.extend((str(metadata.locate_file(file)), str(Path("licenses", package, *file.parts[2:-1])))
                for file in notices)
binaries.extend(collect_dynamic_libs("uiautomation"))

runtime_policy = Path(get_path("stdlib")) / "codex-rejected-cas.pem"
if runtime_policy.is_file():
    data.append((str(runtime_policy), "."))

analysis = Analysis(
    [str(root / "tools" / "wechat_adapter.py")],
    pathex=[str(root)],
    datas=data,
    binaries=binaries,
    hiddenimports=["wechatbot_api._watchdog", "win32timezone", "zstandard"],
    excludes=["engine", "sixcount_ledger", "sixcount_policy", "sixcount_report", "sixcount_scenario",
              "src.engine", "src.sixcount_ledger", "src.sixcount_policy", "src.sixcount_report", "src.sixcount_scenario",
              "tools.worker_server", "tools.wechat_connector"],
)
pyz = PYZ(analysis.pure)
exe = EXE(pyz, analysis.scripts, [], exclude_binaries=True, name="SixCountWeChatAdapter", console=True, upx=False)
bundle = COLLECT(exe, analysis.binaries, analysis.datas, name="SixCountWeChatAdapter", upx=False)
