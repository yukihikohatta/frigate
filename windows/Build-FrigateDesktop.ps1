param([string]$DataDirectory, [switch]$SkipStage)
$ErrorActionPreference = 'Stop'
$out = Join-Path $PSScriptRoot 'dist\Frigate'
$runtime = Join-Path $PSScriptRoot '.runtime'
$zip = Join-Path $runtime 'sdk.zip'
$version = '1.0.3856.49'
$sdk = Join-Path $runtime "webview-$version"
if (!(Test-Path $zip)) {
    Invoke-WebRequest "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/$version/microsoft.web.webview2.$version.nupkg" -OutFile $zip
}
if ((Get-FileHash $zip).Hash -ne 'BC0F76EB911B569838DC4AA8F8D325269B966BEDB592863D26211AEF3A099F1A') {
    throw 'Unexpected WebView2 package checksum'
}
if (!(Test-Path $sdk)) { Expand-Archive $zip $sdk }
if (!$SkipStage) {
    & "$runtime\python\python.exe" "$PSScriptRoot\stage_desktop.py"
    if ($LASTEXITCODE) { throw 'Runtime staging failed' }
}
if (!(Test-Path "$out\app\windows\run_frigate.py")) { throw 'Missing staged recorder' }
foreach ($name in 'Core','WinForms') {
    Copy-Item "$sdk\lib\net462\Microsoft.Web.WebView2.$name.dll" $out -Force
}
Copy-Item "$sdk\runtimes\win-x64\native\WebView2Loader.dll" $out -Force
foreach ($name in 'LICENSE','NOTICE') {
    Copy-Item "$sdk\$name.txt" "$out\WebView2-$name.txt" -Force
}
$icon = (Get-ChildItem "$out\app\web\dist\assets\favicon-*.ico" | Select-Object -First 1).FullName
& "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /target:winexe /platform:x64 /optimize+ "/win32icon:$icon" "/out:$out\Frigate.exe" /r:System.Net.Http.dll /r:System.Windows.Forms.dll /r:System.Drawing.dll "/r:$out\Microsoft.Web.WebView2.Core.dll" "/r:$out\Microsoft.Web.WebView2.WinForms.dll" "$PSScriptRoot\desktop\Frigate.cs"
if ($LASTEXITCODE) { throw 'Desktop compilation failed' }
if ($DataDirectory) {
    (Resolve-Path -LiteralPath $DataDirectory).Path | Set-Content "$out\data-location.txt" -Encoding UTF8
}
Write-Output "$out\Frigate.exe"
