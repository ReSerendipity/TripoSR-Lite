<#
TRI-05: 一键安装/预检 TripoSR 外部运行时。

只在本机执行固定路径的 python/pip；不会下载模型权重，也不会触发推理。
用法：
  powershell -ExecutionPolicy Bypass -File scripts/install_runtime.ps1 -CheckOnly
  powershell -ExecutionPolicy Bypass -File scripts/install_runtime.ps1
#>
[CmdletBinding()]
param(
    [switch]$CheckOnly,
    [string]$Python = "python"
)

$ErrorActionPreference = "Stop"
$project = Split-Path -Parent $PSScriptRoot
$manifestPath = Join-Path $project "runtimes\triposr\runtime.json"
if (-not (Test-Path -LiteralPath $manifestPath)) {
    Write-Error "MANIFEST_MISSING: $manifestPath"
    exit 2
}
$manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
$venvPython = Join-Path $project ".venv\Scripts\python.exe"
if ($Python -eq "python" -and (Test-Path -LiteralPath $venvPython)) {
    $pythonPath = $venvPython
} else {
    $pythonPath = (Get-Command $Python -ErrorAction SilentlyContinue).Source
}
if (-not $pythonPath) {
    Write-Error "PYTHON_MISSING: $Python"
    exit 2
}

$version = & $pythonPath -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"
if ($LASTEXITCODE -ne 0 -or [version]$version -lt [version]"3.10" -or [version]$version -ge [version]"3.13") {
    Write-Error "PYTHON_VERSION: need >=3.10,<3.13, got $version"
    exit 2
}

$upstream = Join-Path $project $manifest.upstream.path
if (-not (Test-Path -LiteralPath (Join-Path $upstream "run.py"))) {
    Write-Error "UPSTREAM_MISSING: $($manifest.upstream.path)"
    exit 2
}
$gitDir = Join-Path $upstream ".git"
if (Test-Path -LiteralPath $gitDir) {
    $commit = (& git -C $upstream rev-parse HEAD 2>$null).Trim()
    if ($LASTEXITCODE -ne 0 -or $commit -ne $manifest.upstream.commit) {
        Write-Error "UPSTREAM_COMMIT: expected $($manifest.upstream.commit), got $commit"
        exit 2
    }
}

$trimesh = & $pythonPath -c "import trimesh; print(trimesh.__version__)" 2>$null
if ($LASTEXITCODE -ne 0 -or $trimesh -ne "5.2.2") {
    if ($CheckOnly) {
        Write-Error "DEPENDENCY_MISSING: trimesh==5.2.2 (got $trimesh)"
        exit 2
    }
    Write-Host "Installing runtime dependencies into $pythonPath"
    & $pythonPath -m pip install --upgrade pip
    foreach ($package in $manifest.python.packages) {
        & $pythonPath -m pip install $package
        if ($LASTEXITCODE -ne 0) {
            Write-Error "DEPENDENCY_INSTALL_FAILED: $package"
            exit 2
        }
    }
}

$preflight = Join-Path $project "scripts\runtime_preflight.py"
& $pythonPath $preflight --root $project
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}
Write-Host "TripoSR runtime preflight passed."
exit 0
