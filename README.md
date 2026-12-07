# MXA Broadcast Control

A small web app for using **Shure MXA310** table mics and **MXA910** ceiling arrays as broadcast audience mics.
It runs as a tray / menu-bar app on Windows and macOS, or headless on a server, and everything is controlled
from a web page.

> Not made by or affiliated with Shure. Use at your own risk on show-critical gear.

## What it does

**MXA310**
- Two beams with their own LED colours (e.g. red and blue). The LED ring segments show where each beam points.
- Change polar pattern and angle for each beam, or switch a beam off (lobe disabled).
- Beams 3 and 4 can mirror beams A and B (so the ring shows only two beams) or be controlled on their own.
- Turns off the mute-button icon LED while keeping the ring.
- Top view of the beams plus a side (elevation) view, for table or ceiling mounting.

**MXA910** (MXA920 should work too, but is untested)
- Eight steerable lobes: on/off, width, and X/Y/Z position. Click any of the views to move the selected lobe there.
- A drawn mic, with its light bar in the corner where it really is, and views that match how it's mounted:
  - **Ceiling** or **table / floor**: a plan view plus side views across X and Y.
  - **Wall (vertical)**: a top view with the mic at the bottom, plus front and side views.
- The plan view is oriented like the coverage page in Shure's own web UI (+X right, +Y up, seen from above a
  ceiling mic). **Rotate** turns it in 90° steps to match your room, and the app remembers this for each mic.
- **Auto position**: the mic listens for about 9 seconds and steers the lobe to whoever is talking. You can then
  keep the new position or undo it.
- Array height setting. The mic won't steer a lobe further from its face than this, so on a wall raise it (up to
  9.14 m) to reach further into the room.
- LED colour and flash for the whole mic. The MXA910 has one LED, so it can't show beams.

**Every mic**
- A mic list. Tick several mics to change them all at once (only mics of the same model get the change).
- Discover mics on a subnet.
- **ID** buttons flash a whole mic or a single beam so you can find it in the room.
- Live level meters for each channel and the automix output.
- Read and set the device name, Dante name, and control/Dante IP addresses.
- The beam you're editing is drawn solid and the others are faded.

## Download

Get the latest build from [Releases](../../releases):

- **Windows**: `MXA-Broadcast-Control-windows.zip` contains a single `.exe`. Run it to get a tray icon and the
  control page in your browser. Right-click the tray icon for *Open control page*, *Web port* and *Quit*.
- **macOS**: `MXA-Broadcast-Control-macos.zip` contains an app that lives in the menu bar (no Dock icon).
  The build isn't notarised, so the first time you open it, right-click the app and choose **Open**.

To change the web port, use the **App** panel at the bottom of the control page, or the tray menu's *Web port*
item, which opens that panel. The app remembers the new port.

## Run from source / headless server

Needs Python 3.9 or later. The server uses only the standard library. The tray icon needs `pystray` and `Pillow`.

```sh
pip install -r requirements.txt      # only needed for the tray icon
python run.py                        # tray icon + opens the browser
python run.py --headless             # no tray, no browser (servers, services, Docker)
python run.py --headless --bind 0.0.0.0 --port 8310
```

Options: `--port`, `--bind` (default `127.0.0.1`), `--headless`, `--no-browser`, `--config DIR`.

> **There is no login.** If you use `--bind 0.0.0.0`, anyone who can reach that port can steer, rename and
> re-address your mics. Keep it on a trusted control network.

Settings (`mics.json`, `settings.json`) are stored in:
- Windows: `%APPDATA%\mxa-broadcast-control`
- macOS: `~/Library/Application Support/mxa-broadcast-control`
- Linux: `~/.config/mxa-broadcast-control`

### Linux service example

```ini
# /etc/systemd/system/mxa-broadcast-control.service
[Unit]
Description=MXA Broadcast Control
After=network-online.target

[Service]
ExecStart=/usr/bin/python3 /opt/mxa-broadcast-control/run.py --headless --bind 0.0.0.0 --port 8310
Restart=always
User=mxa

[Install]
WantedBy=multi-user.target
```

## How it talks to the mics

- **Shure command strings** (TCP 2202): beams, LEDs, metering and identify.
- **The mic's own web-UI protocol** (a websocket on port 80): device and Dante names, IP settings, lobe on/off
  and per-lobe identify. Shure doesn't document these over command strings. See
  [`mxa_control/shure_dmp.py`](mxa_control/shure_dmp.py).

The MXA310 can only show two LED colours at once: its "muted" and "unmuted" colours. Each ring segment follows
its lobe's LED-in state, and the app sets the mute logic so that muting isn't affected.

Tested on MXA310 firmware 6.0.23 and MXA910 firmware 6.6.0.6.

## Building

Pushing a tag like `v1.0.1` runs the GitHub Actions workflow. It builds the Windows `.exe` and the macOS `.app`
with PyInstaller and attaches them to the release. To build locally:

```sh
pip install -r requirements.txt pyinstaller
pyinstaller --onefile --windowed --name "MXA Broadcast Control" --icon mxa_control/web/icon.ico \
  --add-data "mxa_control/web;mxa_control/web" run.py      # on macOS use ':' instead of ';'
```
