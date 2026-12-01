<#
Installs or upgrades Simutech on the script server and registers the scheduled task
"Simutech PI push" (every -EveryMinutes, as -ServiceAccount, DISABLED unless -Enable).

Self-contained under -Root, so other Pythons on the server (Anaconda included) are not touched:
  - Python is installed to <Root>\python313 only if missing: no PATH change, no py launcher,
    no .py file association. The installer must be signed by the Python Software Foundation.
  - Packages go only into <Root>\venv (pip is told to refuse anything else), at the versions
    pinned in requirements.lock.
  - Inherited PYTHONPATH / PYTHONHOME / pip user settings are ignored, here and in run.ps1.

The server config.json is written once (server_config.py): Logger folders on the local path of
the Donnees_Script_Projet share when this server hosts it (else the share, or -DataRoot).

-Root is locked down: Administrators and SYSTEM full control, the service account read
(write only in output\ and logs\), no inherited rights, so other users cannot change the code
the task runs.

Run in an elevated Windows PowerShell from the repository's deploy folder, e.g. with the
repository cloned to C:\Nergica\Simutech\repo:

    .\install.ps1 -ServiceAccount EOLIEN\svc-simutech

Upgrade: git pull, then run it again; config.json, output\ and logs\ are kept.
See docs/deploy-service.md.
#>
param(
    [Parameter(Mandatory = $true)] [string]$ServiceAccount,
    [string]$Root = "C:\Nergica\Simutech",
    [string]$PythonVersion = "3.13.14",
    [string]$PythonInstaller = "",  # local python-<version>-amd64.exe; else downloaded from python.org
    [string]$PythonSource = "",     # python.exe of an installed python.org Python 3.13 to copy; default: see step 2
    [string]$Wheelhouse = "",       # folder of downloaded wheels (incl. setuptools) for a server without internet
    [string]$DataRoot = "",         # folder holding 0373-03\Logger_Data; default: see step 4
    [int]$EveryMinutes = 10,
    [switch]$Enable
)
$ErrorActionPreference = "Stop"
$TaskName = "Simutech PI push"
$Repo = (Resolve-Path "$PSScriptRoot\..").Path
if ($Repo.TrimEnd("\") -ieq [IO.Path]::GetFullPath($Root).TrimEnd("\")) {
    throw "The repository is in $Root itself, where config.json, venv and output go. Clone it to $Root\repo."
}
$ProgressPreference = "SilentlyContinue"  # the Windows PowerShell 5.1 progress bar slows downloads a lot
foreach ($v in "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "PIP_USER", "PIP_TARGET", "PIP_PREFIX") {
    Remove-Item "Env:$v" -ErrorAction SilentlyContinue
}
$env:PYTHONNOUSERSITE = "1"
$env:PIP_REQUIRE_VIRTUALENV = "1"  # pip refuses to install outside a virtual environment
$offline = @()
if ($Wheelhouse) { $offline = @("--no-index", "--find-links", $Wheelhouse) }

# 1. Folders and rights (SIDs, so a French Windows works too): Administrators and SYSTEM full,
#    the service account read everywhere and modify in output\ and logs\, nothing inherited
#    from C:\ (where ordinary users may write)
foreach ($d in @($Root, "$Root\output", "$Root\logs")) { New-Item -ItemType Directory -Force $d | Out-Null }
icacls $Root /inheritance:r /grant:r "*S-1-5-32-544:(OI)(CI)F" "*S-1-5-18:(OI)(CI)F" "${ServiceAccount}:(OI)(CI)RX" | Out-Null
if ($LASTEXITCODE) { throw "setting rights on $Root failed (is $ServiceAccount a valid account?)" }
foreach ($d in "$Root\output", "$Root\logs") { icacls $d /grant "${ServiceAccount}:(OI)(CI)M" | Out-Null }

# 2. Private Python in <Root>\python313, only if missing. If a python.org Python 3.13 is already
#    installed (-PythonSource, else the one registered for 3.13), it is copied there without its
#    site-packages: the python.org installer cannot add a second 3.13, and a copy keeps working
#    whatever happens to the original or its folder rights. Otherwise it is installed there.
$python = "$Root\python313\python.exe"
if (-not $PythonSource -and -not (Test-Path $python)) {
    foreach ($hive in "HKLM:", "HKCU:") {
        $ip = Get-ItemProperty "$hive\SOFTWARE\Python\PythonCore\3.13\InstallPath" -ErrorAction SilentlyContinue
        if ($ip -and $ip.ExecutablePath -and (Test-Path $ip.ExecutablePath) -and $ip.ExecutablePath -notmatch "WindowsApps") {
            $PythonSource = $ip.ExecutablePath
            break
        }
    }
}
if ($PythonSource -and -not (Test-Path $python)) {
    $src = Split-Path (Resolve-Path $PythonSource).Path
    if ((Test-Path "$src\conda-meta") -or $src -match "conda") { throw "$PythonSource is a conda Python; pass a python.org one." }
    $sig = Get-AuthenticodeSignature $PythonSource
    if ($sig.Status -ne "Valid" -or $sig.SignerCertificate.Subject -notmatch "Python Software Foundation") {
        throw "$PythonSource is not signed by the Python Software Foundation ($($sig.Status))."
    }
    $ver = & $PythonSource -I -c "import sys; print('%d.%d' % sys.version_info[:2])"
    if ($ver -ne "3.13") { throw "$PythonSource is Python $ver; 3.13 is needed." }
    robocopy $src "$Root\python313" /E /XD site-packages __pycache__ /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "copying $src to $Root\python313 failed (robocopy $LASTEXITCODE)" }
    Write-Host "Python 3.13 copied from $src to $Root\python313"
}
if (-not (Test-Path $python)) {
    # Never run the python.org installer over an existing 3.13: it would Modify that installation
    # with the options below (removing its launcher, PATH entry, tcl/tk...)
    $existing = Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*",
        "HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*",
        "HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*" -ErrorAction SilentlyContinue |
        Where-Object { $_.DisplayName -like "Python 3.13*" }
    if ($existing) {
        throw "Python 3.13 is already installed ($(@($existing.DisplayName)[0])) but was not found to copy. Pass its python.exe with -PythonSource."
    }
    if (-not $PythonInstaller) {
        $PythonInstaller = "$env:TEMP\python-$PythonVersion-amd64.exe"
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        Invoke-WebRequest "https://www.python.org/ftp/python/$PythonVersion/python-$PythonVersion-amd64.exe" `
            -OutFile $PythonInstaller -UseBasicParsing
    }
    $sig = Get-AuthenticodeSignature $PythonInstaller
    if ($sig.Status -ne "Valid" -or $sig.SignerCertificate.Subject -notmatch "Python Software Foundation") {
        throw "$PythonInstaller is not signed by the Python Software Foundation ($($sig.Status))."
    }
    $p = Start-Process $PythonInstaller -Wait -PassThru -ArgumentList @(
        "/quiet", "InstallAllUsers=1", "TargetDir=`"$Root\python313`"", "PrependPath=0", "AppendPath=0",
        "Include_launcher=0", "InstallLauncherAllUsers=0", "AssociateFiles=0", "Shortcuts=0",
        "Include_doc=0", "Include_test=0", "Include_tcltk=0", "Include_pip=1")
    if ($p.ExitCode -ne 0) { throw "Python installer exited with $($p.ExitCode)." }
    if (-not (Test-Path $python)) {
        throw "The Python installer put nothing in $Root\python313: a Python 3.13 is probably installed already. Pass its python.exe with -PythonSource."
    }
}

# 3. venv (only if missing), pinned dependencies, then this package. On an upgrade, stop the task
#    and any run still going first (stopping a task leaves its Python processes alive), or pip
#    cannot replace files in use
if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
}
Get-Process | Where-Object { $_.Path -like "$Root\*" } | Stop-Process -Force
$venvPy = "$Root\venv\Scripts\python.exe"
if (-not (Test-Path $venvPy)) { & $python -m venv "$Root\venv"; if ($LASTEXITCODE) { throw "venv creation failed" } }
& $venvPy -m pip install --disable-pip-version-check -r "$PSScriptRoot\requirements.lock" @offline
if ($LASTEXITCODE) { throw "installing requirements.lock failed" }
& $venvPy -m pip install --disable-pip-version-check --no-deps --force-reinstall $Repo @offline
if ($LASTEXITCODE) { throw "installing simutech failed" }
Copy-Item "$PSScriptRoot\run.ps1" "$Root\run.ps1" -Force

# 4. Config: written once from the repository's (never overwritten; delete it to regenerate).
#    Logger data: local path of the Donnees_Script_Projet share if this server hosts it, else the
#    share itself (the service account has no M: drive).
$config = "$Root\config.json"
if (-not (Test-Path $config)) {
    if (-not $DataRoot) {
        $share = Get-SmbShare -Name "Donnees_Script_Projet" -ErrorAction SilentlyContinue
        $DataRoot = if ($share) { $share.Path } else { "\\192.168.80.28\Donnees_Script_Projet" }
    }
    & $venvPy "$PSScriptRoot\server_config.py" "$Repo\config.json" $config $DataRoot "$Root\output"
    if ($LASTEXITCODE) { throw "server config not written; pass -DataRoot <folder holding 0373-03\Logger_Data>" }
}
if (Select-String -Path $config -Pattern '"M:/' -Quiet) {
    throw "$config still uses the M: drive, which the service account does not have."
}

# 5. AF SDK and PI server reachable (read only, as the installing account)
& $venvPy -c "import json,sys; from simutech.pi_push import PIWriter; c=json.load(open(sys.argv[1],encoding='utf-8-sig')); PIWriter(c['pi_server']); print('PI server', c['pi_server'], 'reachable')" $config
if ($LASTEXITCODE) { throw "PI check failed: is PI AF Client installed with the PI server in its known servers?" }

# 6. Scheduled task, first start 2 minutes past midnight, then every $EveryMinutes
$cred = Get-Credential -UserName $ServiceAccount -Message "Password of $ServiceAccount (runs the task)"
$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$Root\run.ps1`" -Root `"$Root`""
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).Date.AddMinutes(2) `
    -RepetitionInterval (New-TimeSpan -Minutes $EveryMinutes)
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Hours 1)
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -User $cred.UserName -Password $cred.GetNetworkCredential().Password -RunLevel Limited -Force | Out-Null
# Disabled by default so the server never runs alongside another copy (e.g. a PC) before cutover
if ($Enable) { Enable-ScheduledTask -TaskName $TaskName | Out-Null } else { Disable-ScheduledTask -TaskName $TaskName | Out-Null }
Write-Host "Task '$TaskName' registered ($(if ($Enable) {'enabled'} else {'DISABLED: at cutover, Enable-ScheduledTask then Start-ScheduledTask'}))."
