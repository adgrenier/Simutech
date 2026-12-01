<#
One Simutech pass: condense new Raw files, push the new seconds to PI. Output is appended to
<Root>\logs\simutech_YYYY-MM.log; logs older than -KeepLogDays are deleted. Exits with the
program's exit code (0 OK, 1 a Raw file failed or PI rejected values).
Registered by install.ps1 as the scheduled task "Simutech PI push".
#>
param(
    [string]$Root = "C:\Nergica\Simutech",
    [int]$KeepLogDays = 90
)
$ErrorActionPreference = "Stop"
$logs = Join-Path $Root "logs"
New-Item -ItemType Directory -Force $logs | Out-Null
$log = Join-Path $logs ("simutech_{0:yyyy-MM}.log" -f (Get-Date))
$exe = Join-Path $Root "venv\Scripts\simutech-pi-push.exe"
$config = Join-Path $Root "config.json"

# Contained: only the venv's own Python and packages, whatever this account's environment holds
foreach ($v in "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "PYTHONNET_RUNTIME", "PYTHONNET_PYDLL") {
    Remove-Item "Env:$v" -ErrorAction SilentlyContinue
}
$env:PYTHONNOUSERSITE = "1"
$env:PYTHONIOENCODING = "utf-8"

# One run at a time: a run whose task was stopped or timed out leaves its Python processes alive
if (Get-Process | Where-Object { $_.Path -like "$Root\*" }) {
    "==== $(Get-Date -Format s) skipped: a previous run is still going" | Out-File -FilePath $log -Append -Encoding ascii
    exit 0
}
"==== $(Get-Date -Format s) start" | Out-File -FilePath $log -Append -Encoding ascii
# cmd does the redirection: Windows PowerShell 5.1 turns a native program's stderr into errors
cmd /c "`"$exe`" --config `"$config`" >> `"$log`" 2>&1"
$code = $LASTEXITCODE
"==== $(Get-Date -Format s) end, exit $code" | Out-File -FilePath $log -Append -Encoding ascii

Get-ChildItem $logs -Filter "simutech_*.log" |
    Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-$KeepLogDays) } |
    Remove-Item -Force
exit $code
