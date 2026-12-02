# Installs antmonitor as a Windows app: a dedicated environment under
# %LOCALAPPDATA%\antmonitor (editable install of this repo, so code changes
# apply without reinstalling) plus Start Menu + Desktop shortcuts that launch
# it without a console window.
#
# It uses a uv-managed standalone Python rather than the Microsoft Store
# Python: Store Python runs with a package identity, which makes Windows show
# the Python icon in the taskbar instead of the app's own icon.
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$appHome = Join-Path $env:LOCALAPPDATA "antmonitor"
$venv = Join-Path $appHome "venv"

# Locate uv, bootstrapping it into the repo's dev venv if needed
$uv = (Get-Command uv -ErrorAction SilentlyContinue).Source
if (-not $uv) {
    $devVenv = Join-Path $root ".venv"
    if (-not (Test-Path (Join-Path $devVenv "Scripts\python.exe"))) {
        python -m venv $devVenv
    }
    & (Join-Path $devVenv "Scripts\python.exe") -m pip install --quiet uv
    if ($LASTEXITCODE -ne 0) { throw "failed to install uv" }
    $uv = Join-Path $devVenv "Scripts\uv.exe"
}

$env:UV_PYTHON_PREFERENCE = "only-managed"
& $uv venv --quiet --allow-existing --python 3.12 $venv
if ($LASTEXITCODE -ne 0) { throw "uv venv failed" }
& $uv pip install --quiet --python (Join-Path $venv "Scripts\python.exe") -e $root
if ($LASTEXITCODE -ne 0) { throw "uv pip install failed" }

$shell = New-Object -ComObject WScript.Shell
$apps = @(
    @{ Name = "Heart Rate Monitor"; Exe = "antmonitor-gui.exe"; Icon = "icon.ico";
       Description = "Heart rate (BLE/ANT+) and Libre glucose overlay" },
    @{ Name = "Glucose Monitor"; Exe = "antglucose-gui.exe"; Icon = "glucose.ico";
       Description = "FreeStyle Libre glucose overlay (LibreLinkUp)" }
)
foreach ($app in $apps) {
    foreach ($folder in @("Programs", "Desktop")) {
        $lnkPath = Join-Path ([Environment]::GetFolderPath($folder)) "$($app.Name).lnk"
        $lnk = $shell.CreateShortcut($lnkPath)
        $lnk.TargetPath = Join-Path $venv "Scripts\$($app.Exe)"
        $lnk.WorkingDirectory = $root
        $lnk.IconLocation = (Join-Path $root "antmonitor\$($app.Icon)") + ",0"
        $lnk.Description = $app.Description
        $lnk.Save()
        Write-Host "Created $lnkPath"
    }
}
