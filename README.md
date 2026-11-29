# Ainara Phone

Talk to your [Ainara](https://github.com/khromalabs/ainara) assistant from your phone: chat, voice in and
out, chat history and search, pick the AI model, and pick a US/UK voice. Add it to your phone's home
screen and it opens like an app — reachable anywhere over your own [Tailscale](https://tailscale.com)
network, with no ports opened to the public internet.

This bridge just connects your phone back to the same computer Ainara is already installed on — nothing
runs in the cloud. Ainara itself is local-first: it can run entirely on local LLM providers, or you can
point it at cloud providers (OpenAI, Anthropic, etc.) from its own settings, same as using it from your
desktop. Either way, your data and the bridge's key never leave your own Tailscale network.

This is the bridge that other Ainara phone skills (such as
[ainara-football](https://github.com/1dave-max/ainara-football)'s `phone/` app) plug into for remote
access — install this first if you want any of those working on your phone.

![Ainara Phone — home screen, tap to talk](./docs/screenshot-home.png)

Pick your platform for install instructions:

- **[Linux](./linux/README.md)** — systemd service, shell installer, Tailscale `serve`.
- **[Windows](./windows/README.md)** — PowerShell install scripts, a background Scheduled Task, Tailscale
  `serve`.

Both folders ship the same bridge (`voice_bridge.py`) and phone page (`static/talk.html`) — only the
install method and service mechanism differ.

## How it works, in short

The installer copies a small Flask bridge onto the machine that runs Ainara, alongside a `kokoro.py` patch
that lets you switch between US/UK voices from the phone. The bridge:

- generates its own random key on first run (never a value baked into this repo) and saves it locally,
- serves the phone page and proxies its requests to Ainara's own local API (PyBridge, port 8101),
- is only reachable over Tailscale, with that key — `tailscale serve` fronts it with HTTPS (needed for the
  phone's microphone), and the bridge itself only listens on `127.0.0.1`.

The link the installer prints you (and that `show-key.ps1` / re-running `install.sh` can print again)
contains that key. Treat it like a password — anyone with the link can talk to your Ainara.

## Skills built on top of this

Everything on the phone's home screen beyond the talk circle — Movies, Trading Lab, Server status,
Calendar, and so on — is just an Ainara skill with its own phone page, reached through this same bridge.
Any user can write a custom skill like these; Ainara runs all of them underneath. A few examples from this
setup:

<table>
<tr>
<td><img src="./docs/screenshot-movies.png" width="260" alt="Movies skill — trending titles"><br>Movies</td>
<td><img src="./docs/screenshot-tradinglab.png" width="260" alt="Trading Lab skill — how it works"><br>Trading Lab</td>
</tr>
<tr>
<td><img src="./docs/screenshot-server.png" width="260" alt="Server status skill — mini server dashboard"><br>Server status</td>
<td><img src="./docs/screenshot-calendar.png" width="260" alt="Calendar skill — month view"><br>Calendar</td>
</tr>
</table>

None of these specific skills ship in this repo — they're personal add-ons shown here just to illustrate
what's possible once the bridge is installed.

## Not included

The Calendar, Notes, Movies, Football, Passwords and Diet screens are personal add-ons and are not part of
this package. They appear on the phone only if the matching Ainara skills and their own phone links are
set up separately.

---

Part of **Ainara In Action** — skills built on top of [Ainara](https://github.com/khromalabs/ainara),
a local-first AI assistant. <!-- add your YouTube channel link here -->
