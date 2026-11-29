# Installs Ainara Voice (talk to Ainara from your phone) on Windows.
# Copies the bridge into Ainara's folder, installs its Python packages into Ainara's venv,
# runs it as a background task that starts when you log on (Windows equivalent of the Linux
# service), and puts Tailscale HTTPS in front of it.
. "$PSScriptRoot\_common.ps1"
$src = Join-Path $PSScriptRoot '..\bridge'

Write-Host "Ainara: $Ainara"
Write-Host "Python: $Py"

Write-Host "1/4  Copying the bridge into $Bridge"
New-Item -ItemType Directory -Force (Join-Path $Bridge 'static') | Out-Null
Copy-Item (Join-Path $src 'voice_bridge.py') $Bridge -Force
Copy-Item (Join-Path $src 'static\*') (Join-Path $Bridge 'static') -Recurse -Force
if (-not (Test-Path (Join-Path $Bridge 'requirements.txt'))) { Copy-Item (Join-Path $src 'requirements.txt') $Bridge }

Write-Host "2/4  Installing Flask + requests into Ainara's venv"
& $Py -m pip install --quiet -r (Join-Path $src 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw "pip install failed - see the messages above." }

Write-Host "2b   Voice engine (lets you pick US/UK voices from the phone)"
$Kok = Join-Path $Ainara 'ainara\framework\tts\kokoro.py'
$KokOrig = '64c57e78530872d57d1093a2a0a6a956'
function Get-NormMd5($path) {
  $t = [IO.File]::ReadAllText($path).Replace("`r`n", "`n")
  $md5 = [Security.Cryptography.MD5]::Create()
  ($md5.ComputeHash([Text.Encoding]::UTF8.GetBytes($t)) | ForEach-Object { $_.ToString('x2') }) -join ''
}
if (Test-Path $Kok) {
  $cur = Get-NormMd5 $Kok; $new = Get-NormMd5 (Join-Path $src 'kokoro.py')
  if ($cur -eq $new) { Write-Host '     already patched' -ForegroundColor Green }
  elseif ($cur -eq $KokOrig) {
    Copy-Item $Kok "$Kok.bak-$(Get-Date -Format yyyyMMdd-HHmmss)"
    Copy-Item (Join-Path $src 'kokoro.py') $Kok -Force
    Write-Host '     kokoro.py patched (restart Ainara to load it)' -ForegroundColor Green
  } else {
    Write-Host '     Your kokoro.py is a different version, so it was left alone. Everything else works;' -ForegroundColor Yellow
    Write-Host '     the voice picker just will not change her voice.' -ForegroundColor Yellow
  }
} else { Write-Host "     No Kokoro voice engine at $Kok; the voice picker will not change her voice." -ForegroundColor Yellow }

Write-Host "3/4  Installing the background task '$TaskName'"
$action   = New-ScheduledTaskAction -Execute $PyW -Argument '-u voice_bridge.py' -WorkingDirectory $Bridge
$trigger  = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
            -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Description 'Ainara voice bridge: talk to Ainara from your phone' -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName

$up = $false
for ($i = 0; $i -lt 15 -and -not $up; $i++) {
  Start-Sleep 1
  try { Invoke-WebRequest "http://127.0.0.1:$Port/health" -UseBasicParsing -TimeoutSec 2 | Out-Null; $up = $true } catch { }
}
if ($up) { Write-Host "     Bridge is running on 127.0.0.1:$Port" -ForegroundColor Green }
else { Write-Host "     Bridge didn't answer yet. Check $Bridge\voice_bridge.log" -ForegroundColor Yellow }

Write-Host "4/4  Putting Tailscale HTTPS in front (the phone's microphone needs HTTPS)"
$tsName = $null
if ($Tailscale) {
  & $Tailscale serve --bg "--https=$HttpsPort" "http://127.0.0.1:$Port"
  if ($LASTEXITCODE -eq 0) {
    try { $tsName = ((& $Tailscale status --json | Out-String | ConvertFrom-Json).Self.DNSName).TrimEnd('.') } catch { }
  } else {
    Write-Host "     tailscale serve failed. Turn on MagicDNS and HTTPS Certificates in the Tailscale" -ForegroundColor Yellow
    Write-Host "     admin console (DNS page), then run this in PowerShell 'as Administrator':" -ForegroundColor Yellow
    Write-Host "       tailscale serve --bg --https=$HttpsPort http://127.0.0.1:$Port"
  }
} else {
  Write-Host "     Tailscale isn't installed. Install it from https://tailscale.com/download, sign in," -ForegroundColor Yellow
  Write-Host "     then run: tailscale serve --bg --https=$HttpsPort http://127.0.0.1:$Port"
}

if (-not $tsName) { $tsName = '<this-pc>.<your-tailnet>.ts.net' }
$key = '<see ' + $KeyFile + '>'
if (Test-Path $KeyFile) { $key = (Get-Content $KeyFile -Raw).Trim() }
Write-Host ""
Write-Host "================================================================" -ForegroundColor Green
Write-Host " Done. On your phone (signed into the same Tailscale account),"
Write-Host " open this ONCE in Safari, then Share > Add to Home Screen:"
Write-Host ""
Write-Host "   https://$($tsName):$HttpsPort/?key=$key" -ForegroundColor Cyan
Write-Host ""
Write-Host " Your key is saved in $KeyFile"
Write-Host "================================================================" -ForegroundColor Green
