#!/usr/bin/env python3
"""
voice_bridge.py — small, standalone API in front of Ainara's own chat +
voice pipeline, so you can actually TALK to Ainara from your phone over
Tailscale and hear her reply in her real voice, while all the intelligence
and memory (GREEN Memories, skills, LLM routing) stays on the laptop.

Same shape and same rules as calendar_bridge.py / game_bridge.py:

  - This does NOT expose Ainara's general skill port (8100) to the phone.
    It only ever talks to three fixed PyBridge (8101) endpoints:
      /framework/stt           - speech-to-text
      /framework/chat          - the real chat_manager, with memory + skills + TTS
      /framework/chat/history  - read-only, one day of past conversation
    Optionally (only if the calendar skill's client config exists on this
    machine) it also forwards the calendar page's calls to the calendar
    bridge named in that config, with the key from that config — the
    calendar key itself never reaches the phone.
    Nothing a caller sends can redirect it anywhere else.
  - Every /api/* call needs this bridge's own API key (its own key file,
    separate from the calendar/game bridges).

WHY A SEPARATE AUDIO PROXY:
PyBridge's /framework/chat, when TTS is configured (it is — Kokoro), already
streams back one real-voice audio clip per sentence as it generates the
reply (that's the exact mechanism the desktop ComRing uses). Those clips
live under PyBridge's own /static/audio/<file>.wav. The phone can't reach
127.0.0.1:8101 directly (same reasoning as above — that's Ainara's general
surface), so this bridge re-serves those audio files behind its own API key
at /api/audio/<file>.wav.

WHAT IT SERVES
  /                        the phone page (static/talk.html)
  /manifest.json           "Add to Home Screen" metadata
  /icon-180.png, /icon-512.png   the gold-swallow talk-app icon (its own
                                  file — doesn't touch the calendar/game icons)
  POST /api/talk           audio (multipart, field "audio") OR
                            JSON {"text": "..."} -> streamed NDJSON reply
                            (auth required)
  GET  /api/audio/<file>   proxies one PyBridge-generated audio clip
                            (auth via ?key=, because <audio src> can't send
                            headers)
  GET  /api/history[?date=YYYY-MM-DD]
                           one day of conversation history, read-only
                            (latest day when no date; auth required)
  GET  /api/features        -> {"calendar": true|false} (auth required)
  GET  /calendar            the calendar page, shown inside the phone app
                            when Ainara opens the calendar (auth via ?key=)
  POST /api/calendar        calendar page's calls -> the calendar bridge
                            (auth required; calendar key added here)
  GET  /view/<Component>/   a skill's own desktop view (e.g. ToolsMovies),
                            shown inside the phone app when Ainara opens it.
                            Only components in VIEW_COMPONENTS, read-only
                            files from the user-skills _components folder;
                            the data is posted in by the phone page exactly
                            as Polaris does (auth via ?key= for the page)
  GET  /api/apps            the phone's app row: calendar (if set up) plus
                            each view whose component exists on this machine
  POST /api/app/<Component>/open
                            what an app icon shows when tapped: ONE fixed,
                            read-only skill call per app (e.g. the movies
                            watchlist), nothing taken from the request
  POST /api/notes, POST /api/notes/upload, GET /files/<id>/<name>
                            the notes screen's own calls, answered the way
                            the mini PC's notes bridge would and passed on
                            to it with the notes key from this machine's
                            notes client config (that key never reaches
                            the phone). Only if that config exists.
  GET  /health              -> {"status": "ok"}, no auth

HTTPS
  iPhone Safari only allows microphone access (getUserMedia) on a secure
  origin. Put Tailscale's own HTTPS in front of this bridge, same as the
  game bridge did for motion sensors:
      sudo tailscale serve --bg --https=8444 http://127.0.0.1:8424
  then the phone uses https://<laptop>.<tailnet>.ts.net:8444/

RUN
    cd ~/ainara/bridge
    python3 voice_bridge.py

See SETUP_TALK.md in this folder for the systemd unit and the
Tailscale + "Add to Home Screen" steps.
"""

import hmac
import mimetypes
import queue
import threading
import time
import json
import logging
import os
import re
import secrets
import tempfile
from pathlib import Path

import requests
from flask import Flask, Response, jsonify, request, send_from_directory

# ─────────────────────────────────────────────
# CONFIG
# ─────────────────────────────────────────────

# The ONLY two things this bridge will ever call. Not configurable from the
# request — nothing a caller sends can redirect this to a different port
# or a different Ainara endpoint.
PYBRIDGE_BASE = "http://127.0.0.1:8101"
STT_URL = f"{PYBRIDGE_BASE}/framework/stt"
CHAT_URL = f"{PYBRIDGE_BASE}/framework/chat"
AUDIO_URL = f"{PYBRIDGE_BASE}/static/audio/"
HISTORY_URL = f"{PYBRIDGE_BASE}/framework/chat/history"
CONFIG_URL = f"{PYBRIDGE_BASE}/config"
SEARCH_URL = f"{PYBRIDGE_BASE}/framework/chat/search"

KEY_FILE = Path.home() / ".config" / "ainara" / "voice_bridge_key.txt"
STATIC_DIR = Path(__file__).parent / "static"

HOST = os.environ.get("VOICE_HOST", "0.0.0.0")
PORT = int(os.environ.get("VOICE_PORT", "8424"))

# Audio filenames PyBridge hands back always look like this (see
# chat_manager._create_audio_stream_event); reject anything else before
# it's ever used to build a URL or a path.
SAFE_FILENAME = re.compile(r"^[A-Za-z0-9._-]+$")
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Calendar: the same client config the calendar skill uses
# ({"bridge_url": "http://<host>:8420/api/calendar", "api_key": "..."}).
# No file = no calendar features; everything else works as before.
CALENDAR_CONFIG = Path(os.environ.get(
    "VOICE_CALENDAR_CONFIG",
    str(Path.home() / ".local" / "state" / "ainara" / "calendar_bridge_client.json"),
))
# Only this one Nexus component is ever passed through to the phone.
CALENDAR_COMPONENT = "/ToolsCalendar/index.html"

# Skill views that are purely presentational (they only draw the result
# Ainara posts into them, no API calls of their own), so the phone can show
# them exactly as the desktop does. Add a component here only after
# checking it makes no calls back to Ainara.
#   title  - shown on the panel and under the app icon
#   icon   - which built-in icon the phone draws
#   launch - (skill, fixed body) called when the app icon is tapped; only
#            read-only actions belong here, and nothing from the request
#            is ever added to the body
#   bridge_page - the screen has a "served by its bridge" mode (a
#            __BRIDGE_API_KEY__ placeholder): serve it in that mode with
#            this bridge's key, and answer its calls here (notes)
#   api    - for interactive screens that call Ainara themselves:
#            (the address written in the screen, the ONE skill it may use).
#            When the screen is served, that address is pointed at this
#            bridge's /api/skill/<skill>, which forwards to that skill only.
VIEW_COMPONENTS = {
    "ToolsMovies": {
        "title": "Movies",
        "icon": "movies",
        "launch": ("user_tools_movies", {"action": "my_watchlist"}),
    },
    "ToolsFootball": {
        "title": "Football",
        "icon": "football",
        # Self-contained mini-app: opens on its own Live tab and fetches
        # its own data, so no launch call is needed.
        "api": ("http://localhost:8100/run/user_tools_football", "user_tools_football"),
    },
    "ToolsNotes": {
        "title": "Notes",
        "icon": "notes",
        "bridge_page": True,
    },
    # The password vault. Served in its "via bridge" mode; its calls go to
    # /api/passwords below and on to the mini PC's passwords bridge. Only
    # AES-GCM ciphertext and entry names ever pass through here: the page
    # encrypts and decrypts on the phone, unlocked by Face ID or the master
    # password. Ainara's result is never passed to it, only where to open.
    # The Sentinel mini PC's health screen. It's this same status screen,
    # pointed at the Sentinel (the laptop's skill is told where="server" for
    # every call the phone makes). Read-only; shown only once the laptop has
    # the Sentinel status link set up.
    "ToolsApiStatus": {
        "title": "Server",
        "icon": "server",
        "api": ("http://localhost:8100/run/user_tools_api_status", "user_tools_api_status"),
        "needs_config": "status",
    },
    # The Comeback (diet / weight tracker). Self-fetching screen; the phone
    # may only use a short list of diary actions (DIET_PHONE_ACTIONS).
    "ToolsDiet": {
        "title": "Comeback",
        "icon": "comeback",
        "api": ("http://localhost:8100/run/user_tools_diet", "user_tools_diet"),
        "needs_config": "diet",
    },
    "ToolsPasswords": {
        "title": "Vault",
        "icon": "vault",
        "vault": True,
    },
    # The candlestick chart screen of the Ataria Nexus app. It has no tile of
    # its own: it opens when Ainara draws a chart (or from a chart card in the
    # history), and is served from the installed app's own folder.
    "ChartsCandles": {
        "title": "Chart",
        "icon": "chart",
        "nexus_app": ("khromalabs", "ataria"),
    },
}

# Notes: the same client config the laptop's notes skill uses
# ({"bridge_url": "http://<mini-pc>:8422/api/notes", "api_key": "..."}).
# Added to the notes page when it's served to the phone: open what Ainara
# just showed (a note, a folder, search results), using the page's own
# openNote()/openFolder(). The notes page itself ignores Ainara's data.
NOTES_NAV_SCRIPT = """<script>
(function () {
  function when(test, fn, tries) {
    tries = tries == null ? 40 : tries;
    var ok = false; try { ok = test(); } catch (e) {}
    if (ok) return fn();
    if (tries > 0) setTimeout(function () { when(test, fn, tries - 1); }, 150);
  }
  function has(id) { return typeof findNote === 'function' && !!findNote(id); }
  function showNote(id) { when(function () { return has(id); }, function () { openNote(id); }); }
  window.addEventListener('message', function (e) {
    if (e.origin !== location.origin) return;
    var d = e.data;
    if (!d || typeof d !== 'object' || d.success === false) return;
    var one = (d.note && d.note.id) ||
              (Array.isArray(d.note_ids) && d.note_ids.length === 1 && d.note_ids[0]) || null;
    if (one) { showNote(one); return; }
    if (d.view === 'trash') { openFolder({ type: 'trash' }); return; }
    if (d.category) {
      Promise.resolve(openFolder({ type: 'cat', name: d.category })).then(function () {
        if (Array.isArray(d.notes) && d.notes.length === 1 && d.notes[0].id) showNote(d.notes[0].id);
      });
      return;
    }
    if (d.view === 'search' && d.query) {
      Promise.resolve(openFolder({ type: 'all' })).then(function () {
        var q = document.getElementById('qL');
        if (q) { q.value = d.query; q.dispatchEvent(new Event('input', { bubbles: true })); }
      });
    }
  });
})();
</script>"""

PASSWORDS_CONFIG = Path(os.environ.get(
    "VOICE_PASSWORDS_CONFIG",
    str(Path.home() / ".local" / "state" / "ainara" / "passwords_bridge_client.json"),
))
STATUS_CONFIG = Path(os.environ.get(
    "VOICE_STATUS_CONFIG",
    str(Path.home() / ".local" / "state" / "ainara" / "api_status_bridge_client.json"),
))
DIET_CONFIG = Path(os.environ.get(
    "VOICE_DIET_CONFIG",
    str(Path.home() / ".local" / "state" / "ainara" / "diet_bridge_client.json"),
))
# What the Comeback screen may ask the diet skill to do from the phone.
DIET_PHONE_ACTIONS = {
    "get_profile", "get_day", "get_weight_history", "get_summary",
    "log_weight", "log_food", "log_activity", "delete_food", "delete_activity",
    "set_profile", "search_food_catalog", "search_activity_catalog",
    "lookup_barcode", "get_streak",
}
# Vault actions the phone may never run through this bridge: a full dump
# of the vault, and (re)creating it. The vault page doesn't need either
# on the phone; export still works on the laptop and the vault's own app.
VAULT_BLOCKED_ACTIONS = {"export", "setup_vault"}

NOTES_CONFIG = Path(os.environ.get(
    "VOICE_NOTES_CONFIG",
    str(Path.home() / ".local" / "state" / "ainara" / "notes_bridge_client.json"),
))
ORAKLE_RUN = os.environ.get("AINARA_ORAKLE_URL", "http://127.0.0.1:8100").rstrip("/") + "/run/"
NEXUS_USER_COMPONENT = re.compile(r"/user_skills/components/([A-Za-z0-9_]+)/index\.html$")
NEXUS_APP_COMPONENT = re.compile(r"^/nexus/([A-Za-z0-9_-]+)/([A-Za-z0-9_-]+)/([A-Za-z0-9_]+)/index\.html$")
BLOB_ID = re.compile(r"^[0-9a-f]{64}$")
mimetypes.add_type("text/javascript", ".mjs")  # module scripts need a JS type
VIEW_ASSET_TYPES = {".css", ".js", ".mjs", ".woff", ".woff2", ".ttf", ".otf", ".png", ".jpg",
                    ".jpeg", ".gif", ".svg", ".webp", ".ico"}


def components_dir() -> Path:
    """Where the user skills' web components live: VOICE_COMPONENTS_DIR,
    else user_skills.directory from ainara.yaml, else <repo>/ainara/my_skills."""
    env = os.environ.get("VOICE_COMPONENTS_DIR")
    if env:
        return Path(env).expanduser()
    try:
        import yaml
        cfg = yaml.safe_load((Path.home() / ".config" / "ainara" / "ainara.yaml").read_text()) or {}
        skills_dir = (cfg.get("user_skills") or {}).get("directory")
        if skills_dir:
            return Path(skills_dir).expanduser() / "_components"
    except Exception:  # noqa: BLE001 - fall back to the repo layout
        pass
    return Path(__file__).resolve().parent.parent / "ainara" / "my_skills" / "_components"

def nexus_apps_dir() -> Path:
    """Where installed Nexus apps live: VOICE_NEXUS_APPS_DIR, else
    <data.directory>/nexus/.apps from ainara.yaml, else the usual default."""
    env = os.environ.get("VOICE_NEXUS_APPS_DIR")
    if env:
        return Path(env).expanduser()
    try:
        import yaml
        cfg = yaml.safe_load((Path.home() / ".config" / "ainara" / "ainara.yaml").read_text()) or {}
        data_dir = (cfg.get("data") or {}).get("directory")
        if data_dir:
            return Path(data_dir).expanduser() / "nexus" / ".apps"
    except Exception:  # noqa: BLE001 - fall back to the default
        pass
    return Path.home() / ".local" / "state" / "ainara" / "nexus" / ".apps"


def view_base(name: str) -> Path:
    """Folder holding a screen's files: a Nexus app's _components folder for
    app screens, else the user skills' components folder."""
    app_id = VIEW_COMPONENTS[name].get("nexus_app")
    if app_id:
        return nexus_apps_dir() / ("%s.%s" % app_id) / "_components" / name
    return components_dir() / name


def fetch_blob(ref: str):
    """A stored render payload from Ainara by id (large results, such as chart
    candles, are kept aside and only referenced in the chat log)."""
    if not isinstance(ref, str) or not BLOB_ID.match(ref):
        return None
    try:
        r = requests.get(f"{PYBRIDGE_BASE}/attachments/{ref}", timeout=15)
        return r.json() if r.status_code == 200 else None
    except (requests.RequestException, ValueError):
        return None


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s voice_bridge: %(message)s",
)
log = logging.getLogger("voice_bridge")


def get_or_create_key() -> str:
    """Load the saved API key, or generate+save+print a new one on first run."""
    KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    if KEY_FILE.exists():
        key = KEY_FILE.read_text().strip()
        if key:
            return key
    key = secrets.token_urlsafe(32)
    KEY_FILE.write_text(key + "\n")
    KEY_FILE.chmod(0o600)
    print("=" * 64)
    print(" Generated a new voice bridge API key:")
    print(f"   {key}")
    print(f" (saved to {KEY_FILE} — delete that file to rotate it)")
    print(" First-time phone setup: open")
    print(f"   https://<this-laptop's-tailscale-name>:8444/?key={key}")
    print(" once in Safari, then 'Add to Home Screen'.")
    print("=" * 64)
    return key


API_KEY = get_or_create_key()
# The vault page gets its own key, not the voice key: it only works on
# /api/passwords, and the voice key doesn't work there.
VAULT_PAGE_KEY = hmac.new(API_KEY.encode(), b"ainara-voice-vault-page-v1", "sha256").hexdigest()

app = Flask(__name__, static_folder=None)


def is_authorized(req) -> bool:
    auth_header = req.headers.get("Authorization", "")
    supplied = auth_header[7:] if auth_header.startswith("Bearer ") else None
    if not supplied:
        supplied = req.args.get("key")
    if not supplied:
        return False
    return hmac.compare_digest(supplied, API_KEY)


def sse(obj: dict) -> str:
    """One NDJSON line for the phone's streaming reader."""
    return json.dumps(obj) + "\n"


def transcribe(audio_storage) -> str:
    """Send the phone's recording to PyBridge STT, return the text (or raise)."""
    fd, tmp_path = tempfile.mkstemp(suffix=".audio")
    os.close(fd)
    try:
        audio_storage.save(tmp_path)
        with open(tmp_path, "rb") as fh:
            resp = requests.post(
                STT_URL,
                files={"file": ("recording.audio", fh, audio_storage.mimetype or "application/octet-stream")},
                timeout=(10, 60),
            )
        resp.raise_for_status()
        return resp.json().get("text", "").strip()
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


def with_keepalive(gen, interval=8.0):
    """Pass the events of `gen` through, adding a tiny {"t": "ping"} line
    whenever nothing has been sent for `interval` seconds. A slow answer
    (Deep Recall can think for minutes) would otherwise leave the phone's
    connection silent, and iOS or the network may drop a silent stream."""
    q = queue.Queue()
    stop = threading.Event()
    DONE = object()

    def pump():
        try:
            for item in gen:
                if stop.is_set():
                    break
                q.put(item)
        except Exception as exc:  # surfaced to the phone below
            log.error("Chat stream failed: %s", exc)
            q.put(sse({"t": "error", "message": "something went wrong"}))
        finally:
            q.put(DONE)

    threading.Thread(target=pump, daemon=True).start()
    try:
        while True:
            try:
                item = q.get(timeout=interval)
            except queue.Empty:
                yield sse({"t": "ping"})
                continue
            if item is DONE:
                return
            yield item
    finally:
        stop.set()


def stream_chat(message: str):
    """Call PyBridge's real chat_completion and re-shape its NDJSON events
    into the small vocabulary the phone page understands:
        {"t": "heard", "text": "..."}       (emitted by the route, not here)
        {"t": "thinking"}
        {"t": "speak", "text": "...", "audio": "/api/audio/<file>"}
        {"t": "text", "text": "..."}        (no TTS clip for this chunk)
        {"t": "done"}
        {"t": "error", "message": "..."}
    """
    try:
        upstream = requests.post(
            CHAT_URL,
            json={"message": message},
            stream=True,
            timeout=(10, 420),  # deep recall can think for minutes without a word
        )
    except requests.RequestException as exc:
        log.error("Could not reach PyBridge chat: %s", exc)
        yield sse({"t": "error", "message": "Ainara unreachable — is she running?"})
        return

    if upstream.status_code != 200:
        yield sse({"t": "error", "message": f"chat failed ({upstream.status_code})"})
        return

    try:
        for raw_line in upstream.iter_lines(decode_unicode=True):
            if not raw_line:
                continue
            try:
                event = json.loads(raw_line)
            except json.JSONDecodeError:
                continue

            etype = event.get("type")
            ename = event.get("event")
            content = event.get("content")

            if etype == "signal" and ename == "loading":
                state = (content or {}).get("state")
                if state == "start":
                    skill = (content or {}).get("skill_id")
                    ev = {"t": "thinking"}
                    if isinstance(skill, str) and skill:
                        ev["skill"] = skill[:60]
                    yield sse(ev)
                continue

            if etype == "signal" and ename == "completed":
                yield sse({"t": "done"})
                return

            if etype == "signal" and ename == "error":
                yield sse({"t": "error", "message": (content or {}).get("message", "something went wrong")})
                continue

            if etype == "message" and ename == "stream":
                inner = (content or {}).get("content", {})
                text = (inner.get("content") or "").strip()
                if not text:
                    continue
                audio = inner.get("audio")
                if audio and audio.get("url"):
                    filename = audio["url"].rsplit("/", 1)[-1]
                    if SAFE_FILENAME.match(filename):
                        yield sse({"t": "speak", "text": text, "audio": f"/api/audio/{filename}"})
                        continue
                yield sse({"t": "text", "text": text})
                continue

            # The calendar skill ran and Ainara wants its view shown (the
            # same event Polaris uses to open the calendar on the desktop).
            # Pass its result through so the phone can open on that date.
            if etype == "ui" and ename == "renderNexus":
                nexus = content if isinstance(content, dict) else {}
                comp_path = str(nexus.get("component_path", ""))
                # Skill results arrive wrapped as {"result": ...}; Polaris
                # hands the screen the unwrapped payload (document-view.js),
                # so unwrap here too - then any phone page version gets the
                # same data the desktop screen gets.
                payload = nexus.get("data") or {}
                if isinstance(payload, dict) and isinstance(payload.get("result"), dict):
                    payload = payload["result"]
                if comp_path.endswith(CALENDAR_COMPONENT) and calendar_target()[0]:
                    yield sse({"t": "calendar", "data": payload})
                    continue
                nm = NEXUS_APP_COMPONENT.match(comp_path)
                if nm and VIEW_COMPONENTS.get(nm.group(3), {}).get("nexus_app") == (nm.group(1), nm.group(2)):
                    # An installed Nexus app's screen (the candlestick chart).
                    # Big payloads arrive as a reference: fetch them here.
                    if nexus.get("data_ref"):
                        blob = fetch_blob(nexus["data_ref"])
                        payload = blob if isinstance(blob, dict) else {}
                        if isinstance(payload.get("result"), dict):
                            payload = payload["result"]
                    if payload and (view_base(nm.group(3)) / "index.html").is_file():
                        yield sse({"t": "view", "name": nm.group(3), "title": VIEW_COMPONENTS[nm.group(3)]["title"],
                                   "data": payload})
                    continue
                m = NEXUS_USER_COMPONENT.search(comp_path)
                if m and m.group(1) in VIEW_COMPONENTS:
                    name = m.group(1)
                    if VIEW_COMPONENTS[name].get("needs_config") == "status":
                        # Open the Server screen only for answers about the
                        # Sentinel, not for questions about this laptop.
                        if not (status_target()[0] and isinstance(payload, dict)
                                and payload.get("machine") == "sentinel"):
                            continue
                    if VIEW_COMPONENTS[name].get("needs_config") == "diet":
                        # Open the Comeback only when asked ("open the
                        # Comeback"), never on every food or weight log.
                        if not (diet_target()[0] and isinstance(payload, dict)
                                and payload.get("view") == "comeback"):
                            continue
                        payload = {}  # the screen fetches its own data
                    if VIEW_COMPONENTS[name].get("vault"):
                        if not passwords_target()[0]:
                            continue
                        # Only where to open, never the skill's result.
                        payload = {"open": vault_nav(payload)}
                    yield sse({"t": "view", "name": name, "title": VIEW_COMPONENTS[name]["title"],
                               "data": payload})
                continue

            # Anything else (setView, thinking signals, other Nexus views...)
            # isn't meaningful on a voice-only phone screen — skip it.
    except requests.RequestException as exc:
        log.error("Lost connection to PyBridge mid-stream: %s", exc)
        yield sse({"t": "error", "message": "lost connection to Ainara"})
    finally:
        upstream.close()


@app.route("/api/talk", methods=["POST"])
def api_talk():
    if not is_authorized(request):
        log.warning("Rejected unauthenticated request from %s", request.remote_addr)
        return jsonify({"error": "unauthorized"}), 401

    heard = None
    if "audio" in request.files:
        try:
            heard = transcribe(request.files["audio"])
        except requests.RequestException as exc:
            log.error("Could not reach PyBridge STT: %s", exc)
            return jsonify({"error": "speech recognition unreachable — is Ainara running?"}), 503
        except Exception as exc:  # noqa: BLE001 - surface to the phone either way
            log.error("STT failed: %s", exc)
            return jsonify({"error": "could not transcribe that"}), 500
    else:
        body = request.get_json(silent=True) or {}
        heard = str(body.get("text", "")).strip()

    if not heard:
        return jsonify({"error": "didn't catch that — try again"}), 400

    def generate():
        yield sse({"t": "heard", "text": heard})
        yield from with_keepalive(stream_chat(heard))

    return Response(generate(), mimetype="application/x-ndjson")


@app.route("/api/audio/<filename>")
def api_audio(filename):
    if not is_authorized(request):
        return jsonify({"error": "unauthorized"}), 401
    if not SAFE_FILENAME.match(filename):
        return jsonify({"error": "invalid filename"}), 400
    try:
        upstream = requests.get(AUDIO_URL + filename, timeout=(10, 30))
    except requests.RequestException as exc:
        log.error("Could not fetch audio clip from PyBridge: %s", exc)
        return jsonify({"error": "audio unreachable"}), 503
    if upstream.status_code != 200:
        return jsonify({"error": "clip not found"}), 404
    return Response(upstream.content, mimetype="audio/wav")


@app.route("/api/history")
def api_history():
    """One day of past conversation, exactly as Polaris's Tab view gets it.
    Read-only: the only thing a caller can choose is which day."""
    if not is_authorized(request):
        return jsonify({"error": "unauthorized"}), 401
    params = {}
    day = request.args.get("date", "")
    if day:
        if not ISO_DATE.match(day):
            return jsonify({"error": "date must be YYYY-MM-DD"}), 400
        params["date"] = day
    try:
        upstream = requests.get(HISTORY_URL, params=params, timeout=(10, 30))
    except requests.RequestException as exc:
        log.error("Could not reach PyBridge history: %s", exc)
        return jsonify({"error": "Ainara unreachable — is she running?"}), 503
    return (upstream.content, upstream.status_code, {"Content-Type": "application/json"})


@app.route("/api/history/search")
def api_history_search():
    """Search the whole conversation log, like the laptop's search box. Read
    only: the only thing a caller can choose is the words and the page.
    Supports "exact phrase", -exclude and ~meaning, as on the laptop."""
    if not is_authorized(request):
        return jsonify({"error": "unauthorized"}), 401
    q = (request.args.get("q") or "").strip()[:200]
    if len(q.lstrip("~").strip()) < 2:
        return jsonify({"results": [], "more": False, "next_offset": 0})
    try:
        offset = max(0, min(int(request.args.get("offset", 0)), 5000))
    except ValueError:
        offset = 0
    limit = 30
    try:
        upstream = requests.get(SEARCH_URL, params={"q": q, "limit": limit, "offset": offset},
                                timeout=(10, 40))
        data = upstream.json()
    except requests.RequestException as exc:
        log.error("Could not reach PyBridge search: %s", exc)
        return jsonify({"error": "Ainara unreachable — is she running?"}), 503
    except ValueError:
        return jsonify({"error": "unexpected reply from Ainara"}), 502
    if upstream.status_code != 200 or not isinstance(data, dict):
        return jsonify({"error": "search failed"}), 502
    rows = data.get("results") or []
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        content = r.get("content") or r.get("text") or r.get("document") or ""
        meta = r.get("metadata") if isinstance(r.get("metadata"), dict) else {}
        ts = r.get("timestamp") or meta.get("timestamp") or ""
        # Screens Ainara opened are stored as data lines, not conversation.
        if not isinstance(content, str) or not content.strip() or content.lstrip().startswith("_orakle_"):
            continue
        if not isinstance(ts, str) or not re.match(r"^\d{4}-\d{2}-\d{2}", ts):
            continue
        out.append({"timestamp": ts[:19], "role": str(r.get("role") or meta.get("role") or ""),
                    "content": content[:1500]})
    return jsonify({"results": out, "more": len(rows) >= limit, "next_offset": offset + len(rows)})


def calendar_target():
    """(api_url, key) of the calendar bridge, read fresh each time so an
    edited config needs no restart; (None, None) if not set up."""
    try:
        data = json.loads(CALENDAR_CONFIG.read_text())
        url, key = data.get("bridge_url"), data.get("api_key")
        if url and key:
            return url, key
    except Exception:  # noqa: BLE001 - missing/invalid config = feature off
        pass
    return None, None


@app.route("/api/features")
def api_features():
    if not is_authorized(request):
        return jsonify({"error": "unauthorized"}), 401
    return jsonify({"calendar": bool(calendar_target()[0])})


@app.route("/calendar")
def serve_calendar():
    # Loaded in an iframe as /calendar?key=<voice key>: the calendar page
    # stores that key and sends it back on every /api/calendar call.
    if not is_authorized(request):
        return jsonify({"error": "unauthorized"}), 401
    api_url, _ = calendar_target()
    if not api_url:
        return jsonify({"error": "calendar not set up on this machine"}), 404
    # Live copy from the calendar bridge, so changes there show up here too;
    # fall back to the copy shipped beside this script.
    page_url = api_url.rsplit("/api/calendar", 1)[0] + "/"
    try:
        upstream = requests.get(page_url, timeout=(5, 15))
        if upstream.status_code == 200 and "/api/calendar" in upstream.text:
            resp = Response(upstream.content, mimetype="text/html")
            resp.headers["Cache-Control"] = "no-cache"
            return resp
    except requests.RequestException as exc:
        log.warning("Calendar page unreachable at %s (%s) - using local copy", page_url, exc)
    if (STATIC_DIR / "talk-calendar.html").exists():
        return page("talk-calendar.html")
    return jsonify({"error": "calendar unreachable"}), 503


@app.route("/api/calendar", methods=["POST"])
def api_calendar():
    if not is_authorized(request):
        return jsonify({"error": "unauthorized"}), 401
    api_url, cal_key = calendar_target()
    if not api_url:
        return jsonify({"error": "calendar not set up on this machine"}), 404
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "invalid JSON body"}), 400
    try:
        upstream = requests.post(
            api_url, json=body,
            headers={"Authorization": f"Bearer {cal_key}"},
            timeout=(5, 30),
        )
    except requests.RequestException as exc:
        log.error("Could not reach the calendar bridge: %s", exc)
        return jsonify({"error": "calendar server unreachable (is the mini PC online?)"}), 503
    if upstream.status_code == 401:
        # Not the phone's fault: the calendar bridge rejected THIS machine's
        # key. Don't pass a 401 through (the page would think its own key
        # is wrong and ask for it again).
        log.error("Calendar bridge rejected the key in %s", CALENDAR_CONFIG)
        return jsonify({"error": "calendar server rejected this laptop's key"}), 502
    return (upstream.content, upstream.status_code, {"Content-Type": "application/json"})


@app.route("/api/apps")
def api_apps():
    if not is_authorized(request):
        return jsonify({"error": "unauthorized"}), 401
    apps = []
    if calendar_target()[0]:
        apps.append({"id": "calendar", "title": "Calendar", "icon": "calendar"})
    base = components_dir()
    for name, spec in VIEW_COMPONENTS.items():
        if spec.get("bridge_page") and not notes_target()[0]:
            continue
        if spec.get("vault") and not passwords_target()[0]:
            continue
        if spec.get("needs_config") == "status" and not status_target()[0]:
            continue
        if spec.get("needs_config") == "diet" and not diet_target()[0]:
            continue
        if spec.get("nexus_app"):
            continue  # opened by Ainara or from the history, not a tile
        if (base / name / "index.html").is_file():
            apps.append({"id": name, "title": spec["title"], "icon": spec.get("icon", "app"),
                         "launch": bool(spec.get("launch"))})
    return jsonify({"apps": apps})


# ---- choosing the model --------------------------------------------------
# The same switch the desktop uses: the model list and the chosen one live in
# Ainara's config (llm.providers / llm.selected_provider), and saving it makes
# PyBridge load the new model straight away. The phone only ever sees model
# names; keys and every other setting stay on the laptop, and only a name that
# is already in the configured list is accepted.
_model_lock = threading.Lock()


def _model_short(name: str) -> str:
    return name.split("/", 1)[1] if "/" in name else name


def _llm_models(cfg) -> tuple:
    llm = (cfg or {}).get("llm") or {}
    out = []
    for p in llm.get("providers") or []:
        if isinstance(p, dict) and isinstance(p.get("model"), str) and p["model"]:
            out.append({"id": p["model"], "name": _model_short(p["model"]),
                        "context": p.get("context_window")})
    return out, llm.get("selected_provider")


@app.route("/api/models")
def api_models():
    if not is_authorized(request):
        return jsonify({"error": "unauthorized"}), 401
    try:
        r = requests.get(CONFIG_URL, timeout=8)
        models, current = _llm_models(r.json())
    except (requests.RequestException, ValueError):
        return jsonify({"error": "Ainara unreachable — is she running?"}), 503
    return jsonify({"current": current, "models": models})


def _llm_fingerprint(cfg):
    """(model ids, how many providers have a key). Used to prove a switch
    changed nothing but the selected model."""
    provs = [p for p in ((cfg or {}).get("llm") or {}).get("providers") or [] if isinstance(p, dict)]
    return sorted(str(p.get("model")) for p in provs), sum(1 for p in provs if p.get("api_key"))


SNAPSHOT_DIR = Path(os.environ.get(
    "VOICE_SNAPSHOT_DIR", str(Path.home() / ".local" / "state" / "ainara" / "voice-bridge-snapshots")))


def _snapshot_config(cfg):
    """Owner-only copy of the full config taken before every model switch
    (it holds keys, so it never leaves this machine). Keeps the last 5."""
    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    SNAPSHOT_DIR.chmod(0o700)
    f = SNAPSHOT_DIR / ("config-%s.json" % time.strftime("%Y%m%d-%H%M%S"))
    f.write_text(json.dumps(cfg))
    f.chmod(0o600)
    for old in sorted(SNAPSHOT_DIR.glob("config-*.json"))[:-5]:
        try:
            old.unlink()
        except OSError:
            pass


@app.route("/api/model", methods=["POST"])
def api_model():
    if not is_authorized(request):
        return jsonify({"error": "unauthorized"}), 401
    body = request.get_json(silent=True)
    wanted = body.get("model") if isinstance(body, dict) else None
    if not isinstance(wanted, str):
        return jsonify({"error": "invalid request"}), 400
    with _model_lock:
        try:
            r = requests.get(CONFIG_URL, params={"show_sensitive": "true"}, timeout=8)
            before = r.json()
            models, _ = _llm_models(before)
            if not models:
                # An empty provider list means something is already wrong with
                # the config; never write on top of it.
                return jsonify({"error": "Ainara's config looks empty, so I did not change anything"}), 409
            if wanted not in {m["id"] for m in models}:
                return jsonify({"error": "unknown model"}), 404
            fp_before = _llm_fingerprint(before)
            _snapshot_config(before)
            # Only the one setting is sent. Ainara merges it into the config,
            # so nothing else in the file is rewritten. (The empty sections are
            # needed only because Ainara requires them to be present.)
            patch = {"llm": {"selected_provider": wanted}, "stt": {}, "tts": {}, "orakle": {}}
            up = requests.put(CONFIG_URL, json=patch, timeout=60)
            res = up.json() if up.content else {}
            after = requests.get(CONFIG_URL, params={"show_sensitive": "true"}, timeout=8).json()
            ok = (up.status_code == 200 and res.get("success")
                  and _llm_fingerprint(after) == fp_before
                  and (after.get("llm") or {}).get("selected_provider") == wanted)
            if not ok:
                log.error("Model switch left the config different (HTTP %s); restoring the snapshot", up.status_code)
                requests.put(CONFIG_URL, json=before, timeout=60)
                return jsonify({"error": "Switch undone: it would have changed more than the model"}), 502
        except (requests.RequestException, ValueError):
            return jsonify({"error": "Ainara unreachable — is she running?"}), 503
    return jsonify({"success": True, "current": wanted, "name": _model_short(wanted)})


# English voices in Kokoro v1.0 (id, display name, accent, gender). The accent
# decides the language setting Ainara's voice engine needs (en-us / en-gb).
KOKORO_VOICES = [
    ("af_heart", "Heart", "us", "F"), ("af_bella", "Bella", "us", "F"),
    ("af_nicole", "Nicole", "us", "F"), ("af_nova", "Nova", "us", "F"),
    ("af_sarah", "Sarah", "us", "F"), ("af_sky", "Sky", "us", "F"),
    ("af_alloy", "Alloy", "us", "F"), ("af_aoede", "Aoede", "us", "F"),
    ("af_jessica", "Jessica", "us", "F"), ("af_kore", "Kore", "us", "F"),
    ("af_river", "River", "us", "F"),
    ("am_adam", "Adam", "us", "M"), ("am_michael", "Michael", "us", "M"),
    ("am_eric", "Eric", "us", "M"), ("am_liam", "Liam", "us", "M"),
    ("am_onyx", "Onyx", "us", "M"), ("am_echo", "Echo", "us", "M"),
    ("am_fenrir", "Fenrir", "us", "M"), ("am_puck", "Puck", "us", "M"),
    ("am_santa", "Santa", "us", "M"),
    ("bf_emma", "Emma", "uk", "F"), ("bf_isabella", "Isabella", "uk", "F"),
    ("bf_alice", "Alice", "uk", "F"), ("bf_lily", "Lily", "uk", "F"),
    ("bm_george", "George", "uk", "M"), ("bm_daniel", "Daniel", "uk", "M"),
    ("bm_lewis", "Lewis", "uk", "M"), ("bm_fable", "Fable", "uk", "M"),
]
_VOICE_BY_ID = {v[0]: v for v in KOKORO_VOICES}


VOICE_CHOICE_FILE = Path(os.environ.get(
    "VOICE_CHOICE_FILE",
    str(Path.home() / ".config" / "ainara" / "voice_choice.json"),
))


def _current_voice():
    """The phone's saved choice if there is one, else the voice in the config."""
    try:
        d = json.loads(VOICE_CHOICE_FILE.read_text())
        if isinstance(d.get("voice"), str):
            return d["voice"]
    except (OSError, ValueError):
        pass
    try:
        cfg = requests.get(CONFIG_URL, timeout=8).json()
        return (((cfg.get("tts") or {}).get("modules") or {}).get("kokoro") or {}).get("default_voice")
    except (requests.RequestException, ValueError, AttributeError):
        return None


@app.route("/api/voices")
def api_voices():
    if not is_authorized(request):
        return jsonify({"error": "unauthorized"}), 401
    return jsonify({
        "current": _current_voice(),
        "voices": [{"id": i, "name": n, "accent": a, "gender": g} for i, n, a, g in KOKORO_VOICES],
    })


@app.route("/api/voice", methods=["POST"])
def api_voice():
    if not is_authorized(request):
        return jsonify({"error": "unauthorized"}), 401
    body = request.get_json(silent=True)
    wanted = body.get("voice") if isinstance(body, dict) else None
    if not isinstance(wanted, str) or wanted not in _VOICE_BY_ID:
        return jsonify({"error": "unknown voice"}), 404
    _, name, accent, _g = _VOICE_BY_ID[wanted]
    # Written to a small file of its own (never to ainara.yaml): Ainara's voice
    # engine re-reads it before each sentence. Atomic replace, owner-only.
    try:
        VOICE_CHOICE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = VOICE_CHOICE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps({"voice": wanted, "lang": "en-gb" if accent == "uk" else "en-us"}))
        tmp.chmod(0o600)
        os.replace(tmp, VOICE_CHOICE_FILE)
    except OSError as exc:
        log.error("Could not save the voice choice: %s", exc)
        return jsonify({"error": "couldn't save the voice"}), 500
    return jsonify({"success": True, "current": wanted, "name": name, "accent": accent})


@app.route("/api/app/<name>/open", methods=["POST"])
def api_app_open(name):
    if not is_authorized(request):
        return jsonify({"error": "unauthorized"}), 401
    spec = VIEW_COMPONENTS.get(name)
    if not spec or not spec.get("launch"):
        return jsonify({"error": "not found"}), 404
    skill, body = spec["launch"]
    try:
        upstream = requests.post(ORAKLE_RUN + skill, json=dict(body), timeout=(5, 45))
        payload = upstream.json()
    except requests.RequestException as exc:
        log.error("Could not reach Orakle for %s: %s", name, exc)
        return jsonify({"success": False, "error": "Ainara unreachable — is she running?"}), 503
    except ValueError:
        return jsonify({"success": False, "error": "unexpected reply from the skill"}), 502
    if isinstance(payload, dict) and isinstance(payload.get("result"), dict):
        payload = payload["result"]
    return jsonify(payload), (200 if upstream.ok else upstream.status_code)


@app.route("/api/skill/<skill>", methods=["POST"])
def api_skill(skill):
    """Calls from an interactive skill screen (e.g. football) -> that one
    skill on the laptop's Orakle. Only skills named in an "api" entry."""
    if not is_authorized(request):
        return jsonify({"error": "unauthorized"}), 401
    allowed = {spec["api"][1] for spec in VIEW_COMPONENTS.values() if spec.get("api")}
    if skill not in allowed:
        return jsonify({"error": "not found"}), 404
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "invalid JSON body"}), 400
    if skill == "user_tools_api_status":
        # The phone's status screen is the Sentinel's. Only ever read-only
        # status/refresh, and always aimed at the Sentinel.
        if not status_target()[0]:
            return jsonify({"error": "server status not set up on this machine"}), 404
        if body.get("action") not in ("status", "refresh"):
            return jsonify({"error": "not found"}), 404
        body = {"action": body["action"], "where": "server",
                **({"providers": body["providers"]} if isinstance(body.get("providers"), list) else {})}
    if skill == "user_tools_diet":
        # The Comeback screen: a short list of diary actions only, and
        # only once the diet link is set up on this laptop.
        if not diet_target()[0]:
            return jsonify({"error": "diet not set up on this machine"}), 404
        if body.get("action") not in DIET_PHONE_ACTIONS:
            return jsonify({"error": "not found"}), 404
    try:
        upstream = requests.post(ORAKLE_RUN + skill, json=body, timeout=(5, 60))
        # An older copy of the skill (e.g. on the server itself) may not know
        # the optional settings we add: drop whichever one it names and retry.
        for _ in range(2):
            if upstream.status_code < 400:
                break
            hit = [k for k in ("where", "providers") if k in body
                   and ("unexpected keyword argument '%s'" % k).encode() in upstream.content]
            if not hit:
                break
            body = {k: v for k, v in body.items() if k not in hit}
            upstream = requests.post(ORAKLE_RUN + skill, json=body, timeout=(5, 60))
    except requests.RequestException as exc:
        log.error("Could not reach Orakle for %s: %s", skill, exc)
        return jsonify({"error": "Ainara unreachable — is she running?"}), 503
    return (upstream.content, upstream.status_code, {"Content-Type": "application/json"})


def read_client_config(path: Path):
    try:
        data = json.loads(path.read_text())
        url, key = data.get("bridge_url"), data.get("api_key")
        if url and key:
            return url, key
    except Exception:  # noqa: BLE001 - missing/invalid config = feature off
        pass
    return None, None


def notes_target():
    return read_client_config(NOTES_CONFIG)


def passwords_target():
    return read_client_config(PASSWORDS_CONFIG)


def status_target():
    return read_client_config(STATUS_CONFIG)


def diet_target():
    return read_client_config(DIET_CONFIG)


def vault_nav(payload) -> dict:
    """From a vault skill result keep only where the app should open:
    an entry id, a name to find, 'make a password for it', the generator."""
    src = payload.get("open") if isinstance(payload, dict) else None
    if not isinstance(src, dict):
        return {}
    nav = {}
    if isinstance(src.get("entry_id"), int) and not isinstance(src.get("entry_id"), bool):
        nav["entry_id"] = src["entry_id"]
    if isinstance(src.get("title"), str) and src["title"].strip():
        nav["title"] = src["title"].strip()[:120]
    if src.get("generate") is True:
        nav["generate"] = True
    if src.get("tab") == "generator":
        nav["tab"] = "generator"
    if src.get("mode") in ("passphrase", "random"):
        nav["mode"] = src["mode"]
    return nav


@app.route("/api/passwords", methods=["POST"])
def api_passwords():
    """The vault page's calls -> the mini PC's passwords bridge, with the
    laptop's own key for it. Ciphertext and entry names only."""
    auth = request.headers.get("Authorization", "")
    supplied = auth[7:] if auth.startswith("Bearer ") else ""
    if not supplied or not hmac.compare_digest(supplied, VAULT_PAGE_KEY):
        return jsonify({"error": "unauthorized"}), 401
    api_url, pw_key = passwords_target()
    if not api_url:
        return jsonify({"error": "vault not set up on this machine"}), 404
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "invalid JSON body"}), 400
    if str(body.get("action", "")).strip().lower() in VAULT_BLOCKED_ACTIONS:
        return jsonify({"success": False, "error": "Not available from the phone. Use the vault on your laptop."}), 403
    try:
        upstream = requests.post(api_url, json=body, timeout=(5, 30),
                                 headers={"Authorization": f"Bearer {pw_key}"})
    except requests.RequestException as exc:
        log.error("Could not reach the passwords bridge: %s", exc)
        return jsonify({"success": False, "error": "Can't reach the vault on the mini PC."}), 503
    if upstream.status_code == 401:
        log.error("Passwords bridge rejected the key in %s", PASSWORDS_CONFIG)
        return jsonify({"success": False, "error": "vault server rejected this laptop's key"}), 502
    resp = Response(upstream.content, status=upstream.status_code,
                    mimetype="application/json")
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _notes_base(api_url: str) -> str:
    return api_url.rsplit("/api/notes", 1)[0]


def _notes_reply(upstream):
    if upstream.status_code == 401:
        log.error("Notes bridge rejected the key in %s", NOTES_CONFIG)
        return jsonify({"error": "notes server rejected this laptop's key"}), 502
    return (upstream.content, upstream.status_code,
            {"Content-Type": upstream.headers.get("Content-Type", "application/json")})


@app.route("/api/notes", methods=["POST"])
def api_notes():
    if not is_authorized(request):
        return jsonify({"error": "unauthorized"}), 401
    api_url, notes_key = notes_target()
    if not api_url:
        return jsonify({"error": "notes not set up on this machine"}), 404
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "invalid JSON body"}), 400
    try:
        upstream = requests.post(api_url, json=body, timeout=(5, 30),
                                 headers={"Authorization": f"Bearer {notes_key}"})
    except requests.RequestException as exc:
        log.error("Could not reach the notes bridge: %s", exc)
        return jsonify({"error": "notes server unreachable (is the mini PC online?)"}), 503
    return _notes_reply(upstream)


@app.route("/api/notes/upload", methods=["POST"])
def api_notes_upload():
    if not is_authorized(request):
        return jsonify({"error": "unauthorized"}), 401
    api_url, notes_key = notes_target()
    if not api_url:
        return jsonify({"error": "notes not set up on this machine"}), 404
    f = request.files.get("file")
    if f is None:
        return jsonify({"error": "no file"}), 400
    try:
        upstream = requests.post(
            _notes_base(api_url) + "/api/notes/upload",
            headers={"Authorization": f"Bearer {notes_key}"},
            files={"file": (f.filename or "file", f.stream, f.mimetype or "application/octet-stream")},
            data=request.form.to_dict(),
            timeout=(5, 300),
        )
    except requests.RequestException as exc:
        log.error("Upload to the notes bridge failed: %s", exc)
        return jsonify({"error": "notes server unreachable (is the mini PC online?)"}), 503
    return _notes_reply(upstream)


@app.route("/files/<int:att_id>/<path:name>")
def notes_file(att_id, name):
    # The notes page puts the key in ?k= (it's used straight in <img src>).
    supplied = request.args.get("k", "")
    if not supplied or not hmac.compare_digest(supplied, API_KEY):
        return jsonify({"error": "unauthorized"}), 401
    api_url, notes_key = notes_target()
    if not api_url:
        return jsonify({"error": "notes not set up on this machine"}), 404
    params = {"k": notes_key}
    if request.args.get("download"):
        params["download"] = "1"
    from urllib.parse import quote
    try:
        upstream = requests.get(f"{_notes_base(api_url)}/files/{att_id}/{quote(name)}",
                                params=params, stream=True, timeout=(5, 120))
    except requests.RequestException as exc:
        log.error("Could not fetch a notes file: %s", exc)
        return jsonify({"error": "notes server unreachable"}), 503
    if upstream.status_code != 200:
        upstream.close()
        return jsonify({"error": "file not found"}), 404 if upstream.status_code != 401 else 502
    headers = {"Cache-Control": "private, max-age=3600"}
    for h in ("Content-Type", "Content-Length", "Content-Disposition"):
        if upstream.headers.get(h):
            headers[h] = upstream.headers[h]
    return Response(upstream.iter_content(65536), status=200, headers=headers)


@app.route("/api/attachment/<ref>")
def api_attachment(ref):
    """A stored render payload by id, for chart cards in the history."""
    if not is_authorized(request):
        return jsonify({"error": "unauthorized"}), 401
    blob = fetch_blob(ref)
    if blob is None:
        return jsonify({"error": "not found"}), 404
    return jsonify(blob)


@app.route("/view/<name>/")
@app.route("/view/<name>/<path:asset>")
def serve_view(name, asset="index.html"):
    if name not in VIEW_COMPONENTS:
        return jsonify({"error": "not found"}), 404
    base = view_base(name)
    if asset == "index.html":
        # The page itself needs the key; its fonts/images (relative paths)
        # are plain static files and load without it.
        if not is_authorized(request):
            return jsonify({"error": "unauthorized"}), 401
    elif Path(asset).suffix.lower() not in VIEW_ASSET_TYPES:
        return jsonify({"error": "not found"}), 404
    if not (base / asset).is_file():
        return jsonify({"error": "not found"}), 404
    if asset == "index.html" and VIEW_COMPONENTS[name].get("vault"):
        if not passwords_target()[0]:
            return jsonify({"error": "vault not set up on this machine"}), 404
        html = (base / asset).read_text(encoding="utf-8")
        html = html.replace("__BRIDGE_API_KEY__", VAULT_PAGE_KEY, 1)
        resp = Response(html, mimetype="text/html")
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Content-Security-Policy"] = "frame-ancestors 'self'"
        return resp
    if asset == "index.html" and VIEW_COMPONENTS[name].get("bridge_page"):
        if not notes_target()[0]:
            return jsonify({"error": "notes not set up on this machine"}), 404
        html = (base / asset).read_text(encoding="utf-8")
        html = html.replace("__BRIDGE_API_KEY__", API_KEY, 1)
        head, sep, tail = html.rpartition("</body>")
        html = (head + NOTES_NAV_SCRIPT + sep + tail) if sep else html + NOTES_NAV_SCRIPT
        resp = Response(html, mimetype="text/html")
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["Referrer-Policy"] = "no-referrer"
        return resp
    api = VIEW_COMPONENTS[name].get("api")
    if (asset == "index.html" and VIEW_COMPONENTS[name].get("needs_config") == "diet"
            and not diet_target()[0]):
        return jsonify({"error": "diet not set up on this machine"}), 404
    if (asset == "index.html" and VIEW_COMPONENTS[name].get("needs_config") == "status"
            and not status_target()[0]):
        return jsonify({"error": "server status not set up on this machine"}), 404
    if asset == "index.html" and api:
        # Point the screen's own Ainara address at this bridge instead
        # (the phone can't reach the laptop's localhost).
        original, skill = api
        html = (base / asset).read_text(encoding="utf-8")
        proxied = f"/api/skill/{skill}?key={API_KEY}"
        resp = Response(html.replace(original, proxied), mimetype="text/html")
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["Referrer-Policy"] = "no-referrer"
        return resp
    resp = send_from_directory(base, asset)  # refuses paths outside base
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


def page(name):
    resp = send_from_directory(STATIC_DIR, name)
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/")
def serve_app():
    # The key, if present as ?key=..., is handled client-side by talk.html
    # (moved to localStorage, then stripped from the URL).
    return page("talk.html")


@app.route("/talk-manifest.json")
def manifest():
    return send_from_directory(STATIC_DIR, "talk-manifest.json")


@app.route("/icon-180.png")
def icon_small():
    return send_from_directory(STATIC_DIR, "talk-icon-180.png")


@app.route("/ainara-logo.png")
def brand_logo():
    resp = send_from_directory(STATIC_DIR, "ainara-logo.png")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/icon-512.png")
def icon_large():
    return send_from_directory(STATIC_DIR, "talk-icon-512.png")


@app.route("/health")
def health():
    return jsonify({"status": "ok"})


if __name__ == "__main__":
    print(f"Voice bridge listening on {HOST}:{PORT}")
    print(f"Proxying /api/talk -> {STT_URL} then {CHAT_URL}")
    app.run(host=HOST, port=PORT, threaded=True)
