"""Compose a server-only Ubuntu archive from the two product source trees."""

import argparse
import json
from pathlib import Path
import shutil
import sys
import tarfile
from tempfile import TemporaryDirectory


HERE = Path(__file__).resolve().parent
SIXCOUNT_TOOLS = ("demo_data.py", "desktop_accounts.py", "draw_sync.py", "https_transport.py", "install_ubuntu.py",
                  "install_ubuntu.sh", "deploy.ubuntu.example.json", "ledger_backup.py", "listener_status.py",
                  "media_import.py", "online_release.py", "portal.py", "recognize.py", "release_service.py",
                  "serve.py", "wechat_background.py", "wechat_connector.py", "wechat_desktop.py", "wechat_source.py",
                  "wechat_tray.py", "worker_client.py", "worker_server.py")


def copy_file(root, relative, dest):
    path = root / relative
    if not path.is_file() or path.is_symlink() or path.resolve() != path:
        raise ValueError(f"程序文件缺失或包含链接 {relative}")
    target = dest / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(path, target)


def build(sixcount, finance, output, client_key, server_key):
    sys.path.insert(0, str(finance / "tools"))
    from build_server_install import build_installer, server_files

    with TemporaryDirectory(prefix="6syun-build-") as temp:
        stage = Path(temp).resolve()
        finance_program = stage / "finance-program"
        for file in server_files(finance):
            copy_file(finance, file.relative_to(finance), finance_program)
        for name in ("install.sh", "caizhanggui.service", "caizhanggui-backup.service", "caizhanggui-backup.timer"):
            copy_file(finance, Path("server/deploy") / name, finance_program)
        # Keep the product version while leaving the old deployment identity out of this package.
        version_file = Path("data/app-version.json")
        version = json.loads((finance / version_file).read_text(encoding="utf-8-sig"))["version"]
        (finance_program / version_file).write_text(json.dumps({"version": version}), encoding="utf-8")

        bundle = stage / "6syun-server"
        suite = bundle / "suite"
        for name in ("suite.py", "product.py", "configure.py", "install.sh", "README.md", "knowledge.example.json"):
            copy_file(HERE, Path(name), suite)
        package = bundle / "sixcount"
        for path in [*sorted((sixcount / "src").glob("*.py")), *sorted((sixcount / "web").glob("*")),
                     *(sixcount / "tools" / name for name in SIXCOUNT_TOOLS),
                     sixcount / "data/财富通38项原始设置.csv", sixcount / "data/玩法索引.json"]:
            copy_file(sixcount, path.relative_to(sixcount), package)
        (package / "knowledge").mkdir()
        build_installer(finance_program, bundle / "finance-install.sh", client_key, server_key)
        with tarfile.open(output, "x:gz") as archive:
            archive.add(bundle, arcname=bundle.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sixcount", type=Path, default=HERE.parent)
    parser.add_argument("--finance", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--finance-client-public", type=Path)
    parser.add_argument("--finance-server-public", type=Path)
    args = parser.parse_args()
    build(args.sixcount.resolve(), args.finance.resolve(), args.output, args.finance_client_public, args.finance_server_public)
