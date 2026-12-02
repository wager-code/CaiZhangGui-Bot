from pathlib import Path
from sysconfig import get_path

root = Path(SPECPATH).resolve().parent
runtime_policy = Path(get_path("stdlib")) / "codex-rejected-cas.pem"
analysis = Analysis(
    [str(root / "tools" / "windows_worker.py")],
    pathex=[str(root)],
    datas=[(str(runtime_policy), ".")] if runtime_policy.is_file() else [],
    excludes=["engine", "sixcount_ledger", "sixcount_policy", "sixcount_report", "sixcount_scenario",
              "src.engine", "src.sixcount_ledger", "src.sixcount_policy", "src.sixcount_report", "src.sixcount_scenario",
              "tools.worker_server", "tools.wechat_connector", "wechatauto", "wechatbot_api"],
)
pyz = PYZ(analysis.pure)
exe = EXE(pyz, analysis.scripts, [], exclude_binaries=True, name="SixCountConnector", console=True, upx=False)
bundle = COLLECT(exe, analysis.binaries, analysis.datas, name="SixCountConnector", upx=False)
