#!/usr/bin/env bash
# Ainara phone app: talk to Ainara from your phone (Linux + systemd + Tailscale).
#   ./install.sh check     look around, change nothing
#   ./install.sh install   install the phone bridge + page + service
# Safe to re-run. Anything it replaces is backed up as <name>.bak-<time>.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
MODE="${1:-check}"
AINARA="${AINARA_DIR:-$HOME/ainara}"            # where Ainara is installed
VPORT="${VOICE_PORT:-8428}"                     # the bridge listens here (this machine only)
HTTPS_PORT="${VOICE_HTTPS_PORT:-8445}"          # the port your phone uses (via Tailscale)
CFG="$HOME/.config/ainara"
DEST="$AINARA/bridge"
KOK="$AINARA/ainara/framework/tts/kokoro.py"
KOK_ORIG_MD5="64c57e78530872d57d1093a2a0a6a956"
TS="$(date +%Y%m%d-%H%M%S)"
ok()   { printf '  [ok]   %s\n' "$*"; }
warn() { printf '  [warn] %s\n' "$*"; }
bad()  { printf '  [FAIL] %s\n' "$*"; }
note() { printf '         %s\n' "$*"; }
backup() { [ -e "$1" ] && chmod u+w "$1" && cp -a "$1" "$1.bak-$TS" && note "backed up $(basename "$1")"; }

PY="$AINARA/venv/bin/python3"; [ -x "$PY" ] || PY="$(command -v python3)"
echo "== Checking"
fails=0
[ -d "$AINARA" ] && ok "Ainara found at $AINARA" || { bad "no Ainara at $AINARA (set AINARA_DIR=/path and re-run)"; fails=1; }
"$PY" -c 'import flask, requests' 2>/dev/null && ok "python has flask + requests" || { bad "python ($PY) needs flask and requests:  $PY -m pip install flask requests"; fails=1; }
code="$(curl -s -m 5 -o /dev/null -w '%{http_code}' http://127.0.0.1:8101/config/status || true)"
[ "$code" = "200" ] && ok "Ainara's PyBridge answers (8101)" || warn "PyBridge not answering on 8101 (got '$code'): start Ainara before using the app"
command -v tailscale >/dev/null && ok "tailscale installed" || { bad "tailscale not installed (needed so the phone can reach this machine)"; fails=1; }
command -v systemctl >/dev/null && ok "systemd available" || { bad "no systemd (this installer needs it)"; fails=1; }
if ss -ltnH 2>/dev/null | awk -v p=":$VPORT" '$4 ~ p"$" {f=1} END{exit !f}'; then warn "port $VPORT is in use; set VOICE_PORT to another"; fi
tailscale serve status 2>/dev/null | grep -q ":$HTTPS_PORT " && warn "HTTPS port $HTTPS_PORT is already served here; set VOICE_HTTPS_PORT to another"
[ "$fails" = 0 ] || { echo; echo "Fix the [FAIL] items, then re-run."; exit 1; }
[ "$MODE" = "install" ] || { echo; echo "Looks fine. Run:  ./install.sh install"; exit 0; }

echo "== Installing"
mkdir -p "$DEST/static" "$CFG"
backup "$DEST/voice_bridge.py"; cp "$HERE/voice_bridge.py" "$DEST/voice_bridge.py"; ok "voice_bridge.py"
for f in "$HERE"/static/*; do b="$DEST/static/$(basename "$f")"; backup "$b"; cp "$f" "$b"; chmod u+w "$b"; done; ok "phone page + icons"

echo "== Voice engine (lets you pick US/UK voices from the phone)"
if [ -f "$KOK" ]; then
  cur="$(md5sum "$KOK" | cut -d' ' -f1)"; new="$(md5sum "$HERE/kokoro.py" | cut -d' ' -f1)"
  if [ "$cur" = "$new" ]; then ok "already patched"
  elif [ "$cur" = "$KOK_ORIG_MD5" ]; then backup "$KOK"; cp "$HERE/kokoro.py" "$KOK"; chmod u+w "$KOK"; ok "kokoro.py patched (restart Ainara to load it)"
  else warn "your kokoro.py is a different version from the one this patch is for, so I left it alone."; note "Everything else works; the voice picker will not change her voice."; fi
else warn "no Kokoro voice engine at $KOK; the voice picker will not change her voice"; fi

echo "== Service"
mkdir -p "$HOME/.config/systemd/user"
UNIT="$HOME/.config/systemd/user/ainara-voice-bridge.service"; backup "$UNIT"
cat > "$UNIT" <<UNITEOF
[Unit]
Description=Ainara phone bridge
After=network-online.target

[Service]
Type=simple
WorkingDirectory=$DEST
Environment=PYTHONUNBUFFERED=1
Environment=VOICE_HOST=127.0.0.1
Environment=VOICE_PORT=$VPORT
ExecStart=$PY $DEST/voice_bridge.py
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
UNITEOF
systemctl --user daemon-reload
systemctl --user enable --now ainara-voice-bridge && systemctl --user restart ainara-voice-bridge && ok "service started"
sleep 3
code="$(curl -s -m 5 -o /dev/null -w '%{http_code}' http://127.0.0.1:$VPORT/health || true)"
[ "$code" = "200" ] && ok "bridge answers on 127.0.0.1:$VPORT" || { bad "not answering (got '$code'); see: journalctl --user -u ainara-voice-bridge -n 30"; exit 1; }
KEY="$(cat "$CFG/voice_bridge_key.txt" 2>/dev/null || true)"
DNS="$(tailscale status --json 2>/dev/null | "$PY" -c 'import sys,json;print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))' 2>/dev/null || true)"
echo
echo "== Last step (needs sudo, so it is yours to run):"
echo "   sudo tailscale serve --bg --https=$HTTPS_PORT http://127.0.0.1:$VPORT"
echo
echo "Then open this on your phone (Safari), and Share > Add to Home Screen:"
echo "   https://$DNS:$HTTPS_PORT/?key=$KEY"
echo "Treat that link like a password."
