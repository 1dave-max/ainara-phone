# Removes the Ainara Voice background task and its Tailscale HTTPS rule.
# Leaves the bridge files and your key in place (delete them by hand if you want).
. "$PSScriptRoot\_common.ps1"
if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
  Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
  Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
  Write-Host "Removed task '$TaskName'"
}
Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" | Where-Object { $_.CommandLine -match 'voice_bridge\.py' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
if ($Tailscale) { & $Tailscale serve "--https=$HttpsPort" off 2>$null }
Write-Host "Ainara Voice removed. Files kept: $Bridge\voice_bridge.py, $Bridge\static\talk*, $KeyFile" -ForegroundColor Green
