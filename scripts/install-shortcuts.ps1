$ErrorActionPreference = "Stop"
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$appDir = Split-Path -Parent $scriptDir

$pyw = (Get-Command pythonw -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Source)
if (-not $pyw) {
    $pyw = (Get-Command pyw -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Source)
}
if (-not $pyw) {
    Write-Warning "pythonw.exe not found in PATH. Shortcuts will launch via scripts\launch.bat."
    $target = Join-Path $scriptDir "launch.bat"
    $args = ""
} else {
    $target = $pyw
    $args = "`"$(Join-Path $appDir 'BlackExplorer.pyw')`""
}

$sh = New-Object -ComObject WScript.Shell
$locations = @(
    "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Black Explorer.lnk",
    "$env:USERPROFILE\Desktop\Black Explorer.lnk"
)
foreach ($lnk in $locations) {
    $sc = $sh.CreateShortcut($lnk)
    $sc.TargetPath = $target
    $sc.Arguments = $args
    $sc.WorkingDirectory = $appDir
    $sc.Description = "BlackExplorer - Pure OLED Black Windows File Explorer"
    $sc.IconLocation = "$(Join-Path $appDir 'assets\BlackExplorer.ico'),0"
    $sc.Save()
    Write-Host "Created shortcut: $lnk"
}
Write-Host "Done! Search 'Black Explorer' in Start Menu -> Right-click -> Pin to taskbar."
