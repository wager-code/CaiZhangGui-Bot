param([string]$Python = "python", [string]$AdapterPython = "", [ValidatePattern('^(0|[1-9][0-9]{0,4})(\.(0|[1-9][0-9]{0,4})){2}$')][string]$Version = "1.0.0")

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
$buildRoot = Join-Path $repo "local\windows-desktop-build"
$outputRoot = Join-Path $repo "local\windows-desktop-preview"
$label = "{0}-{1}" -f (Get-Date -Format "yyyyMMdd-HHmmss"), [Guid]::NewGuid().ToString("N").Substring(0, 6)
$build = Join-Path $buildRoot $label
$output = Join-Path $outputRoot $label

New-Item -ItemType Directory -Path $build, $output -Force | Out-Null
$previousCache = $env:PYINSTALLER_CONFIG_DIR
$previousDotnet = $env:DOTNET_CLI_HOME
$previousPythonPath = $env:PYTHONPATH
try {
    $env:PYINSTALLER_CONFIG_DIR = Join-Path $build "pyinstaller-cache"
    $env:DOTNET_CLI_HOME = $buildRoot
    $workerArgs = @("-B", "-X", "utf8", "-m", "PyInstaller", "--distpath", $output,
        "--workpath", (Join-Path $build "worker"), (Join-Path $PSScriptRoot "sixcount-connector.spec"))
    & $Python @workerArgs
    if ($LASTEXITCODE -ne 0) { throw "连接器打包失败。" }

    $desktop = Join-Path $output "SixCountConnector"
    if ($AdapterPython) {
        $installerPath = & $Python -B -X utf8 -c "from pathlib import Path; import PyInstaller; print(Path(PyInstaller.__file__).resolve().parent.parent)"
        if ($LASTEXITCODE -ne 0 -or -not $installerPath) { throw "找不到用于打包的 PyInstaller。" }
        $env:PYTHONPATH = if ($previousPythonPath) { "$installerPath;$previousPythonPath" } else { $installerPath }
        $adapterArgs = @("-B", "-X", "utf8", "-m", "PyInstaller", "--distpath", $desktop,
            "--workpath", (Join-Path $build "adapter"), (Join-Path $PSScriptRoot "sixcount-wechat-adapter.spec"))
        & $AdapterPython @adapterArgs
        if ($LASTEXITCODE -ne 0) { throw "微信适配器打包失败。" }
        $env:PYTHONPATH = $previousPythonPath
    }
    $desktopArgs = @("build", (Join-Path $repo "desktop\SixCount.Windows\SixCount.Windows.csproj"), "-c", "Release",
        "--artifacts-path", (Join-Path $build "desktop"), "-o", $desktop, "-p:Version=$Version")
    & dotnet @desktopArgs
    if ($LASTEXITCODE -ne 0) { throw "Windows 窗口构建失败。" }

    Write-Output (Join-Path $desktop "SixCountDesktop.exe")
}
finally {
    $env:PYINSTALLER_CONFIG_DIR = $previousCache
    $env:DOTNET_CLI_HOME = $previousDotnet
    $env:PYTHONPATH = $previousPythonPath
}
