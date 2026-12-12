param([string]$Executable = "$PSScriptRoot\..\dist\Frigate\Frigate.exe")
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
$assembly = [Reflection.Assembly]::LoadFrom((Resolve-Path $Executable).Path)
$type = $assembly.GetType('RecorderWindow', $true)
$form = [Activator]::CreateInstance($type, [Reflection.BindingFlags]'Instance,NonPublic', $null, @([string]$env:TEMP), $null)
try {
    $content = $form.Controls[0]
    foreach ($size in @('640,420','1280,800','1920,1080')) {
        $form.Size = [Drawing.Size]$size
        $form.PerformLayout()
        $content.PerformLayout()
        if ($content.Top -ne $form.MainMenuStrip.Bottom -or $content.Bottom -ne $form.ClientSize.Height) {
            throw "Menu overlaps the content or leaves a gap at $size"
        }
        foreach ($child in $content.Controls) {
            if ($child.Bounds -ne $content.ClientRectangle) { throw "Incorrect viewport at $size" }
        }
        Write-Output "Passed $size with menu height $($form.MainMenuStrip.Height)"
    }
} finally {
    $form.Dispose()
}
