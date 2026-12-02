param(
    [ValidateSet('Debug', 'Release')]
    [string] $Configuration = 'Release'
)

$ErrorActionPreference = 'Stop'
$vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
$msbuild = & $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -find 'MSBuild\Current\Bin\amd64\MSBuild.exe' | Select-Object -First 1
if (-not $msbuild) {
    throw '未找到包含 x64 C++ 工具的 Visual Studio。'
}

$projectDirectory = $PSScriptRoot
$temporaryDrive = $null
try {
    # MIDLRT can misread an absolute NuGet metadata path with non-ASCII characters.
    if ($projectDirectory -match '[^\x00-\x7f]') {
        foreach ($letter in 'W', 'V', 'U', 'T', 'S') {
            if (Get-PSDrive -Name $letter -ErrorAction SilentlyContinue) {
                continue
            }
            $candidate = "${letter}:"
            & subst.exe $candidate (Split-Path -Parent $PSScriptRoot)
            if ($LASTEXITCODE -eq 0) {
                $temporaryDrive = $candidate
                $projectDirectory = Join-Path "$candidate\" (Split-Path -Leaf $PSScriptRoot)
                break
            }
        }
        if (-not $temporaryDrive) {
            throw '无法为 WinUI 构建分配临时盘符。'
        }
    }

    $projectFile = Join-Path $projectDirectory 'SixCountCppPreview.vcxproj'
    & $msbuild $projectFile /restore "/p:Configuration=$Configuration" /p:Platform=x64 /nologo /verbosity:minimal
    if ($LASTEXITCODE -ne 0) {
        throw "C++ 预览构建失败（退出码 $LASTEXITCODE）。"
    }
    Get-Item -LiteralPath (Join-Path $PSScriptRoot "bin\x64\$Configuration\SixCountCppPreview.exe")
}
finally {
    if ($temporaryDrive) {
        & subst.exe $temporaryDrive /d
    }
}
