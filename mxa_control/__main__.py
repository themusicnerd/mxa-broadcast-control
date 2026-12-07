"""Run MXA Broadcast Control.

    mxa-broadcast-control                 # tray icon + opens the control page
    mxa-broadcast-control --headless      # server only (Linux server, service, Docker...)
    mxa-broadcast-control --bind 0.0.0.0 --port 8310 --headless
"""
import argparse
import os
import sys
import threading
import time
import webbrowser

if __package__ in (None, ""):  # running as a frozen exe or `python mxa_control/__main__.py`
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    __package__ = "mxa_control"

from mxa_control import __version__, server  # noqa: E402

DEFAULT_PORT = 8310


class App:
    def __init__(self, bind, port, tray):
        self.bind, self.port, self.tray = bind, port, tray
        self.httpd = None
        self.stopped = threading.Event()
        self.on_port_change = None

    def url(self):
        host = "127.0.0.1" if self.bind in ("0.0.0.0", "") else self.bind
        return f"http://{host}:{self.port}/"

    def start(self):
        self.httpd = server.make_server(self.bind, self.port)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def change_port(self, port):
        if port == self.port:
            return
        old = self.httpd
        self.httpd = server.make_server(self.bind, port)  # bind the new port first
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.port = port
        print(f"Now serving on {self.url()}", flush=True)
        threading.Thread(target=lambda: (old.shutdown(), old.server_close()), daemon=True).start()
        if self.on_port_change:
            self.on_port_change(port)

    def stop(self):
        if self.httpd:
            self.httpd.shutdown()
        self.stopped.set()


def main(argv=None):
    p = argparse.ArgumentParser(prog="mxa-broadcast-control", description="Web control for Shure MXA310/MXA910 mics")
    p.add_argument("--port", type=int, help=f"web port (default: saved setting or {DEFAULT_PORT})")
    p.add_argument("--bind", default=None,
                   help="address to listen on (default 127.0.0.1; use 0.0.0.0 to allow other machines - there is no login!)")
    p.add_argument("--headless", action="store_true", help="no tray icon, don't open a browser")
    p.add_argument("--no-browser", action="store_true", help="don't open the control page on start")
    p.add_argument("--config", help="folder for mics.json / settings.json")
    p.add_argument("--version", action="version", version=__version__)
    a = p.parse_args(argv)

    if a.config:
        os.environ["MXA_CONTROL_CONFIG"] = a.config
    settings = server.load_settings()
    port = a.port or settings.get("port") or DEFAULT_PORT
    bind = a.bind or settings.get("bind") or "127.0.0.1"

    tray = not a.headless
    if tray:
        try:
            import pystray  # noqa: F401
            from PIL import Image  # noqa: F401
        except Exception as e:
            print(f"Tray icon unavailable ({e}); running headless.", flush=True)
            tray = False

    app = App(bind, port, tray)
    server.APP = app
    try:
        app.start()
    except OSError as e:
        # Already running? Then just open the existing control page.
        try:
            import urllib.request
            with urllib.request.urlopen(f"{app.url()}api/app", timeout=2) as r:
                if r.status == 200 and not a.headless:
                    webbrowser.open(app.url())
                    return 0
        except Exception:
            pass
        print(f"Can't listen on {bind}:{port}: {e}. Try --port.", file=sys.stderr)
        return 1
    print(f"MXA Broadcast Control {__version__} on {app.url()}  (config: {server.config_dir()})", flush=True)
    if bind not in ("127.0.0.1", "localhost"):
        print("WARNING: listening on the network with no login - anyone who can reach this port can control your mics.",
              flush=True)

    if not a.headless and not a.no_browser:
        threading.Timer(0.8, webbrowser.open, (app.url(),)).start()

    if tray:
        try:
            from mxa_control import tray as tray_mod
            tray_mod.run(app)
            return 0
        except Exception as e:  # e.g. no display on Linux
            print(f"Tray icon failed ({e}); running without it. Ctrl+C to quit.", flush=True)
            app.tray = False
    try:
        while not app.stopped.wait(1):
            pass
    except KeyboardInterrupt:
        app.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
