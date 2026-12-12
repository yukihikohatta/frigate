[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT' -or
    [Runtime.InteropServices.RuntimeInformation]::OSArchitecture -ne 'X64') {
    throw 'This installer requires 64-bit Windows on an x64 processor.'
}

$repo = Split-Path -Parent $PSScriptRoot
$runtime = Join-Path $PSScriptRoot '.runtime'
$downloads = Join-Path $runtime 'downloads'
$models = Join-Path $runtime 'models'
New-Item -Path $downloads, $models -ItemType Directory -Force | Out-Null

function Invoke-Checked {
    param([string]$Executable, [string[]]$Arguments)

    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$(Split-Path -Leaf $Executable) exited with code $LASTEXITCODE."
    }
}

function Get-ReleaseAsset {
    param([string]$Url, [string]$FileName, [string]$Sha256)

    $archive = Join-Path $downloads $FileName
    if ((Test-Path -LiteralPath $archive -PathType Leaf) -and
        ((Get-FileHash -LiteralPath $archive).Hash -eq $Sha256)) {
        return $archive
    }

    Write-Host "Downloading $FileName"
    $partial = "$archive.partial"
    Invoke-Checked 'curl.exe' @(
        '--fail', '--location', '--silent', '--show-error', '--retry', '2',
        '--connect-timeout', '20', '--output', $partial, $Url
    )
    if ((Get-FileHash -LiteralPath $partial).Hash -ne $Sha256) {
        throw "The SHA-256 digest of $FileName did not match the expected value."
    }
    Move-Item -LiteralPath $partial -Destination $archive -Force
    return $archive
}

$python = Join-Path $runtime 'python\python.exe'
if (!(Test-Path -LiteralPath $python -PathType Leaf)) {
    $archive = Get-ReleaseAsset `
        -Url 'https://github.com/astral-sh/python-build-standalone/releases/download/20261201/cpython-3.12.16%2B20261201-x86_64-pc-windows-msvc-install_only_stripped.tar.gz' `
        -FileName 'python.tar.gz' `
        -Sha256 '952f83b16f7e8023bac5e1c48dba9e4c1b9a14d63341eb5433c05869093acb97'
    Invoke-Checked 'tar.exe' @('-xf', $archive, '-C', $downloads)
    Move-Item -LiteralPath (Join-Path $downloads 'python') -Destination (Split-Path $python)
}

$venv = Join-Path $runtime 'venv'
$venvPython = Join-Path $venv 'Scripts\python.exe'
if (!(Test-Path -LiteralPath $venvPython -PathType Leaf)) {
    Invoke-Checked $python @('-m', 'venv', $venv)
}
if (!(Test-Path -LiteralPath (Join-Path $venv 'Lib\site-packages\pip\__main__.py'))) {
    Invoke-Checked $venvPython @('-m', 'ensurepip', '--upgrade')
}

$ffmpeg = Join-Path $runtime 'ffmpeg\bin\ffmpeg.exe'
if (!(Test-Path -LiteralPath $ffmpeg -PathType Leaf)) {
    $archive = Get-ReleaseAsset `
        -Url 'https://github.com/GyanD/codexffmpeg/releases/download/8.0/ffmpeg-8.0-essentials_build.zip' `
        -FileName 'ffmpeg.zip' `
        -Sha256 '647e467caf82b9fa200a562769b5ff4d736aaf725804ed2c64ea9752106fa569'
    Invoke-Checked 'tar.exe' @('-xf', $archive, '-C', $downloads)
    Move-Item -LiteralPath (Join-Path $downloads 'ffmpeg-8.0-essentials_build') `
        -Destination (Join-Path $runtime 'ffmpeg')
}

$go2rtcDir = Join-Path $runtime 'go2rtc'
$go2rtc = Join-Path $go2rtcDir 'go2rtc.exe'
if (!(Test-Path -LiteralPath $go2rtc -PathType Leaf)) {
    $archive = Get-ReleaseAsset `
        -Url 'https://github.com/AlexxIT/go2rtc/releases/download/v1.9.14/go2rtc_win64.zip' `
        -FileName 'go2rtc.zip' `
        -Sha256 'dd4167d75cb04abe618855b7c71f8658bd009f60c1a71835d134d2c11c939907'
    New-Item -Path $go2rtcDir -ItemType Directory -Force | Out-Null
    Invoke-Checked 'tar.exe' @('-xf', $archive, '-C', $downloads, 'go2rtc.exe')
    Move-Item -LiteralPath (Join-Path $downloads 'go2rtc.exe') -Destination $go2rtc
}

$cpuModel = Join-Path $models 'cpu_model.tflite'
if (!(Test-Path -LiteralPath $cpuModel -PathType Leaf)) {
    $asset = Get-ReleaseAsset `
        -Url 'https://raw.githubusercontent.com/google-coral/test_data/release-frogfish/ssdlite_mobiledet_coco_qat_postprocess.tflite' `
        -FileName 'cpu_model.tflite' `
        -Sha256 '90bb33a634e041914cc1819aa5df99818e6c396c4d2db952c0fd7a9cffc4724f'
    Copy-Item -LiteralPath $asset -Destination "$cpuModel.partial"
    Move-Item -LiteralPath "$cpuModel.partial" -Destination $cpuModel
}

$audioModel = Join-Path $models 'cpu_audio_model.tflite'
if (!(Test-Path -LiteralPath $audioModel -PathType Leaf)) {
    $archive = Get-ReleaseAsset `
        -Url 'https://www.kaggle.com/api/v1/models/google/yamnet/tfLite/classification-tflite/1/download' `
        -FileName 'audio_model.tar.gz' `
        -Sha256 '1b971b2132760273a5fb8f5dc504e86783b27853bb3135d555ae06f1e1e365f3'
    Invoke-Checked 'tar.exe' @('-xf', $archive, '-C', $downloads, '1.tflite')
    Move-Item -LiteralPath (Join-Path $downloads '1.tflite') -Destination $audioModel
}

$nodeDir = Join-Path $runtime 'node'
$npm = Join-Path $nodeDir 'npm.cmd'
if (!(Test-Path -LiteralPath $npm -PathType Leaf)) {
    $archive = Get-ReleaseAsset `
        -Url 'https://nodejs.org/dist/v22.23.1/node-v22.23.1-win-x64.zip' `
        -FileName 'node.zip' `
        -Sha256 '7df0bc9375723f4a86b3aa1b7cc73342423d9677a8df4538aca31a049e309c29'
    Invoke-Checked 'tar.exe' @('-xf', $archive, '-C', $downloads)
    Move-Item -LiteralPath (Join-Path $downloads 'node-v22.23.1-win-x64') `
        -Destination $nodeDir
}

$versionFile = Join-Path $repo 'frigate\version.py'
if (!(Test-Path -LiteralPath $versionFile -PathType Leaf)) {
    $version = Select-String -LiteralPath (Join-Path $repo 'Makefile') `
        -Pattern '^VERSION\s*=\s*([\d.]+)\s*$'
    if (!$version) {
        throw 'Could not find the Frigate version in Makefile.'
    }
    Set-Content -LiteralPath $versionFile -Encoding ASCII `
        -Value ('VERSION = "{0}-windows"' -f $version.Matches[0].Groups[1].Value)
}

$savedPath = $env:Path
$savedNpmCache = $env:npm_config_cache
$savedPeeweeBuild = $env:DISABLE_SQLITE_C_EXTENSIONS
try {
    Write-Host 'Installing Python dependencies'
    # Peewee's optional SQLite C extension requires a compiler and SQLite headers.
    $env:DISABLE_SQLITE_C_EXTENSIONS = '1'
    Invoke-Checked $venvPython @(
        '-m', 'pip', 'install', '--disable-pip-version-check', '--progress-bar', 'off',
        '--cache-dir', (Join-Path $runtime 'pip-cache'), '-r',
        (Join-Path $PSScriptRoot 'requirements.txt')
    )
    Invoke-Checked $venvPython @('-m', 'pip', 'check')

    Write-Host 'Building the Frigate web interface'
    $env:Path = $nodeDir + [IO.Path]::PathSeparator + $savedPath
    $env:npm_config_cache = Join-Path $runtime 'npm-cache'
    Push-Location -LiteralPath (Join-Path $repo 'web')
    try {
        Invoke-Checked $npm @('ci', '--prefer-offline', '--no-audit', '--no-fund')
        # The upstream e2e build uses base=/, matching the native server URL.
        Invoke-Checked $npm @('run', 'e2e:build')
    } finally {
        Pop-Location
    }
} finally {
    $env:Path = $savedPath
    $env:npm_config_cache = $savedNpmCache
    $env:DISABLE_SQLITE_C_EXTENSIONS = $savedPeeweeBuild
}

Write-Host 'Native Frigate dependencies and web interface are ready.'
