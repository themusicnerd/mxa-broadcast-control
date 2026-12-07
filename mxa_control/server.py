"""HTTP server and API for MXA Broadcast Control.

Talks to Shure MXA310 / MXA910 microphones two ways:
  * command strings over TCP 2202 (beams, LEDs, metering) - documented by Shure
  * the mic's own web-UI protocol (names, IP settings, lobe on/off, lobe identify) - see shure_dmp.py
"""
import ipaddress
import json
import os
import re
import socket
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import shure_dmp

MIC_PORT = 2202
APP_NAME = "mxa-broadcast-control"
WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
STATIC = {"/": ("index.html", "text/html; charset=utf-8"),
          "/index.html": ("index.html", "text/html; charset=utf-8"),
          "/icon.png": ("icon.png", "image/png"),
          "/favicon.ico": ("icon.png", "image/png")}

# Only these command words may be sent from the page.
ALLOWED = re.compile(
    r"^(GET|SET) (\d )?(ALL|LED_COLOR_MUTED|LED_COLOR_UNMUTED|LED_STATE_MUTED|LED_STATE_UNMUTED|"
    r"LED_BRIGHTNESS|MUTE_CONTROL_FUNC|CHAN_LED_IN_STATE|CHAN_MUTE_STATUS_LED_STATE|POLAR_PATTERN|"
    r"LOBE_ANGLE|BEAM_X|BEAM_Y|BEAM_Z|BEAM_W|DEV_LED_IN_STATE|ARRAY_HEIGHT|NUM_ACTIVE_MICS|AUDIO_MUTE|DEVICE_AUDIO_MUTE|FLASH|MODEL|"
    r"DEVICE_ID|FW_VER|CHAN_NAME|NA_DEVICE_NAME)( [A-Z0-9_]+)?$"
)


# ---------------- config ----------------
def config_dir():
    if os.environ.get("MXA_CONTROL_CONFIG"):
        d = os.environ["MXA_CONTROL_CONFIG"]
    elif sys.platform == "win32":
        d = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), APP_NAME)
    elif sys.platform == "darwin":
        d = os.path.expanduser(f"~/Library/Application Support/{APP_NAME}")
    else:
        d = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), APP_NAME)
    os.makedirs(d, exist_ok=True)
    return d


def settings_file():
    return os.path.join(config_dir(), "settings.json")


def load_settings():
    try:
        with open(settings_file(), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_settings(**kw):
    s = load_settings()
    s.update(kw)
    with open(settings_file(), "w", encoding="utf-8") as f:
        json.dump(s, f, indent=2)
    return s


def port_free(bind, port):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind((bind, port))
        return True
    except OSError:
        return False


# Set by __main__: object with .port, .bind, .headless, .tray and .change_port(port)
APP = None


def mics_file():
    return os.path.join(config_dir(), "mics.json")


def load_mics():
    try:
        with open(mics_file(), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def save_mics(mics):
    clean = []
    for m in mics:
        ip = str(ipaddress.IPv4Address(str(m.get("ip", "")).strip()))  # raises if invalid
        mount = m.get("mount") or ("ceiling" if m.get("ceiling") else "table")
        if mount not in ("table", "ceiling", "wall"):
            raise ValueError(f"bad mount {mount!r}")
        model = re.sub(r"[^A-Za-z0-9-]", "", str(m.get("model", "")))[:16]
        try:
            rot = int(m.get("rot", 0)) % 360
        except (TypeError, ValueError):
            rot = 0
        if rot not in (0, 90, 180, 270):
            rot = 0
        clean.append({"name": str(m.get("name", ""))[:40] or ip, "ip": ip, "mount": mount, "model": model, "rot": rot})
    path = mics_file()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(clean, f, indent=2)
    os.replace(tmp, path)
    return clean


# ---------------- mic connections (command strings) ----------------
class Mic:
    def __init__(self, ip):
        self.ip = ip
        self.lock = threading.Lock()
        self.sock = None

    def _drain(self, wait):
        data = b""
        deadline = time.time() + wait
        while time.time() < deadline:
            try:
                chunk = self.sock.recv(65536)
                if not chunk:
                    raise ConnectionError("mic closed connection")
                data += chunk
                deadline = time.time() + 0.15
            except socket.timeout:
                pass
        return data.decode("ascii", "replace")

    def meters(self):
        """Peak and RMS for every output (0-60 = -60..0 dBFS). Last output is the automix."""
        with self.lock:
            if self.sock is None:
                self.sock = socket.create_connection((self.ip, MIC_PORT), timeout=2)
            self.sock.settimeout(0.05)
            self.sock.sendall(b"< GET 0 AUDIO_IN_PEAK_LVL >< GET 0 AUDIO_IN_RMS_LVL >")
            got, buf, deadline, quiet = {}, "", time.time() + 0.8, None
            while time.time() < deadline:
                try:
                    chunk = self.sock.recv(65536)
                    if not chunk:
                        raise ConnectionError("mic closed connection")
                    buf += chunk.decode("ascii", "replace")
                    quiet = time.time() + 0.08
                except socket.timeout:
                    if quiet and time.time() > quiet:
                        break
            for ch, kind, v in re.findall(r"REP (\d) AUDIO_IN_(PEAK|RMS)_LVL (\d+)", buf):
                got[(int(ch), kind)] = int(v)
            self.sock.settimeout(0.25)
            n = max([c for c, _ in got] or [0])
            return {k.lower(): [got.get((c, k)) for c in range(1, n + 1)] for k in ("PEAK", "RMS")}

    def send(self, cmds, wait=0.35):
        with self.lock:
            for attempt in range(2):
                try:
                    if self.sock is None:
                        self.sock = socket.create_connection((self.ip, MIC_PORT), timeout=2)
                        self.sock.settimeout(0.25)
                    self._drain(0.05)  # discard unsolicited reports
                    out = []
                    for c in cmds:
                        self.sock.sendall(f"< {c} >".encode("ascii"))
                        out.append(self._drain(1.5 if c.endswith("ALL") else wait))
                    return re.findall(r"<\s*(REP [^>]*?)\s*>", "".join(out))
                except (OSError, ConnectionError):
                    self.close()
                    if attempt:
                        raise

    def close(self):
        try:
            self.sock and self.sock.close()
        except OSError:
            pass
        self.sock = None


_mics = {}
_mics_lock = threading.Lock()
_pool = ThreadPoolExecutor(max_workers=16)


def mic(ip):
    with _mics_lock:
        if ip not in _mics:
            _mics[ip] = Mic(ip)
        return _mics[ip]


INFO_CMDS = ["GET MODEL", "GET DEVICE_ID", "GET NA_DEVICE_NAME", "GET SERIAL_NUM", "GET FW_VER",
             "GET IP_ADDR_SHURE_CONTROL", "GET IP_SUBNET_SHURE_CONTROL", "GET CONTROL_MAC_ADDR",
             "GET IP_ADDR_NET_AUDIO_PRIMARY", "GET IP_SUBNET_NET_AUDIO_PRIMARY", "GET 0 NA_CHAN_NAME"]


def parse_info(reps):
    info, chans = {}, {}
    for r in reps:
        m = re.match(r"REP (\d) NA_CHAN_NAME \{(.*)\}$", r)
        if m:
            chans[int(m.group(1))] = m.group(2).strip()
            continue
        m = re.match(r"REP ([A-Z_]+) \{?(.*?)\}?$", r)
        if m:
            info[m.group(1)] = m.group(2).strip()
    info["DANTE_CHANNELS"] = [chans.get(c, "") for c in range(1, max(chans or [0]) + 1)]
    return info


def probe(ip, timeout=0.4):
    """Return the mic's info if something answers Shure command strings at ip."""
    try:
        s = socket.create_connection((ip, MIC_PORT), timeout=timeout)
    except OSError:
        return None
    s.close()
    m = Mic(ip)
    try:
        info = parse_info(m.send(INFO_CMDS, wait=0.25))
    except Exception:
        return None
    finally:
        m.close()
    return info if info.get("MODEL") else None


def discover(cidr):
    net = ipaddress.IPv4Network(cidr, strict=False)
    if net.num_addresses > 1024:
        raise ValueError("range too big - use /22 or smaller")
    hosts = [str(h) for h in net.hosts()]
    with ThreadPoolExecutor(max_workers=128) as ex:
        return [dict(info, ip=ip) for ip, info in zip(hosts, ex.map(probe, hosts)) if info]


def local_networks():
    """Best-guess /24s for this machine's IPv4 addresses."""
    nets = set()
    try:
        for ai in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = ai[4][0]
            if not ip.startswith(("127.", "169.254.")):
                nets.add(str(ipaddress.IPv4Network(ip + "/24", strict=False)))
    except OSError:
        pass
    return sorted(nets)


def send_many(ips, cmds):
    def one(ip):
        try:
            return ip, {"reps": mic(ip).send(cmds)}
        except Exception as e:
            return ip, {"error": str(e) or e.__class__.__name__}
    return dict(_pool.map(one, ips))


# ---------------- HTTP ----------------
class Handler(BaseHTTPRequestHandler):
    server_version = "MXABroadcastControl"

    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _known(self, ip):
        return ip in {m["ip"] for m in load_mics()}

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in STATIC:
            name, ctype = STATIC[path]
            with open(os.path.join(WEB_DIR, name), "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(body)
        elif path == "/api/app":
            self._json({"port": APP.port if APP else None, "bind": APP.bind if APP else None,
                        "tray": bool(APP and APP.tray), "config": config_dir()})
        elif path == "/api/mics":
            self._json({"mics": load_mics(), "networks": local_networks()})
        else:
            self.send_error(404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self._json({"error": "bad JSON"}, 400)

        if self.path == "/api/mics":
            try:
                return self._json({"mics": save_mics(body["mics"])})
            except (ValueError, KeyError, TypeError) as e:
                return self._json({"error": f"invalid mic list: {e}"}, 400)

        if self.path == "/api/app":
            try:
                port = int(body.get("port"))
            except (TypeError, ValueError):
                return self._json({"error": "port must be a number"}, 400)
            if not 1024 <= port <= 65535:
                return self._json({"error": "port must be 1024-65535"}, 400)
            if APP is None:
                return self._json({"error": "not running as the app"}, 400)
            if port != APP.port and not port_free(APP.bind, port):
                return self._json({"error": f"port {port} is already in use"}, 409)
            save_settings(port=port)
            threading.Timer(0.5, APP.change_port, (port,)).start()
            return self._json({"ok": True, "port": port})

        if self.path == "/api/discover":
            try:
                return self._json({"found": discover(body.get("cidr", ""))})
            except ValueError as e:
                return self._json({"error": str(e)}, 400)

        if self.path == "/api/cmd":
            ips, cmds = body.get("ips", []), body.get("cmds", [])
            unknown = [ip for ip in ips if not self._known(ip)]
            if unknown:
                return self._json({"error": f"not in mic list: {unknown}"}, 400)
            bad = [c for c in cmds if not ALLOWED.match(c)]
            if bad:
                return self._json({"error": f"not allowed: {bad}"}, 400)
            return self._json({"results": send_many(ips, cmds)})

        if self.path in ("/api/info", "/api/meters"):
            ip = body.get("ip")
            if not self._known(ip):
                return self._json({"error": "not in mic list"}, 400)
            try:
                if self.path == "/api/meters":
                    return self._json(mic(ip).meters())
                return self._json({"info": parse_info(mic(ip).send(INFO_CMDS, wait=0.25))})
            except Exception as e:
                mic(ip).close()
                return self._json({"error": str(e) or e.__class__.__name__}, 502)

        if self.path == "/api/identify/lobes":
            ip = body.get("ip")
            if not self._known(ip):
                return self._json({"error": "not in mic list"}, 400)
            try:
                shure_dmp.flash_lobes(ip, body.get("lobes", []), bool(body.get("on")))
                return self._json({"ok": True})
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            except Exception as e:
                return self._json({"error": str(e) or e.__class__.__name__}, 502)

        if self.path == "/api/autopos":
            ip, action = body.get("ip"), body.get("action")
            if not self._known(ip) or action not in ("start", "status"):
                return self._json({"error": "bad request"}, 400)
            try:
                if action == "start":
                    shure_dmp.auto_position(ip, body.get("lobe"))
                return self._json(shure_dmp.auto_position_status(ip, body.get("lobe")))
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            except Exception as e:
                return self._json({"error": str(e) or e.__class__.__name__}, 502)

        if self.path in ("/api/lobes/get", "/api/lobes/set"):
            ips = body.get("ips") or [body.get("ip")]
            count = int(body.get("count", 4))
            if not ips or any(not self._known(ip) for ip in ips) or not 1 <= count <= 8:
                return self._json({"error": "not in mic list"}, 400)

            def one(ip):
                try:
                    if self.path == "/api/lobes/set":
                        shure_dmp.set_lobes(ip, body.get("states", {}))
                    return ip, {"lobes": shure_dmp.get_lobes(ip, count)}
                except Exception as e:
                    return ip, {"error": str(e) or e.__class__.__name__}
            return self._json({"results": dict(_pool.map(one, ips))})

        if self.path.startswith("/api/net/"):
            ip = body.get("ip")
            mics_list = load_mics()
            if ip not in {m["ip"] for m in mics_list}:
                return self._json({"error": "not in mic list"}, 400)
            try:
                if self.path == "/api/net/get":
                    return self._json({"settings": shure_dmp.read_settings(ip)})
                if self.path == "/api/net/names":
                    shure_dmp.set_names(ip, body.get("device_name"), body.get("dante_name"))
                    return self._json({"settings": shure_dmp.read_settings(ip)})
                if self.path == "/api/net/ip":
                    iface, mode = body.get("iface"), body.get("mode")
                    if iface not in ("control", "dante") or mode not in ("auto", "manual"):
                        return self._json({"error": "bad iface/mode"}, 400)
                    shure_dmp.set_ip(ip, iface, mode, body.get("addr"), body.get("subnet"), body.get("gateway"))
                    if iface == "control":
                        old = _mics.pop(ip, None)  # mic is rebooting; drop the old connection
                        if old:
                            old.close()
                        if mode == "manual" and body.get("addr") != ip:
                            for entry in mics_list:
                                if entry["ip"] == ip:
                                    entry["ip"] = body["addr"]
                            save_mics(mics_list)
                        return self._json({"rebooting": True, "mics": load_mics()})
                    return self._json({"settings": shure_dmp.read_settings(ip)})
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            except PermissionError as e:
                return self._json({"error": f"{e} (is the mic password-protected?)"}, 403)
            except Exception as e:
                return self._json({"error": str(e) or e.__class__.__name__}, 502)
            return self.send_error(404)

        self.send_error(404)


def make_server(bind="127.0.0.1", port=8310):
    return ThreadingHTTPServer((bind, port), Handler)
