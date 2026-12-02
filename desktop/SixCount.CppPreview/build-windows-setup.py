"""Build a standalone per-user Windows x64 wizard from a verified fresh portable ZIP."""

import argparse
from hashlib import file_digest
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from portable_release_format import DEPLOYMENT_FILE, VERSION_FILE, read_version, unique_json, unpack


def build(payload, output):
    folder = Path(__file__).resolve().parent
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    with ZipFile(payload) as archive:
        version = read_version(archive.read(VERSION_FILE))
        unpack(archive, None, version)
        namespace = unique_json(archive.read(DEPLOYMENT_FILE))["deployment_id"]
    with payload.open("rb") as stream:
        archive_hash = file_digest(stream, "sha256").hexdigest()
    if output.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent, prefix="compile-setup-") as temporary:
        work = Path(temporary)
        constants = work / "BuildInfo.cs"
        constants.write_text(
            'internal static class BuildInfo {\n'
            f'    public const string Version = "{version}";\n'
            f'    public const string Deployment = "{namespace}";\n'
            f'    public const string Sha256 = "{archive_hash}";\n'
            '}\n', encoding="ascii")
        candidate = work / "Setup.exe"
        maintenance = work / "Maintain.exe"
        command = [str(compiler), "/nologo", "/target:winexe", "/platform:x64", "/optimize+",
                   "/codepage:65001", "/reference:System.Drawing.dll", "/reference:System.Windows.Forms.dll",
                   "/reference:System.IO.Compression.dll", "/reference:Microsoft.CSharp.dll",
                   "/reference:Microsoft.VisualBasic.dll"]
        sources = [str(folder / "WindowsSetup.cs"), str(folder / "WindowsMaintenance.cs"), str(constants)]
        subprocess.run([*command, "/main:MaintenanceEntry", f"/out:{maintenance}", *sources], check=True)
        subprocess.run([*command, "/main:Setup", f"/out:{candidate}", f"/resource:{payload},robot-program.zip",
                        f"/resource:{maintenance},robot-maintenance.exe", *sources], check=True)
        # Copy beside the final artifact so the submitted EXE inherits the distribution ACL.
        published = output.parent / (".windows-setup-" + uuid4().hex + ".tmp")
        try:
            with candidate.open("rb") as compiled, published.open("xb") as final_output:
                shutil.copyfileobj(compiled, final_output)
            published.rename(output)
        finally:
            published.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("payload", type=Path)
    parser.add_argument("output", type=Path)
    arguments = parser.parse_args()
    build(arguments.payload.resolve(strict=True), arguments.output.resolve())
