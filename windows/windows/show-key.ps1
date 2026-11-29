# Shows your voice bridge key and the phone setup link.
. "$PSScriptRoot\_common.ps1"
if (-not (Test-Path $KeyFile)) { Write-Host "No key yet - run install-voice.ps1 first." -ForegroundColor Yellow; return }
$key = (Get-Content $KeyFile -Raw).Trim()
$tsName = '<this-pc>.<your-tailnet>.ts.net'
if ($Tailscale) { try { $tsName = ((& $Tailscale status --json | Out-String | ConvertFrom-Json).Self.DNSName).TrimEnd('.') } catch { } }
Write-Host "Key:  $key"
Write-Host "Link: https://$($tsName):$HttpsPort/?key=$key" -ForegroundColor Cyan
