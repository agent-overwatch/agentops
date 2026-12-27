# Starts the dashboard and the watcher now and at every Windows sign-in. Remove: .\autostart.ps1 -Remove
param(
    [string]$Folder = [Environment]::GetFolderPath('Startup'),
    [switch]$NoStart,
    [switch]$Remove
)
function NewLink($path, $target, $arguments, $working, $style) {
    $s = (New-Object -ComObject WScript.Shell).CreateShortcut($path)
    $s.TargetPath = $target
    $s.Arguments = $arguments
    $s.WorkingDirectory = $working
    $s.WindowStyle = $style
    $s.Save()
}
$dashboard = Join-Path $Folder 'agentops dashboard.lnk'
$watcher = Join-Path $Folder 'agentops watcher.lnk'
if ($Remove) {
    foreach ($link in @($dashboard, $watcher)) {
        if (Test-Path -LiteralPath $link) {
            Remove-Item -LiteralPath $link -ErrorAction SilentlyContinue
            "removed: $link"
        }
    }
    return
}
$pythonw = (Get-Command pythonw.exe -ErrorAction Stop | Select-Object -First 1).Source
$python = (Get-Command python.exe -ErrorAction Stop | Select-Object -First 1).Source
NewLink $dashboard $pythonw ('"' + (Join-Path $PSScriptRoot 'dashboard.py') + '"') $PSScriptRoot 1
"created: $dashboard -> $pythonw"
NewLink $watcher $python ('"' + (Join-Path $PSScriptRoot 'loop.py') + '" --watch') $PSScriptRoot 7
"created: $watcher -> $python"
if (-not $NoStart) {
    Start-Process $dashboard
    Start-Process $watcher
    Start-Sleep -Seconds 3
    "page status: " + (Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8777).StatusCode
}
