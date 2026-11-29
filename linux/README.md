# Ainara phone app

Talk to your Ainara from your iPhone (or any phone): chat, voice in and out,
chat history and search, pick the AI model, and pick a US/UK voice.
Add it to your Home Screen and it opens like an app.

## What you need
- Ainara installed and working on a Linux machine (default folder `~/ainara`)
- That machine on Tailscale, and Tailscale on your phone (same account)
- `python3` with `flask` and `requests`, and `systemd`

## Install (on the machine that runs Ainara)
1. Unpack: `unzip ainara-phone.zip && cd ainara-phone && chmod +x install.sh`
2. Check first, changes nothing: `./install.sh check`
3. Install: `./install.sh install`
   (Different Ainara folder? `AINARA_DIR=/path ./install.sh install`)
4. Run the one `sudo tailscale serve ...` line it prints.
5. Open the link it prints on your phone in Safari, then Share > Add to Home Screen.
   The link contains your private key. Treat it like a password.
6. Restart Ainara once so the voice picker takes effect.

Ainara must be running for the app to answer. The installer backs up anything
it replaces (`*.bak-<time>`) and is safe to re-run.

## Using it
- Tap the mic or type to talk. Tap the model name to switch AI model.
- Tap the voice name to choose a voice. It changes from the next sentence.

## Safety
- The phone link only works with your key, over your own Tailscale network.
- Choosing a voice never touches your Ainara config.
- Switching model changes one setting only. Before each switch a private copy
  of your config is saved in `~/.local/state/ainara/voice-bridge-snapshots/`
  (last 5, owner-only). If anything looks wrong afterwards it puts the copy back.

## Not included
The Calendar, Notes, Movies, Football, Passwords and Diet screens are personal
add-ons and are not part of this package. They appear on the phone only if the
matching Ainara skills and links are set up.

## Remove
`systemctl --user disable --now ainara-voice-bridge`, delete
`~/.config/systemd/user/ainara-voice-bridge.service`, `sudo tailscale serve --https=8445 off`.
