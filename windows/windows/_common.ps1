# Shared settings for the Ainara Voice scripts. Edit $Ainara if Ainara is not in %USERPROFILE%\ainara.
$Ainara = Join-Path $HOME 'ainara'
$Py = $null
foreach ($v in '.venv', 'venv') {
  $cand = Join-Path $Ainara "$v\Scripts\python.exe"
  if (Test-Path $cand) { $Py = $cand; break }
}
if (-not $Py) { throw "Ainara's Python not found in $Ainara (.venv or venv). Edit `$Ainara in windows\_common.ps1." }
$PyW = Join-Path (Split-Path $Py) 'pythonw.exe'
if (-not (Test-Path $PyW)) { $PyW = $Py }
$Bridge    = Join-Path $Ainara 'bridge'
$TaskName  = 'Ainara Voice Bridge'
$Port      = 8424
$HttpsPort = 8444
$KeyFile   = Join-Path $HOME '.config\ainara\voice_bridge_key.txt'
$Tailscale = Join-Path $env:ProgramFiles 'Tailscale\tailscale.exe'
if (-not (Test-Path $Tailscale)) {
  $cmd = Get-Command tailscale -ErrorAction SilentlyContinue
  if ($cmd) { $Tailscale = $cmd.Source } else { $Tailscale = $null }
}
