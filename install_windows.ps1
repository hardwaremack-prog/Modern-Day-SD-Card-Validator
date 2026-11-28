# Modern Day SD Card Validator - one-line Windows installer
# Run in PowerShell:  irm https://raw.githubusercontent.com/hardwaremack-prog/Modern-Day-SD-Card-Validator/main/install_windows.ps1 | iex
$ErrorActionPreference = "Stop"
$dest = Join-Path $env:LOCALAPPDATA "ModernDaySDValidator"
New-Item -ItemType Directory -Force -Path $dest | Out-Null
Write-Host "Installing Modern Day SD Card Validator to $dest ..." -ForegroundColor Cyan

function Find-Python {
  foreach ($c in @("py", "python")) {
    $cmd = Get-Command $c -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source -notlike "*WindowsApps*") { return $c }
  }
  return $null
}
$py = Find-Python
if (-not $py) {
  Write-Host "Python not found - installing it with winget..." -ForegroundColor Yellow
  winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
  $env:Path = [Environment]::GetEnvironmentVariable("Path","Machine") + ";" + [Environment]::GetEnvironmentVariable("Path","User")
  $py = Find-Python
  if (-not $py) { Write-Host "Please install Python from python.org (tick 'Add to PATH') and run this again." -ForegroundColor Red; return }
}

foreach ($f in @("sd_validator.py", "Run_SD_Validator_Windows.bat")) {
  Invoke-WebRequest "https://raw.githubusercontent.com/hardwaremack-prog/Modern-Day-SD-Card-Validator/main/$f" -OutFile (Join-Path $dest $f) -UseBasicParsing
}
Write-Host "Installing Pillow (card pictures)..."
& $py -m pip install --quiet --disable-pip-version-check pillow

$pyw = (& $py -c "import sys,os; print(os.path.join(os.path.dirname(sys.executable),'pythonw.exe'))").Trim()
$ws = New-Object -ComObject WScript.Shell
foreach ($dir in @([Environment]::GetFolderPath("Desktop"), (Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs"))) {
  $lnk = $ws.CreateShortcut((Join-Path $dir "Modern Day SD Card Validator.lnk"))
  $lnk.TargetPath = $pyw
  $lnk.Arguments = '"' + (Join-Path $dest "sd_validator.py") + '"'
  $lnk.WorkingDirectory = $dest
  $lnk.IconLocation = "%SystemRoot%\System32\imageres.dll,30"
  $lnk.Save()
}
Write-Host "Done! Look for 'Modern Day SD Card Validator' on your Desktop and in the Start menu." -ForegroundColor Green
Start-Process $pyw -ArgumentList ('"' + (Join-Path $dest "sd_validator.py") + '"') -WorkingDirectory $dest
