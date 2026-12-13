# Starts the dashboard now and at every Windows sign-in. Remove: .\autostart.ps1 -Remove
param([switch]$Remove)
$link = Join-Path ([Environment]::GetFolderPath('Startup')) 'agentops dashboard.lnk'
if ($Remove) {
    Remove-Item $link -ErrorAction SilentlyContinue
    "removed: $link"
    return
}
$pythonw = (Get-Command pythonw.exe -ErrorAction Stop | Select-Object -First 1).Source
$s = (New-Object -ComObject WScript.Shell).CreateShortcut($link)
$s.TargetPath = $pythonw
$s.Arguments = '"' + (Join-Path $PSScriptRoot 'dashboard.py') + '"'
$s.WorkingDirectory = $PSScriptRoot
$s.Save()
Start-Process $link
Start-Sleep -Seconds 3
"created: $link -> $pythonw"
"page status: " + (Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8777).StatusCode
