# Ainara phone app for Windows

Talk to your Ainara from your phone: chat, voice in and out, chat history and
search, pick the AI model, pick a US/UK voice, tappable links, and (if you use
the Ataria Nexus app) candlestick charts. Add it to your Home Screen and it
opens like an app. Everything Ainara knows stays on your PC.

## What you need
- Ainara installed and working on this PC (default folder `%USERPROFILE%\ainara`,
  with a `.venv` or `venv` inside). If yours is elsewhere, edit the first line of
  `windows\_common.ps1`.
- **Tailscale** on this PC and on your phone, same account: https://tailscale.com/download
- In the Tailscale admin console, DNS page: turn on **MagicDNS** and **HTTPS Certificates**
  (phones only allow the microphone over HTTPS).

## Install
1. Unzip, then double-click **Install.bat**.
   (Blocked by Windows? Right-click Install.bat > Properties > Unblock. Or in PowerShell:
   `powershell -ExecutionPolicy Bypass -File .\windows\install-voice.ps1`)
2. It copies the bridge into `ainara\bridge`, installs Flask and requests into
   Ainara's venv, adds a background task that starts when you log on, and
   puts Tailscale HTTPS in front on port 8444. If `tailscale serve` fails, run the
   command it prints in PowerShell **as Administrator**.
3. Open the link it prints on your phone in Safari (Chrome on Android), then
   Share > Add to Home Screen. The link contains your private key: treat it like a password.
4. Restart Ainara once so the voice picker takes effect. Ainara must be running
   for the app to answer.

Lost the link? Run `windows\show-key.ps1`.

## Using it
- Tap the ring or mic to talk, tap again to send. The keyboard icon lets you type.
- Tap the model name to switch AI model; tap the voice name to choose a voice
  (changes from the next sentence).
- The history icon shows past conversations by day, with search. Links are tappable.

## Safety
- The bridge listens on `127.0.0.1` only. Only devices on your own Tailscale
  network reach it, with your key. Never use `tailscale funnel` for this.
- Choosing a voice never touches your Ainara config.
- Switching model changes one setting only. A private copy of your config is saved first
  in `%USERPROFILE%\.local\state\ainara\voice-bridge-snapshots\` (last 5) and put back if anything looks wrong.
- Installer backs up files it replaces (`*.bak-<time>`).

## Handy commands (PowerShell)
| What | Command |
| --- | --- |
| Running? | `Get-ScheduledTask 'Ainara Voice Bridge' \| Select State` |
| Restart | `Stop-ScheduledTask 'Ainara Voice Bridge'; Start-ScheduledTask 'Ainara Voice Bridge'` |
| Show key and link | `.\windows\show-key.ps1` |
| New key (old phone links stop) | delete `%USERPROFILE%\.config\ainara\voice_bridge_key.txt`, restart |
| Uninstall | `.\windows\uninstall-voice.ps1` |

## Troubleshooting
- "mic unavailable": use the `https://...:8444` link, and allow the microphone.
- "Ainara unreachable": Ainara is not running, or PyBridge is not on port 8101.
- Phone cannot connect: both devices must show Connected in Tailscale and the PC must be awake
  (set Windows not to sleep while plugged in if you want her reachable all day).
- Text works but no voice: Ainara's own voice (Kokoro) is not working; check it in Polaris.

## Not included
The Calendar, Notes, Movies, Football, Passwords and Diet screens are personal add-ons and are
not part of this package. The Chart screen appears only if the Ataria Nexus app is installed.
