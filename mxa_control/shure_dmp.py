"""Minimal client for the Shure MXA310 web-UI protocol (ACN-style DMP over a websocket on port 80).

Reverse-engineered from the mic's own web UI (FW 6.0.23). Used for settings that the
command-string interface (TCP 2202) cannot change: device name, Dante name, IP settings.
"""
import base64
import os
import socket
import struct
import time
import uuid

SYNC = b"\x13\x14"
DMP_CLUSTER, KEEP_ALIVE_CLUSTER, SDT_CLUSTER, DISCOVERY_CLUSTER = 162, 163, 164, 167
DISC_REGISTER, DISC_ATTR_REQ, DISC_ATTR_RSP = 5, 6, 7
SDT_CONTROL, SDT_STATUS, SDT_CONNECT, SDT_DISCONNECT, SDT_CONNECTED = 1, 2, 1, 2, 1
FLAGS = 0x4000 | 0x2000 | 0x1000
GET, SET, GET_REPLY, EVENT, SUBSCRIBE = 1, 2, 3, 4, 7
GET_FAIL, SET_FAIL = 9, 10
COMPONENT_UI_DCID = uuid.UUID("CD3B1E64-E139-11DF-915D-0015C5F3F612").bytes
NULL_CID = bytes(16)

# Property addresses (from the web UI's table)
PROP = {
    "MODEL_NAME": 16777216,
    "DEVICE_NAME": 16777234,
    "DEVICE_ID": 16777235,
    "DANTE_AUDIO_DEVICE_NAME": 20971794,
    "IP_MODE": 16843009,
    "CURRENT_IP_ADDR": 16843010,
    "CURRENT_IP_SUBNET": 16843011,
    "CURRENT_IP_GATEWAY": 16843012,
    "STATIC_IP_ADDR": 16843013,
    "STATIC_IP_SUBNET": 16843014,
    "STATIC_IP_GATEWAY": 16843015,
    "DANTE_IP_MODE": 20972545,
    "DANTE_CURRENT_IP_ADDR": 20972546,
    "DANTE_CURRENT_IP_SUBNET": 20972547,
    "DANTE_CURRENT_IP_GATEWAY": 20972548,
    "DANTE_STATIC_IP_ADDR": 20972549,
    "DANTE_STATIC_IP_SUBNET": 20972550,
    "DANTE_STATIC_IP_GATEWAY": 20972551,
    "SRP_CREDENTIALS_SET": 18878722,
    "REBOOT": 16777248,
    "AUTHENTICATION_LEVEL": 18874692,
}
NAME = {v: k for k, v in PROP.items()}
VAR_BIN = {"DEVICE_NAME", "DANTE_AUDIO_DEVICE_NAME"}  # length-prefixed strings (guess, verified below)


class WS:
    """Tiny websocket client (binary frames only)."""

    def __init__(self, host, port=80, proto="dmp", timeout=3):
        self.s = socket.create_connection((host, port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (f"GET / HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
               f"Sec-WebSocket-Protocol: {proto}\r\nOrigin: http://{host}\r\n\r\n")
        self.s.sendall(req.encode())
        resp = b""
        while b"\r\n\r\n" not in resp:
            chunk = self.s.recv(4096)
            if not chunk:
                raise ConnectionError("no websocket handshake")
            resp += chunk
        head, self.buf = resp.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise ConnectionError("websocket refused: " + head.split(b"\r\n")[0].decode(errors="replace"))

    def send(self, data):
        mask = os.urandom(4)
        n = len(data)
        hdr = bytes([0x82]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n))
        self.s.sendall(hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def _need(self, n):
        while len(self.buf) < n:
            chunk = self.s.recv(65536)
            if not chunk:
                raise ConnectionError("closed")
            self.buf += chunk

    def recv(self, timeout):
        self.s.settimeout(timeout)
        try:
            self._need(2)
        except socket.timeout:
            return None
        self.s.settimeout(3)
        b0, b1 = self.buf[0], self.buf[1]
        n, off = b1 & 0x7F, 2
        if n == 126:
            self._need(4); n = struct.unpack(">H", self.buf[2:4])[0]; off = 4
        elif n == 127:
            self._need(10); n = struct.unpack(">Q", self.buf[2:10])[0]; off = 10
        self._need(off + n)
        payload, self.buf = self.buf[off:off + n], self.buf[off + n:]
        op = b0 & 0x0F
        if op == 8:
            raise ConnectionError("websocket closed by mic")
        if op == 9:  # ping
            self.s.sendall(bytes([0x8A, 0x80]) + os.urandom(4))
            return self.recv(timeout)
        return payload

    def close(self):
        try:
            self.s.sendall(bytes([0x88, 0x80]) + os.urandom(4))
        except OSError:
            pass
        self.s.close()


def _pdu(vector, addr, value=b"", varbin=False):
    body = bytes([vector, 2]) + struct.pack(">I", addr)
    if vector == SET:
        body += (struct.pack(">H", len(value) + 2) if varbin else b"") + value
    return struct.pack(">H", FLAGS | (len(body) + 2)) + body


def _cluster(my_cid, dev_cid, pdus):
    total = 38 + len(pdus)
    return SYNC + struct.pack(">H", total) + bytes([DMP_CLUSTER, 0]) + my_cid + dev_cid + pdus


class ShureDmp:
    def __init__(self, host, log=None):
        self.host, self.log = host, log or (lambda *a: None)
        self.cid = uuid.uuid4().bytes
        self.dev = None
        self.values, self.fails = {}, {}
        self.ws = WS(host)
        self.ws.send(SYNC + struct.pack(">H", 39) + bytes([DISCOVERY_CLUSTER, DISC_REGISTER, 0]) + NULL_CID + NULL_CID)
        attr = SYNC + struct.pack(">H", 45) + bytes([DISCOVERY_CLUSTER, DISC_ATTR_REQ, 0]) + COMPONENT_UI_DCID + self.cid + struct.pack(">IH", 1, 0)
        self.ws.send(attr)
        self._pump(until=lambda: self.dev is not None, timeout=4)
        if not self.dev:
            raise ConnectionError("no discovery reply from mic")
        self.connected = False
        self.ws.send(SYNC + struct.pack(">H", 39) + bytes([SDT_CLUSTER, SDT_CONTROL, SDT_CONNECT]) + self.cid + self.dev)
        self._pump(until=lambda: self.connected, timeout=4)
        if not self.connected:
            raise ConnectionError("mic did not accept session")

    # ---- receive ----
    def _pump(self, until, timeout):
        end = time.time() + timeout
        while not until() and time.time() < end:
            msg = self.ws.recv(max(0.05, end - time.time()))
            if msg:
                self._parse(msg)

    def _parse(self, m):
        i = 0
        while i + 5 <= len(m) and m[i:i + 2] == SYNC:
            total = struct.unpack(">H", m[i + 2:i + 4])[0]
            cl = m[i + 4]
            frame = m[i:i + total]
            self.log(f"rx cluster {cl} len {total}: {frame.hex()}")
            if cl == DISCOVERY_CLUSTER and frame[5] == DISC_ATTR_RSP:
                # cmd, 0, n, DCID(16), CID(16), ...
                self.dev = frame[24:40]
            elif cl == SDT_CLUSTER and frame[5] == SDT_STATUS and frame[6] == SDT_CONNECTED:
                self.connected = True
            elif cl == DMP_CLUSTER:
                self._dmp(frame[38:])
            if total <= 0:
                break
            i += total

    def _dmp(self, d):
        j = 0
        while j + 8 <= len(d):
            ln = struct.unpack(">H", d[j:j + 2])[0] & 0x0FFF
            vec, addr = d[j + 2], struct.unpack(">I", d[j + 4:j + 8])[0]
            data = d[j + 8:j + ln]
            name = NAME.get(addr, addr)
            if vec in (GET_REPLY, EVENT):
                self.values[name] = data
            elif vec in (GET_FAIL, SET_FAIL):
                self.fails[name] = (vec, data[:1].hex())
            if ln == 0:
                break
            j += ln

    # ---- requests ----
    def get(self, *names, timeout=2):
        for n in names:
            self.values.pop(n, None); self.fails.pop(n, None)
        self.ws.send(_cluster(self.cid, self.dev, b"".join(_pdu(GET, PROP[n]) for n in names)))
        self._pump(until=lambda: all(n in self.values or n in self.fails for n in names), timeout=timeout)
        return {n: self.values.get(n) for n in names}

    def set(self, name, value, varbin=None, timeout=2):
        self.fails.pop(name, None); self.values.pop(name, None)
        vb = (name in VAR_BIN) if varbin is None else varbin
        self.ws.send(_cluster(self.cid, self.dev, _pdu(SET, PROP[name], value, vb)))
        self._pump(until=lambda: name in self.fails or name in self.values, timeout=timeout)
        if name in self.fails:
            raise PermissionError(f"mic refused {name}: code {self.fails[name][1]}")

    def close(self):
        try:
            if self.dev:
                self.ws.send(SYNC + struct.pack(">H", 39) + bytes([SDT_CLUSTER, SDT_CONTROL, SDT_DISCONNECT]) + self.cid + self.dev)
        except OSError:
            pass
        self.ws.close()


# ---------------- high-level helpers ----------------
import ipaddress
import re as _re

NAME_RE = _re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,29}[A-Za-z0-9])?$")  # Dante-style, 1-31 chars


def _str(v):
    return v[2:].decode("ascii", "replace") if v and len(v) >= 2 else None


def _ip(v):
    return str(ipaddress.IPv4Address(v)) if v and len(v) == 4 else None


def read_settings(host):
    d = ShureDmp(host)
    try:
        v = d.get("MODEL_NAME", "DEVICE_NAME", "DANTE_AUDIO_DEVICE_NAME", "SRP_CREDENTIALS_SET",
                  "IP_MODE", "CURRENT_IP_ADDR", "CURRENT_IP_SUBNET", "CURRENT_IP_GATEWAY",
                  "STATIC_IP_ADDR", "STATIC_IP_SUBNET", "STATIC_IP_GATEWAY",
                  "DANTE_IP_MODE", "DANTE_CURRENT_IP_ADDR", "DANTE_CURRENT_IP_SUBNET", "DANTE_CURRENT_IP_GATEWAY",
                  "DANTE_STATIC_IP_ADDR", "DANTE_STATIC_IP_SUBNET", "DANTE_STATIC_IP_GATEWAY", timeout=3)
    finally:
        d.close()
    out = {"model": _str(v["MODEL_NAME"]), "device_name": _str(v["DEVICE_NAME"]),
           "dante_name": _str(v["DANTE_AUDIO_DEVICE_NAME"]),
           "password_set": bool(v["SRP_CREDENTIALS_SET"] and v["SRP_CREDENTIALS_SET"][0])}
    for iface, pre in (("control", ""), ("dante", "DANTE_")):
        mode = v[pre + "IP_MODE"]
        out[iface] = {
            "mode": "manual" if mode and mode[0] == 1 else "auto",
            "current": {k: _ip(v[f"{pre}CURRENT_IP_{K}"]) for k, K in (("ip", "ADDR"), ("subnet", "SUBNET"), ("gateway", "GATEWAY"))},
            "static": {k: _ip(v[f"{pre}STATIC_IP_{K}"]) for k, K in (("ip", "ADDR"), ("subnet", "SUBNET"), ("gateway", "GATEWAY"))},
        }
    return out


def set_names(host, device_name=None, dante_name=None):
    for n in (device_name, dante_name):
        if n is not None and not NAME_RE.match(n):
            raise ValueError(f"invalid name {n!r}: 1-31 letters, digits or hyphens, not starting/ending with a hyphen")
    d = ShureDmp(host)
    try:
        if device_name is not None:
            d.set("DEVICE_NAME", device_name.encode("ascii"))
        if dante_name is not None:
            d.set("DANTE_AUDIO_DEVICE_NAME", dante_name.encode("ascii"))
    finally:
        d.close()


def set_ip(host, iface, mode, ip=None, subnet=None, gateway=None):
    """iface 'control' (mic reboots to apply) or 'dante' (applies directly)."""
    pre = {"control": "", "dante": "DANTE_"}[iface]
    manual = mode == "manual"
    if manual:
        addr, mask = ipaddress.IPv4Address(ip), ipaddress.IPv4Address(subnet)
        net = ipaddress.IPv4Network(f"{addr}/{mask}", strict=False)  # validates mask
        gw = ipaddress.IPv4Address(gateway or "0.0.0.0")
        if addr in (net.network_address, net.broadcast_address):
            raise ValueError(f"{addr} is not a usable host address on {net}")
        if int(gw) and gw not in net:
            raise ValueError(f"gateway {gw} is not on {net}")
    d = ShureDmp(host)
    try:
        if manual:
            d.set(pre + "STATIC_IP_ADDR", addr.packed)
            d.set(pre + "STATIC_IP_SUBNET", mask.packed)
            d.set(pre + "STATIC_IP_GATEWAY", gw.packed)
        d.set(pre + "IP_MODE", bytes([1 if manual else 0]))
        if iface == "control":
            time.sleep(0.5)
            d.ws.send(_cluster(d.cid, d.dev, _pdu(SET, PROP["REBOOT"], b"\x01")))
            time.sleep(0.5)
    finally:
        try:
            d.close()
        except OSError:
            pass


def _lobe_addr(n):
    """Per-lobe 'channel audio enable' (web UI's add/remove channel). n = 1..8."""
    return 0x02000000 | ((n - 1) << 16) | 1025


MAX_LOBES = 8  # MXA310: 4, MXA910: 8


def get_lobes(host, count=4):
    count = max(1, min(MAX_LOBES, int(count)))
    d = ShureDmp(host)
    try:
        for n in range(1, count + 1):
            PROP[f"LOBE{n}_ENABLE"] = _lobe_addr(n); NAME[_lobe_addr(n)] = f"LOBE{n}_ENABLE"
        v = d.get(*[f"LOBE{n}_ENABLE" for n in range(1, count + 1)])
    finally:
        d.close()
    return {n: bool(v[f"LOBE{n}_ENABLE"] and v[f"LOBE{n}_ENABLE"][0]) for n in range(1, count + 1)}


def set_lobes(host, states):
    """states: {lobe_number: bool}"""
    d = ShureDmp(host)
    try:
        for n, on in states.items():
            n = int(n)
            if not 1 <= n <= MAX_LOBES:
                raise ValueError(f"lobe {n} out of range")
            PROP[f"LOBE{n}_ENABLE"] = _lobe_addr(n); NAME[_lobe_addr(n)] = f"LOBE{n}_ENABLE"
            d.set(f"LOBE{n}_ENABLE", b"\x01" if on else b"\x00")
    finally:
        d.close()


def flash_lobes(host, lobes, on):
    """Identify: flash (on=True) or stop flashing the LED segment of each lobe in `lobes` (1..8)."""
    d = ShureDmp(host)
    try:
        for n in lobes:
            n = int(n)
            if not 1 <= n <= MAX_LOBES:
                raise ValueError(f"lobe {n} out of range")
            addr = 0x02000000 | ((n - 1) << 16) | (34 if on else 35)
            key = f"LOBE{n}_{'FLASH' if on else 'STOP_FLASH'}"
            PROP[key] = addr; NAME[addr] = key
            d.set(key, bytes([1]))
    finally:
        d.close()


AUTOPOS_STATUS = {0: "complete", 1: "listening", 2: "calculating", 3: "failed", 99: "not_started"}


def _chan_prop(n, offset, key):
    addr = 0x02000000 | ((int(n) - 1) << 16) | offset
    PROP[key] = addr; NAME[addr] = key
    return key


def auto_position(host, lobe):
    """MXA910 Auto Position for one lobe (1..8): the mic listens ~9 s and steers the lobe to the talker.
    It can't be cancelled (the mic refuses 0) - to undo, set BEAM_X/Y/Z back."""
    n = int(lobe)
    if not 1 <= n <= MAX_LOBES:
        raise ValueError(f"lobe {n} out of range")
    d = ShureDmp(host)
    try:
        d.set(_chan_prop(n, 1061, f"LOBE{n}_AUTOPOS_START"), bytes([1]))
    finally:
        d.close()


def auto_position_status(host, lobe):
    n = int(lobe)
    if not 1 <= n <= MAX_LOBES:
        raise ValueError(f"lobe {n} out of range")
    d = ShureDmp(host)
    try:
        key = _chan_prop(n, 1062, f"LOBE{n}_AUTOPOS_STATUS")
        v = d.get(key)[key]
    finally:
        d.close()
    code = int.from_bytes(v, "big") if v else None
    return {"code": code, "status": AUTOPOS_STATUS.get(code, "unknown")}


if __name__ == "__main__":
    import sys
    d = ShureDmp(sys.argv[1], log=print)
    print("device CID", d.dev.hex())
    r = d.get(*PROP.keys(), timeout=3)
    for k, v in r.items():
        print(f"{k:26} {v.hex() if v is not None else None}  {v!r}  fail={d.fails.get(k)}")
    d.close()
