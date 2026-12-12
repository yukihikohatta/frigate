[CmdletBinding()]
param(
    [string]$DataDirectory,
    [switch]$Stop
)

$ErrorActionPreference = 'Stop'
if (-not $DataDirectory) {
    $DataDirectory = Join-Path $PSScriptRoot 'data'
}
$python = Join-Path $PSScriptRoot '.runtime\venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw 'Run windows\Install-Frigate.ps1 before starting Frigate.'
}

$dataPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($DataDirectory)
$runArguments = @((Join-Path $PSScriptRoot 'run_frigate.py'), '--data-dir', $dataPath)
if ($Stop) {
    $runArguments += '--stop'
}

& $python -u @runArguments
exit $LASTEXITCODE
